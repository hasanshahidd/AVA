# Ported from Avacom (avacom/rca/evidence.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""Phase 6.3: what every evidence source recorded about an incident.

The question comes from the incident: the hosts, services and users its
alerts name, from shortly before its first alert to shortly after its last.
An alert that started long before the incident opened (it went on firing, or its
tool raises one alert for many hosts) does not stretch the window back.
Every installed evidence provider answers it (``avacom.api.bl.evidence_bl``).
Then the services the incident's depend on are asked about, and the start of
the window again when an answer was cut (``grc.modules.helpdesk_native.rca.rca.questions``).
Event logs: repeated lines collapse into patterns with counts, and a few
examples of each pattern keep their full detail. Performance logs (records that
carry a measurement) become metric series (``grc.modules.helpdesk_native.rca.rca.metrics``). Alerts,
patterns, kept records and series get short ids (A1, P1, E1, M1) for an
analysis to cite. Every record names the module that recorded it (the MSN
stream: solarwinds, dynatrace, ...). The sources are also asked about a day
earlier and the hour before, so the correlation (``grc.modules.helpdesk_native.rca.rca.correlation``)
can tell what is new and which anomaly came first; only counts of those
baseline records are stored. Secrets and personal data in messages,
attributes and alert texts are masked before the bundle is stored
(``grc.modules.helpdesk_native.rca.rca.redaction``): the raw records stay in their sources.
"""

import datetime
import json
import logging
import os
import re
from grc.modules.helpdesk_native.rca.compat.threads import ThreadPoolExecutor  # copies the tenant context into its threads
from dataclasses import dataclass, replace
from typing import Callable, Iterable, Mapping

from grc.modules.helpdesk_native.rca.alert_grouping import settings as grouping_settings
from grc.modules.helpdesk_native.rca.providers.evidence_bl import EvidenceBl, EvidenceReport, SourceReport
from grc.modules.helpdesk_native.rca.compat.alerts import AlertDto
from grc.modules.helpdesk_native.rca.providers.base_evidence_provider import (
    MAX_NAMES,
    MAX_RECORDS,
    MAX_WINDOW,
    EvidenceQuery,
    EvidenceRecord,
    TextQuestion,
    valid_name,
)
from grc.modules.helpdesk_native.rca.rca import questions
from grc.modules.helpdesk_native.rca.rca.correlation import Observations, baseline_queries, correlate, load_topology
from grc.modules.helpdesk_native.rca.rca.evidence_links import storable
from grc.modules.helpdesk_native.rca.rca.metrics import key_of, measurement, metric_series, origin
from grc.modules.helpdesk_native.rca.rca.patterns import mine
from grc.modules.helpdesk_native.rca.rca.questions import Asked
from grc.modules.helpdesk_native.rca.rca.redaction import Redactor

UTC = datetime.timezone.utc
VERSION = 2                        # 2: modules on records, patterns and series; the correlation
MAX_ALERTS = 200
MAX_PATTERNS = 300
MAX_KEPT_RECORDS = 400
EXAMPLES_PER_PATTERN = 3
MAX_KEPT_ATTRIBUTES_BYTES = 2048
MAX_MESSAGE_CHARS = 2000
MAX_LISTED = 10                    # hosts, services or users listed per pattern
SEVERITY_RANK = {"debug": 0, "low": 1, "info": 2, "informational": 2, "notice": 3, "medium": 4,
                 "warning": 5, "error": 6, "high": 6, "critical": 7, "alert": 7, "emergency": 8}

_HOST_FIELDS = ("host", "hostname", "host_name", "hostName", "instance", "node", "server")
_SERVICE_FIELDS = ("service", "service_name", "app", "application")
_USER_FIELDS = ("user", "username", "user_name", "account")
_NOT_A_NAME = ("unable to fetch hostname",)   # what the ThousandEyes provider writes when its alert has no host
# what Dynatrace's impacted entities (by type) and Azure Monitor's alert targets (resource ids) name
_DYNATRACE_HOSTS = ("HOST",)
_DYNATRACE_SERVICES = ("SERVICE", "APPLICATION", "MOBILE_APPLICATION", "CUSTOM_APPLICATION")
_AZURE_MACHINES = ("/microsoft.compute/virtualmachines/", "/microsoft.compute/virtualmachinescalesets/",
                   "/microsoft.hybridcompute/machines/")
_HOST_PORT = re.compile(r"(?P<host>[^:\[\]]+):\d{1,5}")
logger = logging.getLogger(__name__)


def _minutes(name: str, default: int) -> datetime.timedelta:
    try:
        return datetime.timedelta(minutes=max(0, int(os.environ.get(name, default))))
    except ValueError:
        return datetime.timedelta(minutes=default)


BEFORE = _minutes("AVACOM_RCA_WINDOW_BEFORE_MINUTES", 60)  # problems build up before alerts fire
AFTER = _minutes("AVACOM_RCA_WINDOW_AFTER_MINUTES", 5)
# an alert that started longer than this before its incident opened fired before it: its start is not the incident's
ALERT_LEAD = _minutes("AVACOM_RCA_MAX_ALERT_LEAD_MINUTES", 120)
HAND_MADE = ("manual", "ai")       # IncidentType values of incidents not opened by the grouping as alerts came


# --- the question ---------------------------------------------------------------------
def _values(alert: AlertDto, fields: Iterable[str]) -> list[str]:
    labels = alert.labels or {}
    found = []
    for field in fields:
        for value in (getattr(alert, field, None), labels.get(field)):
            if isinstance(value, (str, int)) and str(value).strip() and str(value).strip().lower() not in _NOT_A_NAME:
                found.append(str(value).strip())
    return found


def _named_by_tool(alert: AlertDto) -> tuple[list[str], list[str]]:
    """The hosts and services a tool names in fields of its own: Dynatrace's impacted entities, and the machines
    Azure Monitor's alert targets (a resource id ends with the machine's name)."""
    hosts, services = [], []
    for entity in getattr(alert, "impactedEntities", None) or []:
        if isinstance(entity, dict) and isinstance(entity.get("name"), str):
            entity_id = entity.get("entityId")
            kind = entity.get("type") or (entity_id.get("type") if isinstance(entity_id, dict) else None)
            if kind in _DYNATRACE_HOSTS:
                hosts.append(entity["name"])
            elif kind in _DYNATRACE_SERVICES:
                services.append(entity["name"])
    essentials = getattr(alert, "essentials", None)
    for target in (essentials.get("alertTargetIDs") or []) if isinstance(essentials, dict) else []:
        if isinstance(target, str) and any(machine in target.lower() for machine in _AZURE_MACHINES):
            hosts.append(target.rstrip("/").rsplit("/", 1)[-1])
    return hosts, services


def _alert_hosts(alert: AlertDto) -> list[str]:
    return _values(alert, _HOST_FIELDS) + _named_by_tool(alert)[0]


def _host_names(value: str) -> list[str]:
    """A host as sources may record it: without a port, and also by its short name."""
    match = _HOST_PORT.fullmatch(value)
    host = match.group("host") if match else value
    short = host.split(".", 1)[0]
    return [host] if short == host or short.isdigit() else [host, short]


def _usable(names: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(name for name in names if valid_name(name)))[:MAX_NAMES]


def incident_entities(incident, alerts: list[AlertDto]) -> dict[str, tuple[str, ...]]:
    hosts = [name for alert in alerts for value in _alert_hosts(alert) for name in _host_names(value)]
    services = [s for alert in alerts for s in _values(alert, _SERVICE_FIELDS) + _named_by_tool(alert)[1]]
    services += [s for s in getattr(incident, "affected_services", None) or [] if isinstance(s, str)]
    users = [u for alert in alerts for u in _values(alert, _USER_FIELDS)]
    return {"hosts": _usable(hosts), "services": _usable(services), "users": _usable(users)}


def _parse_time(value) -> datetime.datetime | None:
    if isinstance(value, datetime.datetime):
        moment = value
    elif isinstance(value, str) and value.strip():
        try:
            moment = datetime.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def _alert_start(alert: AlertDto) -> datetime.datetime | None:
    return _parse_time(alert.firingStartTime) or _parse_time(alert.startedAt) or _parse_time(alert.lastReceived)


@dataclass(frozen=True)
class Window:
    start: datetime.datetime
    first: datetime.datetime    # when the incident's first alert started: its onset is around here
    end: datetime.datetime


def opened_by_avacom(incident) -> datetime.datetime | None:
    """When AVACOM's grouping opened the incident; None for one people put together (or the AI suggested),
    which may gather alerts from long before it was made."""
    if getattr(incident, "incident_type", None) in HAND_MADE:
        return None
    return _parse_time(incident.creation_time)


def incident_times(incident, alerts: list[AlertDto], now: datetime.datetime) -> Window:
    """The evidence window. An alert time more than ALERT_LEAD before AVACOM opened the incident belongs to an
    earlier firing of that alert (or its tool wrote it long ago): it does not count."""
    opened, automatic = _parse_time(incident.creation_time), opened_by_avacom(incident)
    floor = automatic - ALERT_LEAD if automatic else None

    def credible(moments: list) -> list[datetime.datetime]:
        return [t for t in moments if t and (floor is None or t >= floor)]

    starts = credible([_alert_start(a) for a in alerts] + [_parse_time(incident.start_time)])
    received = credible([_parse_time(a.lastReceived) for a in alerts] + [_parse_time(incident.last_seen_time)])
    first = min(starts + received + [opened or now])  # an alert firing since long ago came again by its last time
    end = min(max(received or [opened or first]) + AFTER, now)
    start = max(first - BEFORE, end - MAX_WINDOW)
    if start >= end:
        start = end - BEFORE - AFTER
    return Window(start=start, first=min(max(first, start), end), end=end)


def incident_window(incident, alerts: list[AlertDto], now: datetime.datetime) -> tuple[datetime.datetime, datetime.datetime]:
    window = incident_times(incident, alerts, now)
    return window.start, window.end


def incident_query(incident, alerts: list[AlertDto], now: datetime.datetime) -> EvidenceQuery | None:
    """None when the alerts name no host, service or user to ask about."""
    entities = incident_entities(incident, alerts)
    if not any(entities.values()):
        return None
    start, end = incident_window(incident, alerts, now)
    return EvidenceQuery(start=start, end=end, limit=MAX_RECORDS, **entities)


# --- the answer -----------------------------------------------------------------------
def _rank(severity: str | None) -> int:
    return SEVERITY_RANK.get((severity or "").lower(), -1)


def _iso(moment: datetime.datetime | None) -> str | None:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z") if moment else None


def _line(record: EvidenceRecord) -> str:
    text = record.message.strip() or " ".join(filter(None, (record.category, record.action, record.outcome)))
    return text[:MAX_MESSAGE_CHARS]


def _kept_record(record: EvidenceRecord, redact: Redactor) -> dict:
    row = {**record.model_dump(mode="json"), "module": record.module}
    row["message"] = redact.text(row["message"])[:MAX_MESSAGE_CHARS]
    row["attributes"] = redact.value(row["attributes"])
    size = len(json.dumps(row["attributes"], default=str))
    if size > MAX_KEPT_ATTRIBUTES_BYTES:
        row["attributes"] = {"truncated": True, "original_bytes": size}
    return row


def alert_host(alert: AlertDto) -> str | None:
    """The host an alert names first, in a field of its own or a label (host, hostname, instance, ...), or as its
    tool names it (``_named_by_tool``)."""
    return next(iter(_alert_hosts(alert)), None)


def _alerts(alerts: list[AlertDto], redact: Redactor) -> list[dict]:
    ordered = sorted(alerts, key=lambda a: _alert_start(a) or datetime.datetime.max.replace(tzinfo=UTC))
    if len(ordered) > MAX_ALERTS:  # the onset and the latest state matter most
        ordered = ordered[: MAX_ALERTS // 2] + ordered[-(MAX_ALERTS // 2):]
    rows = []
    for number, alert in enumerate(ordered, start=1):
        rows.append({
            "id": f"A{number}", "name": redact.text(str(alert.name))[:300], "severity": str(alert.severity),
            "status": str(alert.status), "source": list(alert.source or []),
            "service": alert.service or next(iter(_named_by_tool(alert)[1]), None),
            "host": alert_host(alert),
            "user": next(iter(_values(alert, _USER_FIELDS)), None),
            "started": _iso(_alert_start(alert)), "last_received": _iso(_parse_time(alert.lastReceived)),
            "count": alert.firingCounter or 1, "fingerprint": alert.fingerprint,
            "description": redact.text(str(alert.description or alert.message or ""))[:500],
        })
    return rows


def _examples(members: list[int], records: list[EvidenceRecord]) -> list[int]:
    """The first, the worst and the last record of a pattern."""
    by_time = sorted(members, key=lambda i: records[i].timestamp)
    worst = max(by_time, key=lambda i: _rank(records[i].severity))
    return list(dict.fromkeys([by_time[0], worst, by_time[-1]]))[:EXAMPLES_PER_PATTERN]


def _pattern(template: str, members: list[int], records: list[EvidenceRecord]) -> dict:
    chosen = [records[i] for i in members]

    def listed(field: str) -> list[str]:
        return sorted({getattr(r, field) for r in chosen if getattr(r, field)})[:MAX_LISTED]

    worst = max(chosen, key=lambda r: _rank(r.severity)).severity
    return {
        "template": template, "count": len(chosen),  # masked by the caller
        "first_seen": _iso(min(r.timestamp for r in chosen)), "last_seen": _iso(max(r.timestamp for r in chosen)),
        "sources": sorted({r.source for r in chosen}), "modules": sorted({r.module for r in chosen})[:MAX_LISTED],
        "hosts": listed("host"), "services": listed("service"),
        "users": listed("user"), "severity": worst,
        "verified": {"yes": sum(r.verified is True for r in chosen), "no": sum(r.verified is False for r in chosen),
                     "unknown": sum(r.verified is None for r in chosen)},
        **origin(chosen),
    }


def _target_notes(asked: Asked) -> list[str]:
    if not asked.targets:
        return []
    tested = ", ".join(asked.targets)
    named = ", ".join((*asked.target_hosts, *asked.target_services))
    if named:
        return [f"Alerts name only what their tool tests ({tested}), so the sources were searched for records that "
                f"mention it. Those came from {named}, which were then asked about too. A record that mentions it "
                "does not show that its host is at fault."]
    if asked.target_records:
        return [f"Alerts name only what their tool tests ({tested}). The records that mention it came from what the "
                "alerts already name, or name no host or service, so nothing else could be asked through it."]
    if asked.targets_answered:
        return [f"Alerts name only what their tool tests ({tested}). No source holds a record that mentions "
                f"{tested} in the incident's window, so nothing else could be asked through it."]
    return [f"Alerts name only what their tool tests ({tested}). No source could search for records that mention "
            "it, so nothing could be asked through it."]


def _asked_notes(asked: Asked, alert_rows: list[dict]) -> list[str]:
    """What the collector did beyond the incident's own question, and alerts whose start it did not take."""
    notes = _target_notes(asked)
    if asked.opened:
        earliest = asked.opened - ALERT_LEAD
        old = [row for row in alert_rows if (_parse_time(row.get("started")) or earliest) < earliest]
        if old:
            listed = ", ".join(row["id"] for row in old[:MAX_LISTED]) + (" and more" if len(old) > MAX_LISTED else "")
            first = old[0]  # the rows are in the order they started
            notes.append(f"Alerts that started more than {int(ALERT_LEAD.total_seconds() // 60)} minutes before the "
                         f"incident opened ({_iso(asked.opened)}): {listed}; the first, {first['id']} "
                         f"({first['name'][:80]}), on {first['started']}. They fired before, or their tool raises "
                         "one alert for many hosts, so the evidence window starts from the incident instead.")
    if asked.onset:
        notes.append(f"A source returned its limit before reaching the start of the window, so it was asked again "
                     f"about {_iso(asked.onset[0])} to {_iso(asked.onset[1])} on its own.")
    if asked.dependencies and asked.dependencies_window:
        start, end = asked.dependencies_window
        notes.append(f"The sources were also asked about what the incident's services depend on (the Service "
                     f"Topology, up to {questions.DEPENDENCY_HOPS} dependencies down), from {_iso(start)} to "
                     f"{_iso(end)}: {', '.join(asked.dependencies)}.")
    return notes


