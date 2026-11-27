# Ported from Avacom (avacom/rca/questions.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""The questions an incident's evidence asks beyond its own (``grc.modules.helpdesk_native.rca.rca.evidence``).

The incident's question names what its alerts name. When an alert names only what its tool tests (ThousandEyes:
"HTTPS test to ib.bank.example failing"), no field says what serves that name, so the sources are first searched for
records that mention it, and the hosts and services those came from are asked about. They do not become names the
incident's alerts gave: a log line must not widen what the AI may read or where a fix may run. Two more questions
follow its answer:

1. Its dependencies. A business alert ("internet banking: 86% of requests fail") names a service and no host,
   and the fault is usually below it: the gateway's expired client certificate, the load balancer's TLS chain,
   the database's full tablespace. The Service Topology says what the incident's services depend on (and what
   the hosts its alerts name run, as their records show); those services, at most DEPENDENCY_HOPS down, are
   asked about apart, so their records never push the incident's own out of a source's limit.
2. Its onset, when an answer was cut. Sources answer newest first (MSN), so an answer that reached its limit
   lost the start of the window: where the problem began. The sources that cut their answer are asked again
   about the part they did not reach, up to ONSET_AFTER past the first alert.

The answers are merged into one report: the incident's own records, the others' records it does not already
hold, and each source once with what every question left out.
"""

import datetime
import json
import os
from collections import Counter
from dataclasses import dataclass, field
from typing import Iterable, Mapping

from grc.modules.helpdesk_native.rca.alert_grouping.dimensions import field_lists, provider_of, read
from grc.modules.helpdesk_native.rca.providers.evidence_bl import EvidenceReport, SourceReport
from grc.modules.helpdesk_native.rca.compat.alerts import AlertDto
from grc.modules.helpdesk_native.rca.providers.base_evidence_provider import TEXT_ALONE_GAP, EvidenceRecord, valid_name
from grc.modules.helpdesk_native.rca.rca.correlation import host_key, service_key
from grc.modules.helpdesk_native.rca.rca.metrics import measurement

MAX_DEPENDENCIES = 30
MAX_TARGETS = 3                 # what the alerts' tools test, searched for by name
MAX_TARGET_HOSTS = 5            # hosts, and services, taken from the records that mention one
TARGET_RECORDS = 200
DEPENDENCIES, ONSET, MENTIONED = "dependencies", "onset", "mentioned"   # the questions, as the merged gaps name them
_ASKED_ABOUT = {DEPENDENCIES: "asked about the services it depends on",
                ONSET: "asked again about the start of the incident",
                MENTIONED: "asked about the hosts that mention what the alerts test"}
_ASKED_ABOUT_TARGET = "asked about what the alerts test"   # those questions are named after what they search for


def _count(name: str, default: int) -> int:
    try:
        return max(0, int(os.environ.get(name, default)))
    except ValueError:
        return default


def _minutes(name: str, default: int) -> datetime.timedelta:
    return datetime.timedelta(minutes=_count(name, default))


DEPENDENCY_HOPS = _count("AVACOM_RCA_DEPENDENCY_HOPS", 2)
ONSET_AFTER = _minutes("AVACOM_RCA_ONSET_MINUTES", 60)  # the onset part runs until this long after the first alert


@dataclass(frozen=True)
class Asked:
    """What the collector asked beyond the incident's own question, for the bundle to say."""

    opened: datetime.datetime | None = None             # when the incident opened
    dependencies: tuple[str, ...] = ()                   # the services asked about as dependencies
    dependencies_window: tuple[datetime.datetime, datetime.datetime] | None = None
    onset: tuple[datetime.datetime, datetime.datetime] | None = None   # asked again: an answer was cut
    targets: tuple[str, ...] = ()                        # what the alerts' tools test, searched for by name
    target_records: int = 0                              # the records that mention them
    targets_answered: bool = False                       # a source could search for them
    target_hosts: tuple[str, ...] = ()                   # where those records came from, beyond what the alerts name
    target_services: tuple[str, ...] = ()
    served_by: Mapping[str, tuple[str, ...]] = field(default_factory=dict)   # alert fingerprint -> hosts mentioning
                                                                             # what it tests


