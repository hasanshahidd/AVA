# Ported from Avacom (avacom/rca/fault_map/build.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""Builds the fault map from the incident's alerts, its latest RCA and the topology around it
(``grc.modules.helpdesk_native.rca.rca.fault_map``)."""

import dataclasses

from grc.modules.helpdesk_native.rca.rca.fault_map.answer import (
    STATES,
    Component,
    Edge,
    FaultMap,
    MapAlert,
    MapFault,
    Module,
    SeriesBrief,
    State,
    System,
    Verdict,
)
from grc.modules.helpdesk_native.rca.rca.fault_map.brief import brief
from grc.modules.helpdesk_native.rca.rca.correlation import host_key, service_key
from grc.modules.helpdesk_native.rca.rca.fault_map.reading import (
    Evidence,
    Part,
    Parts,
    about,
    add_alerts,
    add_report,
    cited,
    ids,
    known_names,
    outcome_of,
    own_hypothesis,
    probable_cause,
    read_evidence,
)
from grc.modules.helpdesk_native.rca.rca.fault_map.signals import FAULT_NAMES, MODULES, Facts, Item, fault_of, module_of, series_label
from grc.modules.helpdesk_native.rca.rca.metrics import movement
from grc.modules.helpdesk_native.rca.topologies.blast_radius import BlastRadius, Graph

MAX_COMPONENTS = 60
MAX_EDGES = 80
MAX_ALERTS_SHOWN = 10


@dataclasses.dataclass(frozen=True)
class ServiceInfo:
    name: str
    category: str | None = None
    tags: tuple[str, ...] = ()
    manufacturer: str | None = None
    address: str | None = None
    depends_on: frozenset[str] = frozenset()  # the keys of the services it depends on
    hops: int = 0                             # 0: an incident service; 1: one hop from one


@dataclasses.dataclass(frozen=True)
class Surroundings:
    """The Service Topology around the incident."""

    services: dict[str, ServiceInfo] = dataclasses.field(default_factory=dict)  # service_key(name) -> its facts
    business_service: str | None = None
    present: bool = False


Details = dict[int, tuple[str | None, list[str] | None, str | None]]  # id -> category, tags, manufacturer


def surroundings(graph: Graph, radius: BlastRadius, details: Details | None = None) -> Surroundings:
    """The incident's services and those one hop away, with what the topology says about them, and the
    nearest business service hit."""
    details = details or {}
    near = [(hit.id, 0) for hit in radius.incident_services] + [
        (hit.id, 1) for direction in (radius.upstream, radius.downstream) for hit in direction.services
        if hit.hops == 1]
    services: dict[str, ServiceInfo] = {}
    for service_id, hops in near:
        name, _, address = graph.services[service_id]
        category, tags, manufacturer = details.get(service_id, (None, None, None))
        if service_key(name) in services and services[service_key(name)].hops <= hops:
            continue
        services[service_key(name)] = ServiceInfo(
            name=name, category=category, tags=tuple(tags or ()), manufacturer=manufacturer, address=address,
            hops=hops, depends_on=frozenset(service_key(graph.name(other)) for other in graph.calls.get(service_id, ())))
    business = radius.business_services[0].name if radius.business_services else None
    return Surroundings(services=services, business_service=business, present=radius.topology)


# --- each part on the map ---------------------------------------------------------------------------------
def _info(part: Part, around: Surroundings) -> ServiceInfo | None:
    found = around.services.get(service_key(part.service)) or around.services.get(part.key)
    return found or next((info for info in around.services.values()
                          if info.address and host_key(info.address) == part.key), None)


SEVERITY_RANK = {"critical": 5, "high": 4, "error": 4, "warning": 3, "info": 2, "low": 1}


def _rank(part: Part, root: str | None) -> tuple:
    """Which parts the map shows first when there are too many: by state, then what the probable cause cites,
    then the worst alert and how many."""
    worst = max((SEVERITY_RANK.get(str(a.get("severity") or "").lower(), 0) for a in part.alerts), default=0)
    return STATES.index(_state(part, root)), not part.symptom, -worst, -len(part.alerts), part.name.lower()


def _state(part: Part, root: str | None) -> State:
    if part.key == root:
        return "root_cause"
    if part.alerts or part.symptom or part.incident_service or any(
            v.get("status") in ("likely", "confirmed") for v in part.verdicts):
        return "affected"
    if any(v.get("status") == "ruled_out" for v in part.verdicts):
        return "ruled_out"
    return "uninvolved"


def _affected_reason(part: Part) -> str:
    why = []
    if part.alerts:
        why.append(f"raised {len(part.alerts)} alert{'s' if len(part.alerts) != 1 else ''}")
    if part.symptom:
        why.append("the probable cause cites it as a symptom")
    if part.incident_service and not part.alerts:
        why.append("it is one of the incident's services")
    why += [f"{v.get('id')} is {'confirmed' if v.get('status') == 'confirmed' else 'still open'}: "
            f"{v.get('statement')}" for v in part.verdicts if v.get("status") in ("likely", "confirmed")]
    text = "; ".join(why) or "it is part of the incident"
    return text[0].upper() + text[1:] + "."


def _neighbour_reason(part: Part, around: Surroundings) -> str:
    info = _info(part, around)
    near = sorted(name for name, other in around.services.items() if other.hops == 0)
    calls = [around.services[name].name for name in near if info and name in info.depends_on]
    called = [around.services[name].name for name in near if part.key in around.services[name].depends_on]
    if calls:
        return f"One hop away in the Service Topology: it depends on {', '.join(calls)}."
    if called:
        verb = "depends" if len(called) == 1 else "depend"
        return f"One hop away in the Service Topology: {', '.join(called)} {verb} on it."
    return "One hop away in the Service Topology."


def _reason(part: Part, state: State, suspected: bool, around: Surroundings) -> str:
    if state == "root_cause":
        own = next((v for v in part.verdicts if v.get("id")), None)
        text = "The probable cause names it" + (f" ({own['id']})" if own else "")
        return text + ("; the confidence is low, so it is a suspect." if suspected else ".")
    if state == "ruled_out":
        verdict = next(v for v in part.verdicts if v.get("status") == "ruled_out")
        return f"Ruled out ({verdict.get('id')}): {verdict.get('statement')}"
    if state == "affected":
        return _affected_reason(part)
    return _neighbour_reason(part, around)


def _fault(part: Part, state: State, rests_on: set[str], about_it: list[str], seen: Evidence,
           report: dict | None, foreign: frozenset[str]) -> MapFault | None:
    if state in ("ruled_out", "uninvolved"):
        return None
    alert_items = [Item(id=str(a.get("fingerprint") or a.get("name") or ""), kind="alert",
                        texts=(str(a.get("name") or ""), str(a.get("description") or "")), severity=a.get("severity"))
                   for a in part.alerts if not a.get("id")]  # those the analysis saw are in the evidence
    items = [seen.items[i] for i in about_it] + alert_items
    others = foreign - {part.key}
    found = None
    if state == "root_cause":  # what the probable cause rests on comes first
        found = fault_of([item for item in items if item.id in rests_on], own=part.key, foreign=others)
        fallback = str((report or {}).get("component") or (report or {}).get("category") or "").strip()
        found = found or fault_of(items, fallback=fallback or "Root cause", own=part.key, foreign=others)
    else:
        found = fault_of(items, own=part.key, foreign=others)
    if found is None:
        return None
    return MapFault(kind=found.kind, name=FAULT_NAMES[found.kind], label=found.label,
                    evidence=[i for i in found.evidence if i in seen.items])


def _number(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _moved(series: dict) -> float:
    """How much a series moved (``metrics.movement``); one without a high and a low counts least."""
    try:
        return movement(series)
    except (KeyError, TypeError, AttributeError):
        return -1.0


def _series(about_it: list[str], seen: Evidence) -> SeriesBrief | None:
    series = [seen.items[i].series for i in about_it if seen.items[i].kind == "metric" and seen.items[i].series]
    if not series:
        return None
    top = max(series, key=_moved)
    high = top.get("max") if isinstance(top.get("max"), dict) else {}
    trend = top.get("trend") if isinstance(top.get("trend"), list) else []
    return SeriesBrief(id=top["id"], metric=str(top.get("metric") or ""), unit=top.get("unit") or None,
                       trend=[v for v in map(_number, trend) if v is not None],
                       threshold=_number(top.get("threshold")), max=_number(high.get("value")),
                       crossed_at=top.get("crossed_at") or None, label=series_label(top))


def _map_alert(alert: dict) -> MapAlert:
    return MapAlert(id=alert.get("id"), fingerprint=alert.get("fingerprint"), name=str(alert.get("name") or ""),
                    severity=None if alert.get("severity") is None else str(alert["severity"]),
                    status=None if alert.get("status") is None else str(alert["status"]))


def _verdict(hypothesis: dict) -> Verdict:
    return Verdict(hypothesis=str(hypothesis.get("id") or ""), status=str(hypothesis.get("status") or "likely"),
                   statement=str(hypothesis.get("statement") or ""),
                   evidence_for=ids(hypothesis.get("evidence_for")),
                   evidence_against=ids(hypothesis.get("evidence_against")))


def _tools(part: Part, about_it: list[str], seen: Evidence) -> tuple[str, ...]:
    from_alerts = [str(tool) for alert in part.alerts for tool in alert.get("source") or [] if tool]
    return tuple(dict.fromkeys(from_alerts + [tool for i in about_it if part.key in seen.hosts[i] or
                                              part.kind == "service" for tool in seen.tools[i]]))


# --- the map's shape --------------------------------------------------------------------------------------
def _edges(parts: Parts, shown: set[str], around: Surroundings, root: str | None,
           about_root: list[str], seen: Evidence) -> list[Edge]:
    """Who depends on whom: a host stands for its service. A host only the words name is linked from the
    hosts whose evidence names it."""
    by_service: dict[str, list[Part]] = {}
    for part in (parts[k] for k in shown):
        service = service_key(part.service) if part.kind == "host" and part.service else part.key
        by_service.setdefault(service, []).append(part)
    edges = []
    for service, members in sorted(by_service.items()):
        info = around.services.get(service)
        for other in sorted(info.depends_on if info else ()):
            edges += [Edge(source=source.id, target=target.id, kind="depends_on")
                      for source in members for target in by_service.get(other, []) if source is not target]
    if root and parts[root].words_only:
        edges += [Edge(source=parts[host].id, target=parts[root].id, kind="named_in_evidence")
                  for item_id in about_root for host in sorted(seen.hosts[item_id]) if host != root and host in shown]
    return list({(edge.source, edge.target): edge for edge in edges}.values())[:MAX_EDGES]


def _system(incident, around: Surroundings, alerts: list[dict]) -> System:
    """The business service hit, else the incident service the others are beneath, else the incident."""
    if around.business_service:
        return System(name=around.business_service, kind="business_service")
    near = {name: info for name, info in around.services.items() if info.hops == 0}

    def beneath(name: str) -> int:
        seen, frontier = set(), [name]
        while frontier:
            current = frontier.pop()
            for other in near[current].depends_on if current in near else ():
                if other in near and other not in seen:
                    seen.add(other)
                    frontier.append(other)
        return len(seen)

    if near:
        tops = [name for name in near if not any(name in other.depends_on for other in near.values())] or list(near)
        return System(name=near[max(sorted(tops), key=beneath)].name, kind="service")
    services = [s for s in getattr(incident, "affected_services", None) or [] if isinstance(s, str) and s]
    services += [str(alert["service"]) for alert in alerts if alert.get("service")]
    if services:
        return System(name=services[0], kind="service")
    name = getattr(incident, "user_generated_name", None) or getattr(incident, "ai_generated_name", None)
    return System(name=name or "This incident", kind="incident")


def build_fault_map(incident, alerts: list[dict], analysis: dict | None, around: Surroundings) -> FaultMap:
    """``alerts``: the incident's alerts now, as rows (fingerprint, name, description, severity, status, source,
    host, service, category); ``analysis``: the latest finished RCA's ``id``, ``report`` and ``evidence``, or
    None; ``around``: the topology near the incident."""
    analysis = analysis or {}
    report = analysis.get("report") if isinstance(analysis.get("report"), dict) else None
    evidence = analysis.get("evidence") if isinstance(analysis.get("evidence"), dict) else {}
    seen = read_evidence(evidence)
    by_fingerprint = {a["fingerprint"]: a["id"] for a in evidence.get("alerts") or []
                      if isinstance(a, dict) and isinstance(a.get("id"), str) and a.get("fingerprint")}
    rows = [{**alert, "id": by_fingerprint.get(alert.get("fingerprint"))} for alert in alerts]
    parts = Parts()
    add_alerts(parts, rows)
    names = known_names(parts, seen, around.services)
    root = add_report(parts, report, seen, names) if report else None
    affected = [ServiceInfo(name=s) for s in getattr(incident, "affected_services", None) or []
                if isinstance(s, str) and s.strip()]
    for service in [*around.services.values(), *affected]:  # the services no host on the map stands for
        if not parts.represented(service_key(service.name)):
            parts.service(service.name).incident_service = service.hops == 0

    outcome = outcome_of(report)
    outcome = "unplaced" if outcome == "root_cause" and root is None else outcome
    cause = probable_cause(report) if report else {}
    confidence = cause.get("confidence") if cause.get("confidence") in ("high", "medium", "low") else None
    suspected = root is not None and confidence == "low"
    rests_on = set(cited(report)) if report else set()
    cited_anywhere = _cited_anywhere(report) if report else set()
    hosts = frozenset(k for k, part in parts.items() if part.kind == "host")

    ranked = sorted(parts.values(), key=lambda part: _rank(part, root))
    shown, hidden = ranked[:MAX_COMPONENTS], max(0, len(ranked) - MAX_COMPONENTS)
    components: dict[str, Component] = {}
    abouts: dict[str, list[str]] = {}
    for part in shown:
        state = _state(part, root)
        abouts[part.key] = about(part, seen)
        info = _info(part, around)
        module, placed_by = module_of(Facts(
            name=part.name, service=part.service, category=info.category if info else None,
            tags=info.tags if info else (), manufacturer=info.manufacturer if info else None,
            tools=_tools(part, abouts[part.key], seen),
            alert_categories=tuple(str(a["category"]) for a in part.alerts if a.get("category")),
            rca_category=(report or {}).get("category") if state == "root_cause" else None))
        components[part.key] = Component(
            id=part.id, name=part.name, kind=part.kind, service=part.service, module=module, placed_by=placed_by,
            state=state, reason=_reason(part, state, suspected, around),
            fault=_fault(part, state, rests_on, abouts[part.key], seen, report, hosts),
            alerts=[_map_alert(alert) for alert in part.alerts[:MAX_ALERTS_SHOWN]], alerts_count=len(part.alerts),
            evidence=[i for i in abouts[part.key] if i in cited_anywhere],
            verdicts=[_verdict(v) for v in part.verdicts], series=_series(abouts[part.key], seen))

    modules = []
    for name in MODULES:
        members = [c for c in components.values() if c.module == name]
        if members:
            worst = min((c.state for c in members), key=STATES.index)
            modules.append(Module(name=name, state=worst, components=members))
    root_component = components.get(root) if root else None
    return FaultMap(
        analysis_id=str(analysis["id"]) if analysis.get("id") else None,
        outcome=outcome, topology=around.present, system=_system(incident, around, rows), modules=modules,
        edges=_edges(parts, set(components), around, root, abouts.get(root, []), seen),
        root=root_component.id if root_component else None, confidence=confidence, suspected=suspected,
        hidden_components=hidden,
        brief=brief(report, root_component, abouts[root], seen) if report and root_component else None)


def _cited_anywhere(report: dict) -> set[str]:
    """Every id the RCA cites: its cause, hypotheses, findings and timeline."""
    found = set(cited(report))
    for hypothesis in report.get("hypotheses") or []:
        if isinstance(hypothesis, dict):
            found |= set(ids(hypothesis.get("evidence_for"))) | set(ids(hypothesis.get("evidence_against")))
    for name in ("findings", "timeline"):
        for item in report.get(name) or []:
            if isinstance(item, dict):
                found |= set(ids(item.get("citations")))
    return found