def _notes(query: EvidenceQuery | None, sources: list[SourceReport], left_out: int,
           series_left_out: int = 0, searched: bool = False) -> list[str]:
    """What the evidence cannot show, in words an analysis can repeat. ``searched``: the sources were asked
    about what the alerts' tools test instead."""
    notes = []
    if query is None and not searched:
        notes.append("The incident's alerts name no host, service or user, so no source was asked.")
    elif not sources:
        notes.append("No evidence source is installed (MSN, Elastic or Splunk).")
    for source in sources:
        label = source.name or source.provider_type
        if source.status != "ok":
            notes.append(f"{label} did not answer: {source.error or source.status}.")
        elif source.truncated and not source.gaps:
            notes.append(f"{label} returned {source.records} records, the limit: it may hold more.")
        notes += [f"{label}: {gap}." for gap in source.gaps if source.status == "ok"]
    if left_out:
        notes.append(f"{left_out} rarer patterns of lower severity are left out.")
    if series_left_out:
        notes.append(f"{series_left_out} metric series that changed least are left out.")
    return notes


def _baseline_notes(baseline: Mapping[str, EvidenceReport]) -> list[str]:
    sources = [source for report in baseline.values() for source in report.sources]
    failed = sorted({source.name or source.provider_type for source in sources if source.status != "ok"})
    full = sorted({source.name or source.provider_type for source in sources if source.status == "ok"
                   and source.truncated})
    return [f"{label} did not answer for the baseline (a day earlier and the hour before)." for label in failed] + [
        f"{label} returned its limit for the baseline: routine lines it left out may count as new." for label in full]


