# Ported from Avacom (avacom/rca/fault_map/reading.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""How the fault map reads an incident: its alerts, the evidence bundle and the RCA, into the parts of the map
(``grc.modules.helpdesk_native.rca.rca.fault_map``)."""

import dataclasses
import re
from typing import Iterable, Literal

from grc.modules.helpdesk_native.rca.rca import fix_safety
from grc.modules.helpdesk_native.rca.rca.correlation import host_key, service_key
from grc.modules.helpdesk_native.rca.rca.fault_map.signals import Item
from grc.modules.helpdesk_native.rca.rca.trust import leading

_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_HOST_LIKE = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)+$")


def names_in(text: str, known: Iterable[str]) -> list[str]:
    """The known hosts and services a text mentions, in the order it mentions them: a word as a service's name,
    else as a host's (db-01.bank.local is db-01; 10.1.1.2 stays whole)."""
    known, found = set(known), []
    for word in _WORD.findall(str(text or "")):
        word = word.rstrip("._-")
        found += [next((name for name in (service_key(word), host_key(word)) if name in known), None)]
    return list(dict.fromkeys(name for name in found if name))


def _rows(evidence: dict, kind: str) -> list[dict]:
    """The bundle's rows of one kind that have an id; anything else is not evidence the map can cite."""
    return [row for row in evidence.get(kind) or [] if isinstance(row, dict) and isinstance(row.get("id"), str)]


# --- the evidence ------------------------------------------------------------------------------------------
@dataclasses.dataclass(frozen=True)
class Evidence:
    items: dict[str, Item]
    subjects: dict[str, frozenset[str]]   # id -> the hosts and services it is about
    hosts: dict[str, frozenset[str]]      # id -> the hosts alone
    tools: dict[str, tuple[str, ...]]     # id -> the tools that recorded it
    service_of: dict[str, str]            # host -> its service, as the evidence names it
    pattern_of: dict[str, str]            # an example record -> its pattern
    texts: dict[str, str]                 # id -> its words in lower case, to find the hosts it names


def _list(value) -> list:
    return [value] if isinstance(value, str) else list(value or [])


def _pattern_texts(pattern: dict, records: dict[str, dict]) -> tuple[str, ...]:
    """A pattern's example message first: it holds the values the template replaced with <num>."""
    examples = [str(records[i]["message"]) for i in _list(pattern.get("examples"))
                if isinstance(i, str) and records.get(i, {}).get("message")]
    return tuple(examples[:1]) + (str(pattern.get("template") or ""),)


def read_evidence(evidence: dict) -> Evidence:
    records = {r["id"]: r for r in _rows(evidence, "records")}
    items, subjects, hosts, tools, service_of, texts = {}, {}, {}, {}, {}, {}

    def note(item: Item, host_names: list, service_names: list, recorded_by: list) -> None:
        items[item.id] = item
        hosts[item.id] = frozenset(host_key(str(h)) for h in host_names if h)
        subjects[item.id] = hosts[item.id] | frozenset(service_key(str(s)) for s in service_names if s)
        tools[item.id] = tuple(str(tool) for tool in recorded_by if tool)
        texts[item.id] = " ".join(item.texts).lower()
        if len(host_names) == 1 and len(service_names) == 1 and host_names[0] and service_names[0]:
            service_of.setdefault(host_key(str(host_names[0])), str(service_names[0]))

    for alert in _rows(evidence, "alerts"):
        note(Item(id=alert["id"], kind="alert", severity=alert.get("severity"),
                  texts=(str(alert.get("name") or ""), str(alert.get("description") or ""))),
             [alert.get("host")], [alert.get("service")], _list(alert.get("source")))
    for pattern in _rows(evidence, "patterns"):
        note(Item(id=pattern["id"], kind="pattern", texts=_pattern_texts(pattern, records),
                  severity=pattern.get("severity")), _list(pattern.get("hosts")), _list(pattern.get("services")),
             _list(pattern.get("modules")) + _list(pattern.get("sources")))
    for record in records.values():
        note(Item(id=record["id"], kind="record", texts=(str(record.get("message") or ""),),
                  severity=record.get("severity"), category=record.get("category")),
             [record.get("host")], [record.get("service")], [record.get("module"), record.get("source")])
    for metric in _rows(evidence, "metrics"):
        note(Item(id=metric["id"], kind="metric", texts=(str(metric.get("metric") or ""),), series=metric),
             [metric.get("host")], [metric.get("service")], [metric.get("module"), metric.get("source")])
    pattern_of = {record_id: str(record["pattern"]) for record_id, record in records.items() if record.get("pattern")}
    return Evidence(items, subjects, hosts, tools, service_of, pattern_of, texts)