def host_services(records: Iterable[EvidenceRecord], hosts: Iterable[str]) -> list[str]:
    """The services these hosts run, as their records name them."""
    wanted = {host_key(host) for host in hosts}
    return list(dict.fromkeys(record.service for record in records
                              if record.service and record.host and host_key(record.host) in wanted))


def dependencies(topology: Mapping[str, Iterable[str]] | None, services: Iterable[str],
                 hops: int | None = None) -> tuple[str, ...]:
    """What these services depend on along the Service Topology, at most ``hops`` (DEPENDENCY_HOPS) down,
    nearest first (by name within a hop) and at most MAX_DEPENDENCIES; the services themselves left out. Spelt
    as the topology spells them: sources match names exactly."""
    hops = DEPENDENCY_HOPS if hops is None else hops
    calls: dict[str, list[str]] = {}
    for service, callees in (topology or {}).items():
        calls.setdefault(service_key(service), []).extend(callees)
    own = {service_key(service) for service in services if isinstance(service, str)}
    found: dict[str, str] = {}
    frontier = sorted(own)
    for _ in range(hops):
        reached = {service_key(callee): callee for current in frontier for callee in calls.get(current, ())
                   if valid_name(callee)}
        frontier = sorted(key for key in reached if key and key not in own and key not in found)
        found.update((key, reached[key]) for key in frontier)
    return tuple(found.values())[:MAX_DEPENDENCIES]


def tested_target(alert: AlertDto, tenant_fields: dict | None = None) -> str | None:
    """What this alert's tool tests, as the alert grouping reads it (grc.modules.helpdesk_native.rca.alert_grouping.dimensions): a DNS name or
    an address; None for an alert that names a host or a service."""
    payload = alert.model_dump()
    dimensions, origins = read(payload, tenant_fields)
    # grouping does not read every tool's service, and such an alert may still set one
    if dimensions.get("host") or dimensions.get("service") or alert.service:
        return None
    if dimensions.get("endpoint"):
        return dimensions["endpoint"]
    # a test of an address reads as a device address; any other device address is not what a tool tests
    tested = field_lists(provider_of(payload), tenant_fields).get("endpoint") or ()
    return dimensions.get("device_ip") if origins.get("device_ip") in tested else None


def tested_targets(alerts: Iterable[AlertDto], tenant_fields: dict | None = None) -> tuple[str, ...]:
    """What the alerts that name nothing else test; at most MAX_TARGETS."""
    found = (tested_target(alert, tenant_fields) for alert in alerts)
    return tuple(dict.fromkeys(name for name in found if name and valid_name(name)))[:MAX_TARGETS]