@dataclass(frozen=True)
class Summary:
    """Records as an analysis reads them: patterns with examples, and metric series."""

    events: list[EvidenceRecord]    # the event-log records (not measurements), in time order
    assignment: list[int]           # each event's pattern
    pattern_ids: dict[int, str]     # pattern -> its id (P..), for the patterns kept
    patterns: list[dict]
    records: list[dict]             # the examples kept (E..), masked
    series: list[dict]              # the metric series (M..)
    patterns_found: int
    series_left_out: int


FIRST_IDS = {"E": 1, "P": 1, "M": 1}


def summarize(records: Iterable[EvidenceRecord], redact: Redactor, first: Mapping[str, int] = FIRST_IDS,
              max_patterns: int | None = None, max_kept: int | None = None,
              max_series: int | None = None) -> Summary:
    """Event logs collapse into patterns with a few examples each; measurements become metric series.
    ``first``: the first number of each kind of id (a drill-down continues the bundle's); the limits
    default to the bundle's (MAX_PATTERNS, MAX_KEPT_RECORDS, MAX_SERIES)."""
    max_patterns = MAX_PATTERNS if max_patterns is None else max_patterns
    max_kept = MAX_KEPT_RECORDS if max_kept is None else max_kept
    everything = sorted(records, key=lambda r: r.timestamp)
    series, series_left_out = metric_series(everything, first=first["M"], limit=max_series)
    events = [r for r in everything if measurement(r) is None]  # event logs; measurements are in the series
    # masked before mining: the miner turns digit groups into <num>, after which an IBAN
    # or card number is no longer recognisable and part of it would stay in the pattern
    templates, assignment = mine([redact.text(_line(r)) for r in events])
    members: dict[int, list[int]] = {}
    for index, pattern in enumerate(assignment):
        members.setdefault(pattern, []).append(index)

    # the most telling patterns first: the worst severity, then the rarest
    ranked = sorted(members, key=lambda p: (-max(_rank(events[i].severity) for i in members[p]), len(members[p])))
    kept_patterns = ranked[:max_patterns]
    examples = {pattern: _examples(members[pattern], events) for pattern in kept_patterns}
    kept: list[int] = []
    for pattern in kept_patterns:
        for index in examples[pattern]:
            if len(kept) < max_kept:
                kept.append(index)

    record_ids = {index: f"E{number}"
                  for number, index in enumerate(sorted(kept, key=lambda i: (events[i].timestamp, i)), first["E"])}
    pattern_ids, patterns = {}, []
    for number, pattern in enumerate(sorted(kept_patterns, key=lambda p: events[members[p][0]].timestamp),
                                     first["P"]):
        pattern_ids[pattern] = f"P{number}"
        patterns.append({"id": f"P{number}", **_pattern(redact.text(templates[pattern]), members[pattern], events),
                         "examples": [record_ids[i] for i in examples[pattern] if i in record_ids]})
    kept_rows = [{"id": record_id, "pattern": pattern_ids[assignment[index]], **_kept_record(events[index], redact)}
                 for index, record_id in sorted(record_ids.items(), key=lambda item: int(item[1][1:]))]
    return Summary(events=events, assignment=assignment, pattern_ids=pattern_ids, patterns=patterns,
                   records=kept_rows, series=series, patterns_found=len(members), series_left_out=series_left_out)