# --- the parts of the map, while it is built ---------------------------------------------------------------
@dataclasses.dataclass
class Part:
    key: str
    name: str
    kind: Literal["host", "service"]
    service: str | None = None
    alerts: list[dict] = dataclasses.field(default_factory=list)
    verdicts: list[dict] = dataclasses.field(default_factory=list)
    symptom: bool = False           # the probable cause cites evidence about it
    incident_service: bool = False  # one of the incident's services, standing for itself on the map
    words_only: bool = False        # a host only the evidence's words name

    @property
    def id(self) -> str:
        return f"{self.kind}:{self.key}"


class Parts(dict):
    """The map's parts by key, each added once."""

    def host(self, name: str, service: str | None = None) -> Part:
        part = self.setdefault(host_key(name), Part(key=host_key(name), name=str(name).strip(), kind="host"))
        if part.service is None and service:
            part.service = str(service)
        return part

    def service(self, name: str) -> Part:
        return self.setdefault(service_key(name), Part(key=service_key(name), name=str(name).strip(), kind="service"))

    def represented(self, name: str) -> bool:
        """Whether a service (by its key) shows on the map: as itself, or as a host of it."""
        return name in self or any(service_key(part.service) == name for part in self.values() if part.service)


def add_alerts(parts: Parts, alerts: list[dict]) -> None:
    for alert in alerts:
        if alert.get("host"):
            parts.host(alert["host"], alert.get("service")).alerts.append(alert)
        elif alert.get("service"):
            parts.service(alert["service"]).alerts.append(alert)


# --- the RCA -----------------------------------------------------------------------------------------------
def outcome_of(report: dict | None) -> str:
    if not isinstance(report, dict):
        return "not_analyzed"
    statement = str(probable_cause(report).get("statement") or "")
    if fix_safety.no_fault(statement, str(report.get("category") or "")):
        return "no_fault"
    if fix_safety.undetermined(statement):
        return "undetermined"
    return "root_cause"


def probable_cause(report: dict) -> dict:
    cause = report.get("probable_cause")
    return cause if isinstance(cause, dict) else {}


def ids(value) -> list[str]:
    """The ids a list cites; anything else cites none."""
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def own_hypothesis(report: dict) -> dict | None:
    """The hypothesis the probable cause states: the one it names; in an answer from before that field, the one
    the AI put first."""
    hypotheses = [h for h in report.get("hypotheses") or [] if isinstance(h, dict) and h.get("status")]
    cause = probable_cause(report)
    if "hypothesis" in cause:  # None when the AI named none that exists (grc.modules.helpdesk_native.rca.rca.report.check)
        return next((h for h in hypotheses if cause["hypothesis"] and h.get("id") == cause["hypothesis"]), None)
    return leading(hypotheses) if hypotheses else None


def cited(report: dict) -> list[str]:
    """What the probable cause rests on: its citations, then its hypothesis' evidence for it."""
    own = own_hypothesis(report) or {}
    return list(dict.fromkeys([*ids(probable_cause(report).get("citations")), *ids(own.get("evidence_for"))]))


@dataclasses.dataclass(frozen=True)
class Names:
    """The hosts and services the map knows, to read names out of the RCA's words."""

    hosts: frozenset[str]
    services: frozenset[str]
    service_hosts: dict[str, frozenset[str]]  # service -> its hosts

    @property
    def every(self) -> frozenset[str]:
        return self.hosts | self.services


def known_names(parts: Parts, seen: Evidence, services: Iterable[str]) -> Names:
    """``services``: the topology's services near the incident."""
    hosts = {part.key for part in parts.values() if part.kind == "host"} | {
        host for names in seen.hosts.values() for host in names}
    named = {name for item_id, names in seen.subjects.items() for name in names - seen.hosts[item_id]}
    service_names = ({part.key for part in parts.values() if part.kind == "service"} | named | set(services)
                     | {service_key(part.service) for part in parts.values() if part.service}) - hosts
    service_hosts: dict[str, set[str]] = {}
    pairs = [(service_key(part.service), part.key) for part in parts.values() if part.kind == "host" and part.service]
    for service, host in pairs + [(service_key(service), host) for host, service in seen.service_of.items()]:
        service_hosts.setdefault(service, set()).add(host)
    return Names(hosts=frozenset(hosts), services=frozenset(service_names),
                 service_hosts={service: frozenset(found) for service, found in service_hosts.items()})