def mentioning(reports: Iterable[EvidenceReport]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The hosts and the services these answers' records came from: the most records first, at most
    MAX_TARGET_HOSTS of each."""
    hosts, services = Counter(), Counter()
    for report in reports:
        for record in report.records:
            hosts.update([record.host] if record.host and valid_name(record.host) else [])
            services.update([record.service] if record.service and valid_name(record.service) else [])
    return (tuple(name for name, _ in hosts.most_common(MAX_TARGET_HOSTS)),
            tuple(name for name, _ in services.most_common(MAX_TARGET_HOSTS)))


def targets_asked(alerts: Iterable[AlertDto], tenant_fields: dict | None, mentions: Mapping[str, EvidenceReport],
                  hosts: Iterable[str] = (), services: Iterable[str] = ()) -> Asked:
    """What the search for the alerts' targets found (target -> its answer); ``hosts``, ``services``: what the alerts
    name already, which the answers do not add to."""
    found_hosts, found_services = mentioning(mentions.values())
    own_hosts, own_services = {host_key(name) for name in hosts}, {service_key(name) for name in services}
    served_by = {}
    for alert in alerts:
        target = tested_target(alert, tenant_fields)
        serving = mentioning([mentions[target]])[0] if target in mentions else ()
        if serving and alert.fingerprint:
            served_by[alert.fingerprint] = serving
    return Asked(targets=tuple(mentions), target_records=sum(len(report.records) for report in mentions.values()),
                 targets_answered=any(source.status == "ok" and TEXT_ALONE_GAP not in source.gaps
                                      for report in mentions.values() for source in report.sources),
                 target_hosts=tuple(name for name in found_hosts if host_key(name) not in own_hosts),
                 target_services=tuple(name for name in found_services if service_key(name) not in own_services),
                 served_by=served_by)


def relations(topology: Mapping[str, Iterable[str]] | None, services: Iterable[str | None]) -> dict[str, list[str]]:
    """What depends on what among these services, spelt as the topology spells them."""
    wanted = {service_key(name) for name in services if isinstance(name, str) and name}
    found = {service: sorted(name for name in callees if service_key(name) in wanted and valid_name(name))
             for service, callees in (topology or {}).items() if service_key(service) in wanted}
    return {service: found[service] for service in sorted(found) if found[service]}


def _key(record: EvidenceRecord) -> tuple:
    return (record.source, record.provider_id, record.timestamp, record.host, record.service, record.message,
            json.dumps(record.reference, sort_keys=True, default=str))


def _gaps(source: SourceReport, question: str | None) -> list[str]:
    """What one question's answer from a source cannot show; the limit spelt out when it was reached."""
    texts = list(source.gaps)
    if source.status != "ok":
        texts = [f"did not answer ({source.error or source.status})"]
    elif source.truncated and not any("the limit" in text for text in texts):
        texts.append(f"returned {source.records} records, the limit: it may hold more")
    return [f"{_ASKED_ABOUT.get(question, _ASKED_ABOUT_TARGET)}, {text}" for text in texts] if question else texts


def _merged_source(answers: list[tuple[str | None, SourceReport]], added: int) -> SourceReport:
    """One source's answers to several questions, ``added`` records more than its answer to the incident's own.
    That answer (question None) says whether the source answered; what the others could not show becomes gaps."""
    own = next((source for question, source in answers if question is None), None)
    if own is not None and len(answers) == 1:
        return own
    base = own or answers[0][1]
    gaps = (_gaps(own, None) if own.status == "ok" else list(own.gaps)) if own is not None else []
    gaps += [gap for question, source in answers if question is not None for gap in _gaps(source, question)]
    starts = [source.start for _, source in answers if source.start]
    ends = [source.end for _, source in answers if source.end]
    as_is = own is not None or not any(source.status == "ok" for _, source in answers)
    return base.model_copy(update={
        "status": base.status if as_is else "ok", "error": base.error if as_is else None,
        "records": (own.records if own is not None and own.status == "ok" else 0) + added,
        "truncated": any(source.truncated for _, source in answers),
        "gaps": list(dict.fromkeys(gaps)),
        "queries": [query for _, source in answers for query in source.queries],
        "start": min(starts) if starts else None, "end": max(ends) if ends else None})


def merged(own: EvidenceReport, others: Mapping[str, EvidenceReport]) -> EvidenceReport:
    """The incident's report with the answers to the other questions (question -> report): its own records as
    they are, the others' records it does not already hold, each source once."""
    records, seen, added = list(own.records), {_key(record) for record in own.records}, {}
    for report in others.values():
        for record in report.records:
            key = _key(record)
            if key not in seen:
                seen.add(key)
                records.append(record)
                added[record.provider_id] = added.get(record.provider_id, 0) + 1
    by_source: dict[str, list[tuple[str | None, SourceReport]]] = {}
    for question, report in ((None, own), *others.items()):
        for source in report.sources:
            by_source.setdefault(source.provider_id, []).append((question, source))
    records.sort(key=lambda record: record.timestamp, reverse=True)
    return EvidenceReport(records=records, sources=[_merged_source(answers, added.get(provider_id, 0))
                                                    for provider_id, answers in by_source.items()])


def cut_sources(report: EvidenceReport) -> list[str]:
    """The sources that answered with as many records as they could give: the start of the window may be
    missing from their answers."""
    return [source.provider_id for source in report.sources if source.status == "ok" and source.truncated]


def reached(report: EvidenceReport, provider_ids: Iterable[str]) -> datetime.datetime | None:
    """How far back these sources' answers reached (they answer newest first, event logs and measurements each
    within its own share of the limit): the later of the oldest event-log record and the oldest measurement
    they returned."""
    wanted = set(provider_ids)
    oldest: dict[bool, datetime.datetime] = {}
    for record in report.records:
        if record.provider_id in wanted:
            kind = measurement(record) is not None
            oldest[kind] = min(oldest.get(kind, record.timestamp), record.timestamp)
    return max(oldest.values()) if oldest else None