def build_bundle(query: EvidenceQuery | None, report: EvidenceReport, alerts: list[AlertDto],
                 collected_at: datetime.datetime, baseline: Mapping[str, EvidenceReport] | None = None,
                 topology: Mapping[str, Iterable[str]] | None = None, asked: Asked | None = None) -> dict:
    """``baseline``: the answers about a day earlier and the hour before (``correlation.baseline_queries``);
    ``topology``: service -> the services it depends on; ``asked``: what was asked beyond ``query``
    (``grc.modules.helpdesk_native.rca.rca.questions``), its answers already in ``report``."""
    asked = asked or Asked()
    redact = Redactor()
    alert_rows = _alerts(alerts, redact)
    alert_rows = [{**row, "served_by": list(asked.served_by[row["fingerprint"]])}
                  if row.get("fingerprint") in asked.served_by else row for row in alert_rows]
    everything = sorted(report.records, key=lambda r: r.timestamp)
    summary = summarize(everything, redact)
    records, assignment, pattern_ids = summary.events, summary.assignment, summary.pattern_ids
    series, patterns, kept_rows = summary.series, summary.patterns, summary.records

    correlation, correlation_notes = {"baseline": None, "onsets": [], "chains": []}, []
    if query is not None:
        seen = Observations(start=query.start, end=query.end, events=records,
                            patterns=[pattern_ids.get(pattern) for pattern in assignment],
                            measurements=[r for r in everything if measurement(r) is not None],
                            series_ids={key_of(s): s["id"] for s in series}, alerts=alert_rows, text=_line)
        try:
            correlation, correlation_notes = correlate(
                seen, {name: answer.records for name, answer in (baseline or {}).items()}, topology,
                dependencies=asked.dependencies, own_hosts=(*query.hosts, *asked.target_hosts))
        except Exception as exc:  # the evidence stands without it
            logger.exception("the correlation failed")
            correlation_notes = [f"The correlation could not run ({type(exc).__name__}), so there are no cause "
                                 "chains to check."]
        correlation_notes = _baseline_notes(baseline or {}) + correlation_notes if everything else []
    notes = _notes(query, report.sources, summary.patterns_found - len(patterns), summary.series_left_out,
                   searched=bool(asked.targets)) + _asked_notes(asked, alert_rows) + correlation_notes

    return {
        "version": VERSION,
        "collected_at": _iso(collected_at),
        "window": {"start": _iso(query.start), "end": _iso(query.end)} if query else None,
        # what the alerts name: it says what the AI may read and where a fix may run, and a log line must not widen it
        "entities": {"hosts": [name for name in query.hosts if name not in asked.target_hosts],
                     "services": [name for name in query.services if name not in asked.target_services],
                     "users": list(query.users)}
        if query else {"hosts": [], "services": [], "users": []},
        "dependencies": list(asked.dependencies),
        # what depends on what, for the AI when it builds the cause chains (grc.modules.helpdesk_native.rca.rca.report)
        "topology": questions.relations(topology, [
            *(query.services if query else ()), *asked.dependencies, *(row["service"] for row in alert_rows),
            *(onset.get("service") for onset in correlation["onsets"])]),
        "sources": [{**source.model_dump(mode="json"), "queries": storable(source.queries)} for source in report.sources],
        "notes": notes,
        "alerts": alert_rows,
        "patterns": patterns,
        "records": kept_rows,
        "metrics": series,
        "correlation": correlation,
        "stats": {
            "records": len(everything), "measurements": len(everything) - len(records), "series": len(series),
            "records_kept": len(kept_rows), "patterns": summary.patterns_found,
            "patterns_kept": len(patterns), "alerts": len(alerts), "masked": redact.summary(),
            "verified": {"yes": sum(r.verified is True for r in everything),
                         "no": sum(r.verified is False for r in everything),
                         "unknown": sum(r.verified is None for r in everything)},
            "onsets": len(correlation["onsets"]), "chains": len(correlation["chains"]),
        },
    }