def _weights(report: dict, seen: Evidence) -> dict[str, int]:
    """How much of what the probable cause rests on is about each host; an alert counts half."""
    weight: dict[str, int] = {}
    for item_id in cited(report):
        for host in seen.hosts.get(item_id, ()):
            weight[host] = weight.get(host, 0) + (1 if seen.items[item_id].kind == "alert" else 2)
    return weight


def root_of(report: dict, seen: Evidence, names: Names) -> tuple[str, bool] | None:
    """The root's key, and whether it is a host only the evidence's words name; None when nothing places it."""
    weight = _weights(report, seen)

    def heaviest(hosts: Iterable[str]) -> str | None:
        hosts = sorted(hosts)
        return max(hosts, key=lambda host: weight.get(host, 0)) if hosts else None

    def place(text: str, allow_new: bool) -> tuple[str, bool] | None:
        mentioned = names_in(text, names.every)
        host = next((name for name in mentioned if name in names.hosts), None)
        if host:
            return host, False
        if allow_new:
            words = [host_key(word.rstrip("._-")) for word in _WORD.findall(text)]
            new = next((word for word in words if _HOST_LIKE.match(word) and any(c.isdigit() for c in word)
                        and word not in names.services), None)
            if new:
                return new, True
        service = next((name for name in mentioned if name in names.services), None)
        return ((heaviest(names.service_hosts.get(service, ())) or service), False) if service else None

    cause = probable_cause(report)
    found = place(str(report.get("component") or ""), True) or place(str(cause.get("statement") or ""), False)
    if found:
        return found
    host = heaviest(host for host, count in weight.items() if count)
    return (host, False) if host else None


def _subjects_of(hypothesis: dict, seen: Evidence, names: Names) -> list[str]:
    """The hosts and services a hypothesis is about: those it names, else those its evidence is about."""
    named = names_in(hypothesis.get("statement") or "", names.every)
    if named:
        return named
    return sorted({name for item_id in ids(hypothesis.get("evidence_for")) for name in seen.subjects.get(item_id, ())})


def _parts_for(parts: Parts, subjects: Iterable[str], names: Names, seen: Evidence) -> list[Part]:
    """The parts that stand for these names: a host; a service's hosts the map already shows, else all its
    hosts; else the service itself."""
    found: list[Part] = []
    for name in subjects:
        hosts = sorted(names.service_hosts.get(name, ()))
        if name in names.hosts:
            found.append(parts.host(name, seen.service_of.get(name)))
        elif hosts:
            shown = [host for host in hosts if host in parts]
            found += [parts.host(host, seen.service_of.get(host)) for host in shown or hosts]
        elif name in names.services:
            found.append(parts.service(name))
    return list({part.key: part for part in found}.values())


def add_report(parts: Parts, report: dict, seen: Evidence, names: Names) -> str | None:
    """Places the RCA on the parts: its root, the subjects of its hypotheses and the symptoms the probable
    cause cites. Returns the root's key."""
    own = own_hypothesis(report)
    root = None
    if outcome_of(report) == "root_cause" and (found := root_of(report, seen, names)):
        name, words_only = found
        part = parts.host(name, seen.service_of.get(name)) if name in names.hosts or words_only \
            else parts.service(name)
        part.words_only = words_only and not part.alerts
        root = part.key
    for hypothesis in report.get("hypotheses") or []:
        if not isinstance(hypothesis, dict) or (hypothesis is own and root):
            continue
        for part in _parts_for(parts, _subjects_of(hypothesis, seen, names), names, seen):
            if part.key != root:
                part.verdicts.append(hypothesis)
    if own and root:
        parts[root].verdicts.append(own)
    for item_id in ids(probable_cause(report).get("citations")):
        for host in seen.hosts.get(item_id, ()):
            if host != root:
                parts.host(host, seen.service_of.get(host)).symptom = True
    return root


def about(part: Part, seen: Evidence) -> list[str]:
    """The evidence about a part: a host's by its host or by its name in the words, a service's by its name
    (and no host)."""
    if part.kind == "service":
        return [i for i, names in seen.subjects.items() if part.key in names and not seen.hosts[i]]
    named = re.compile(rf"(?<![\w.-]){re.escape(part.key)}(?![\w-])")
    return [i for i in seen.items if part.key in seen.hosts[i] or (part.key in seen.texts[i]
                                                                  and named.search(seen.texts[i]))]