def _together(collector, wanted: dict[str, EvidenceQuery],
              only: Mapping[str, list[str]] | None = None) -> dict[str, EvidenceReport]:
    """Several questions at once; ``only``: question -> the sources to ask (all by default). One that fails
    leaves its answer empty."""
    def ask(name: str) -> EvidenceReport:
        try:
            return collector.collect(wanted[name], *([only[name]] if name in (only or {}) else []))
        except Exception:
            logger.exception("an evidence query failed", extra={"question": name})
            return EvidenceReport(records=[], sources=[])

    if not wanted:
        return {}
    with ThreadPoolExecutor(max_workers=len(wanted), thread_name_prefix="evidence-more") as pool:
        return dict(zip(wanted, pool.map(ask, wanted)))


def _follow_ups(query: EvidenceQuery, report: EvidenceReport, window: Window, opened: datetime.datetime | None,
                topology: Mapping[str, Iterable[str]] | None,
                searched: Asked) -> tuple[dict[str, EvidenceQuery], dict, Asked]:
    """After the incident's answer: the part of the window a source that cut its answer did not reach, up to
    ONSET_AFTER past the first alert (that source only); and the services the incident's (and its hosts')
    depend on, over the window's start to ONSET_AFTER past the first alert."""
    onset_end = min(window.end, window.first + questions.ONSET_AFTER)
    if onset_end <= query.start:
        onset_end = query.end
    wanted, only = {}, {}
    cut = questions.cut_sources(report)
    unreached_end = min(onset_end, questions.reached(report, cut) or onset_end) if cut else query.start
    if query.start < unreached_end < query.end:  # asking the whole window again would give the same answer
        wanted[questions.ONSET], only[questions.ONSET] = query.model_copy(update={"end": unreached_end}), cut
    depended_on = questions.dependencies(topology, [*query.services,
                                                    *questions.host_services(report.records, query.hosts)])
    if depended_on:
        wanted[questions.DEPENDENCIES] = EvidenceQuery(start=query.start, end=onset_end, services=depended_on,
                                                       limit=MAX_RECORDS)
    return wanted, only, replace(searched, opened=opened, dependencies=depended_on,
                                 dependencies_window=(query.start, onset_end) if depended_on else None,
                                 onset=(query.start, unreached_end) if questions.ONSET in wanted else None)


def _about_targets(collector, targets: tuple[str, ...], start: datetime.datetime,
                   end: datetime.datetime) -> dict[str, EvidenceReport]:
    return _together(collector, {name: TextQuestion(start=start, end=end, text=name, limit=questions.TARGET_RECORDS)
                                 for name in targets})


def _about_mentions(start: datetime.datetime, end: datetime.datetime, searched: Asked) -> EvidenceQuery | None:
    """The question about the hosts and services that mention what the alerts test."""
    if not searched.target_hosts and not searched.target_services:
        return None
    return EvidenceQuery(start=start, end=end, limit=MAX_RECORDS, hosts=searched.target_hosts,
                         services=searched.target_services)


def collect_evidence(tenant_id: str, incident, alerts: list[AlertDto], now: datetime.datetime | None = None,
                     collector: EvidenceBl | None = None,
                     topology_loader: Callable[[str], Mapping | None] = load_topology) -> dict:
    now = now or datetime.datetime.now(UTC)
    named = incident_query(incident, alerts, now)
    fields = grouping_settings.load(tenant_id).fields
    targets = questions.tested_targets(alerts, fields)
    if named is None and not targets:
        return build_bundle(None, EvidenceReport(records=[], sources=[]), alerts, now)
    collector = collector or EvidenceBl(tenant_id)
    start, end = incident_window(incident, alerts, now)
    mentions = _about_targets(collector, targets, start, end)
    searched = questions.targets_asked(alerts, fields, mentions, *((named.hosts, named.services) if named else ()))
    mentioned = _about_mentions(start, end, searched)
    query = named or mentioned
    if query is None:
        return build_bundle(None, questions.merged(EvidenceReport(records=[], sources=[]), mentions), alerts, now,
                            asked=searched)
    topology = topology_loader(tenant_id)
    report = collector.collect(query)  # first and alone: the other questions never compete with it for a source
    wanted, only, asked = _follow_ups(query, report, incident_times(incident, alerts, now),
                                      opened_by_avacom(incident), topology, searched)
    if named is not None and mentioned is not None:  # apart: they never push out what the alerts name
        wanted = {**wanted, questions.MENTIONED: mentioned}
    # the baselines name the dependencies too, so that their routine lines are known as routine
    baselines = baseline_queries(query.model_copy(update={
        "hosts": tuple(dict.fromkeys([*query.hosts, *asked.target_hosts]))[:MAX_NAMES],
        "services": tuple(dict.fromkeys([*query.services, *asked.target_services, *asked.dependencies]))[:MAX_NAMES]}))
    answers = _together(collector, {**wanted, **baselines}, only)
    follow_ups = {**{name: answers[name] for name in wanted}, **mentions}
    return build_bundle(query, questions.merged(report, follow_ups) if follow_ups else report, alerts, now,
                        baseline={name: answers[name] for name in baselines}, topology=topology, asked=asked)
