# Ported from Avacom (avacom/rca/correlation.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""Phase 6.8: relate the sources to each other before the AI reads anything.

The collector (``grc.modules.helpdesk_native.rca.rca.evidence``) gives what every source recorded in the
incident's window. Here, code works out which anomaly came first and what
followed from it:

1. Baseline. The sources are asked again about the same window a day earlier
   and about the hour before the window (shifting the window back by only an
   hour would overlap it: it lasts at least 65 minutes). An event-log pattern
   also recorded a day earlier is routine unless it is now much more frequent;
   a metric is compared with its level then. Without a day-earlier answer, the
   hour before is the baseline.
2. Onsets. Per module, host and service, when its anomaly started: a metric's
   change point (it leaves its baseline band and stays out) or the crossing of
   its threshold, a new event-log pattern's first record. A pattern seen in the
   hour before, but not a day earlier, began before the window.
3. Links. An onset leads to a later one when both name the same host or
   service, or the service topology relates their services (at most MAX_HOPS
   dependencies apart), and the earlier anomaly was still going on, or seen at
   most MAX_LEAD before, when the later one started.
4. Chains. From each onset, everything it leads to. A chain scores for how
   early in the window its root is, how many of the incident's alerts it
   explains, how many of its services depend on the root's (upstream) and how
   big the root's change is. The best MAX_CHAINS, none rooted inside another,
   become findings C1-C3 with their evidence ids, for the AI to confirm or
   reject. An onset only the question about the incident's dependencies found
   (``grc.modules.helpdesk_native.rca.rca.questions``) leads a chain when its change is an error's or
   bigger: below that it is a dependency's routine chatter, early in the window
   and upstream of everything, and it would outrank the incident's own fault.

The same evidence always gives the same chains: nothing here is random or asks the AI.
"""

import datetime
import logging
import os
import re
import statistics
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, Iterable, Mapping

from grc.modules.helpdesk_native.rca.providers.base_evidence_provider import EvidenceQuery, EvidenceRecord
from grc.modules.helpdesk_native.rca.rca.metrics import SEVERITY_RANK, measurement, series_key, threshold_of
from grc.modules.helpdesk_native.rca.rca.patterns import TemplateMiner

UTC = datetime.timezone.utc
DAY, HOUR = "day", "hour"          # the baseline windows
NEW, MORE_FREQUENT, THRESHOLD, CHANGE = "new pattern", "more frequent", "threshold", "change"
KIND_ORDER = {NEW: 0, MORE_FREQUENT: 1, THRESHOLD: 2, CHANGE: 3}   # same time: the log line first
MAX_HOPS = 3                       # service dependencies between two linked onsets
MAX_ONSETS = 200                   # the earliest are kept
MAX_CHAINS = 3
MAX_STEPS = 20                     # steps shown per chain
BAND_STDDEVS = 3.0                 # a metric leaves its baseline band by more than 3 standard deviations
BAND_SHARE = 0.10                  # ... and more than 10% of its baseline level
MIN_BAND = 1e-9
SUSTAIN = 2                        # points in a row outside the band make a change point
SELF_BASELINE_POINTS = 3           # without a baseline, a series' first points are its normal level
BASELINE_SIMILARITY = 0.8          # share of a line's positions that must match a pattern to count as it
RATE_FACTOR = 3.0                  # a routine pattern this many times as frequent as in the baseline changed
MIN_MORE_FREQUENT = 5              # ... when it has at least this many records
WARNING = SEVERITY_RANK["warning"]  # without a baseline, only warnings and worse count as new
ERROR = SEVERITY_RANK["error"]
# Service Topology rows of these environments are left out: log records do not say their environment
NON_PRODUCTION = ("dev", "development", "test", "testing", "qa", "uat", "staging", "stage", "sandbox")
WEIGHTS = {"earliest": 0.35, "alerts": 0.30, "upstream": 0.20, "size": 0.15}
logger = logging.getLogger(__name__)


def _minutes(name: str, default: int) -> datetime.timedelta:
    try:
        return datetime.timedelta(minutes=max(0, int(os.environ.get(name, default))))
    except ValueError:
        return datetime.timedelta(minutes=default)


MAX_LEAD = _minutes("AVACOM_RCA_MAX_LEAD_MINUTES", 10)  # two samples of a 5-minute poller


# --- the baseline windows ---------------------------------------------------------------
def baseline_windows(start: datetime.datetime, end: datetime.datetime) -> dict[str, tuple]:
    """The same window a day earlier and the hour before the window; neither overlaps it. For a window
    longer than a day, the day before it."""
    day = datetime.timedelta(days=1)
    return {DAY: (start - day, min(end - day, start)), HOUR: (start - datetime.timedelta(hours=1), start)}


def baseline_queries(query: EvidenceQuery) -> dict[str, EvidenceQuery]:
    """The incident's question, asked about the baseline windows."""
    return {name: query.model_copy(update={"start": start, "end": end})
            for name, (start, end) in baseline_windows(query.start, query.end).items()}


# --- what the collector saw ---------------------------------------------------------------
@dataclass(frozen=True)
class Observations:
    """The incident window as the collector summarized it, with the ids the bundle gave."""

    start: datetime.datetime
    end: datetime.datetime
    events: list[EvidenceRecord]            # event-log records, in time order
    patterns: list[str | None]              # each event's pattern id (P..); None when the bundle left it out
    measurements: list[EvidenceRecord]
    series_ids: dict[tuple, str]            # ``series_key`` -> M.., for the series the bundle kept
    alerts: list[dict]                      # the bundle's alert rows (A..)
    text: Callable[[EvidenceRecord], str]   # an event's line, as it was mined into patterns


@dataclass(frozen=True)
class Onset:
    """When one module saw one host's or service's anomaly start."""

    evidence: str                 # the id an analysis cites: M.. or P..
    kind: str                     # NEW, MORE_FREQUENT, THRESHOLD or CHANGE
    at: datetime.datetime         # when it started
    until: datetime.datetime      # when it was last seen
    module: str
    host: str
    service: str
    size: float                   # how big the change is, 0..1
    before_window: bool = False   # it started in the hour before the window
    detail: dict = field(default_factory=dict)


def _iso(moment: datetime.datetime | None) -> str | None:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z") if moment else None


def _parse(value) -> datetime.datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        moment = datetime.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def _rank(severity: str | None) -> int:
    return SEVERITY_RANK.get((severity or "").lower(), -1)


def host_key(name: str | None) -> str:
    """A host as sources may name it: lower case, without a port or its domain (an IP stays whole)."""
    host = (name or "").strip().lower()
    if host.startswith("["):                      # [2001:db8::1]:443
        host = host[1:].split("]", 1)[0]
    elif host.count(":") == 1:                    # db-core-01:5432 (an IPv6 address has more colons)
        host = re.sub(r":\d{1,5}$", "", host)
    short = host.split(".", 1)[0]
    return host if ":" in host or short.isdigit() else short


def service_key(name: str | None) -> str:
    return (name or "").strip().lower()


# --- the service topology -------------------------------------------------------------------
class Topology:
    """Which services a service depends on, from Avacom's Service Topology."""

    def __init__(self, depends_on: Mapping[str, Iterable[str]] | None):
        self._calls = {service_key(service): {service_key(d) for d in deps}
                       for service, deps in (depends_on or {}).items()}
        self._below: dict[str, frozenset] = {}

    def __bool__(self) -> bool:
        return any(self._calls.values())

    def below(self, service: str | None) -> frozenset:
        """The services this one depends on, at most MAX_HOPS dependencies away."""
        name = service_key(service)
        if name not in self._below:
            found, frontier = set(), {name}
            for _ in range(MAX_HOPS):
                frontier = {d for f in frontier for d in self._calls.get(f, ())} - found - {name}
                found |= frontier
            self._below[name] = frozenset(found)
        return self._below[name]

    def depends(self, service: str | None, on: str | None) -> bool:
        return bool(service and on) and service_key(on) in self.below(service)


def load_topology(tenant_id: str) -> dict[str, frozenset] | None:
    """Service -> the services it depends on, leaving out NON_PRODUCTION environments; None when the
    topology cannot be read."""
    from sqlalchemy import func, or_
    from grc.modules.helpdesk_native.rca.compat.sql import select

    from grc.modules.helpdesk_native.rca.compat.db import existed_or_new_session
    from grc.modules.helpdesk_native.rca.compat.models import TopologyService, TopologyServiceDependency

    try:
        with existed_or_new_session() as session:
            production = or_(TopologyService.environment.is_(None),
                             func.lower(TopologyService.environment).not_in(NON_PRODUCTION))
            names = dict(session.exec(select(TopologyService.id, TopologyService.service)
                                      .where(TopologyService.tenant_id == tenant_id, production)).all())
            pairs = session.exec(
                select(TopologyServiceDependency.service_id, TopologyServiceDependency.depends_on_service_id)
                .join(TopologyService, TopologyService.id == TopologyServiceDependency.service_id)
                .where(TopologyService.tenant_id == tenant_id)).all()
    except Exception:
        logger.exception("could not read the service topology", extra={"tenant_id": tenant_id})
        return None
    depends: dict[str, set] = {}
    for caller, callee in pairs:
        if caller in names and callee in names:
            depends.setdefault(names[caller], set()).add(names[callee])
    return {service: frozenset(callees) for service, callees in depends.items()}


# --- onsets: event-log patterns ---------------------------------------------------------------
def _entity(record: EvidenceRecord) -> tuple[str, str, str]:
    return record.module, record.host or "", record.service or ""


def _pattern_history(seen: Observations, reference: list | None, lookback: list) -> tuple[list, Counter, dict]:
    """Each event's pattern, how often each pattern occurs in the baseline, and when each pattern
    first occurs per entity in the hour before. The miner learns the window, as the bundle did; a
    baseline line only counts for a pattern it matches closely (BASELINE_SIMILARITY), so a routine
    "remounted read-write" does not hide a new "remounted read-only"."""
    miner = TemplateMiner()
    mined = [miner.add(seen.text(event)) for event in seen.events]

    def pattern(record: EvidenceRecord) -> int | None:
        return miner.match(seen.text(record), BASELINE_SIMILARITY) if measurement(record) is None else None

    counts = Counter(index for index in map(pattern, reference or []) if index is not None)
    earlier: dict = {}
    for record in lookback:
        index = pattern(record)
        if index is not None:
            key = (index, _entity(record))
            earlier[key] = min(earlier.get(key, record.timestamp), record.timestamp)
    return mined, counts, earlier


def _severity_size(rank: int) -> float:
    return round(max(0.15, min(1.0, (rank - 1) / 7)), 3)


def _pattern_kind(count: int, in_reference: int, has_reference: bool, scale: float) -> str | None:
    """NEW, MORE_FREQUENT, or None for a routine pattern. ``scale``: window length / baseline length."""
    if not has_reference or not in_reference:
        return NEW
    rate = count / (in_reference * scale)
    return MORE_FREQUENT if rate >= RATE_FACTOR and count >= MIN_MORE_FREQUENT else None


def _burst(times: list[datetime.datetime], end: datetime.datetime, per_second: float) -> int:
    """Where a pattern's densest tail begins: the record from which the most records exceed what
    RATE_FACTOR times its baseline rate (records per second) would give until the window's end."""
    def excess(index: int) -> float:
        return len(times) - index - RATE_FACTOR * per_second * (end - times[index]).total_seconds()

    return max(range(len(times)), key=lambda index: (excess(index), -index))


def _pattern_onsets(seen: Observations, reference: list | None, lookback: list,
                    reference_seconds: float) -> tuple[list[Onset], int]:
    """The onsets, and how many error or worse patterns were left out as routine."""
    mined, counts, earlier = _pattern_history(seen, reference, lookback)
    totals = Counter(mined)
    heard = {record.module for record in reference or []}   # a module the baseline has nothing from: no baseline
    scale = (seen.end - seen.start).total_seconds() / reference_seconds
    groups: dict[tuple, list[int]] = {}
    for index, event in enumerate(seen.events):
        if seen.patterns[index]:
            groups.setdefault((mined[index], _entity(event)), []).append(index)
    onsets, routine = [], set()
    for (pattern, entity), members in groups.items():
        kind = _pattern_kind(totals[pattern], counts[pattern], entity[0] in heard, scale)
        worst = max(_rank(seen.events[i].severity) for i in members)
        if kind is None and worst >= ERROR:
            routine.add(pattern)
        if kind is None or (entity[0] not in heard and worst < WARNING):
            continue
        times = [seen.events[i].timestamp for i in members]
        start = _burst(times, seen.end, counts[pattern] / reference_seconds) if kind == MORE_FREQUENT else 0
        began = earlier.get((pattern, entity)) if kind == NEW else None
        onsets.append(Onset(
            evidence=seen.patterns[members[0]], kind=kind, at=began or times[start], until=times[-1],
            module=entity[0], host=entity[1], service=entity[2], size=_severity_size(worst),
            before_window=began is not None,
            detail={"severity": max((seen.events[i].severity for i in members), key=_rank),
                    "count": len(members) - start}))
    return onsets, len(routine)


# --- onsets: metric series ---------------------------------------------------------------------
def _series_points(records: Iterable[EvidenceRecord]) -> dict[tuple, list[tuple]]:
    """series_key -> [(time, value, threshold)] in time order."""
    groups: dict[tuple, list[tuple]] = {}
    for record in records:
        found = measurement(record)
        if found:
            metric, value, unit = found
            groups.setdefault(series_key(record, metric, unit), []).append(
                (record.timestamp, value, threshold_of(record)))
    return {key: sorted(points, key=lambda point: point[0]) for key, points in groups.items()}


def _band(values: list[float]) -> tuple[float, float]:
    level = statistics.fmean(values)
    spread = statistics.pstdev(values) if len(values) > 1 else 0.0
    return level, max(BAND_STDDEVS * spread, BAND_SHARE * abs(level), MIN_BAND)


def _side(value: float, level: float, band: float) -> int:
    return 1 if value > level + band else -1 if value < level - band else 0


def _change_point(scan: list[tuple], level: float, band: float) -> datetime.datetime | None:
    """The first point outside the band that the next points confirm (SUSTAIN in a row, same side)."""
    for index, (at, value, _) in enumerate(scan):
        side, run = _side(value, level, band), scan[index:index + SUSTAIN]
        if side and len(run) == SUSTAIN and all(_side(v, level, band) == side for _, v, _ in run):
            return at
    return None


def _crossing(timeline: list[tuple], threshold: float | None, normal: list[tuple]) -> datetime.datetime | None:
    """When the series first reached its threshold, unless that is normal for it."""
    if threshold is None or any(value >= threshold for _, value, _ in normal):
        return None
    if not normal and timeline and timeline[0][1] >= threshold:
        return None  # already there when the window began: not an onset we can date
    return next((at for at, value, _ in timeline if value >= threshold), None)


def _metric_onset(series_id: str, key: tuple, timeline: list[tuple], normal: list[tuple]) -> Onset | None:
    if normal:
        base, scan = [value for _, value, _ in normal], timeline
    elif len(timeline) > SELF_BASELINE_POINTS + 1:
        base, scan = [value for _, value, _ in timeline[:SELF_BASELINE_POINTS]], timeline[SELF_BASELINE_POINTS:]
    else:
        base, scan = None, timeline
    level, band = _band(base) if base else (None, None)
    change = _change_point(scan, level, band) if base else None
    limit = next((t for _, _, t in reversed(timeline) if t is not None), None)
    crossing = _crossing(timeline, limit, normal)
    if change is None and crossing is None:
        return None
    at, kind = min(((moment, kind) for moment, kind in ((crossing, THRESHOLD), (change, CHANGE)) if moment),
                   key=lambda found: (found[0], KIND_ORDER[found[1]]))  # at the same time: the threshold
    after = [point for point in scan if point[0] >= at] or timeline[-1:]

    def anomalous(value: float) -> bool:
        return bool(level is not None and _side(value, level, band)) or (limit is not None and value >= limit)

    peak = max(after, key=lambda point: abs(point[1] - level) if level is not None else point[1])
    until = max((point[0] for point in after if anomalous(point[1])), default=at)
    relative = abs(peak[1] - level) / max(abs(level), band) if level is not None else 1.0
    _, module, host, service, metric, unit = key
    return Onset(evidence=series_id, kind=kind, at=at, until=until, module=module, host=host, service=service,
                 size=round(relative / (1 + relative), 3),
                 detail={"metric": metric, "unit": unit or None, "baseline": round(level, 3) if base else None,
                         "peak": round(peak[1], 3), "peak_at": _iso(peak[0]), "threshold": limit,
                         "crossed_at": _iso(crossing)})


def _metric_onsets(seen: Observations, reference: list | None, lookback: list) -> list[Onset]:
    now, before, normal = _series_points(seen.measurements), _series_points(lookback), _series_points(reference or [])
    onsets = []
    for key, points in now.items():
        if key in seen.series_ids:
            onset = _metric_onset(seen.series_ids[key], key, before.get(key, []) + points, normal.get(key, []))
            if onset:
                onsets.append(onset)
    return onsets


# --- links and chains -------------------------------------------------------------------------
def _ordered(onsets: list[Onset], topology: Topology) -> list[Onset]:
    """By time; at the same time, the service others depend on first."""
    upstream = [sum(topology.depends(other.service, onset.service) for other in onsets) for onset in onsets]
    order = sorted(range(len(onsets)), key=lambda i: (onsets[i].at, -upstream[i], KIND_ORDER[onsets[i].kind],
                                                      onsets[i].evidence, onsets[i].module, onsets[i].host,
                                                      onsets[i].service))
    return [onsets[i] for i in order]


def _why(earlier: Onset, later: Onset, topology: Topology) -> tuple[int, str] | None:
    """Why two onsets may be linked, the closest relation first (0: the same host)."""
    if earlier.host and host_key(earlier.host) == host_key(later.host):
        return 0, f"same host {earlier.host}"
    if earlier.service and service_key(earlier.service) == service_key(later.service):
        return 1, f"same service {earlier.service}"
    if topology.depends(later.service, earlier.service):
        return 2, f"{later.service} depends on {earlier.service}"
    if topology.depends(earlier.service, later.service):
        return 2, f"{earlier.service} depends on {later.service}"
    return None


Links = list[dict[int, tuple[int, str]]]   # per onset: the later onsets it leads to -> (closeness, why)


def _links(onsets: list[Onset], topology: Topology) -> Links:
    """For each onset, the later onsets it leads to, and why."""
    links: Links = [{} for _ in onsets]
    for j, later in enumerate(onsets):
        for i, earlier in enumerate(onsets[:j]):
            if earlier.until >= later.at - MAX_LEAD:
                why = _why(earlier, later, topology)
                if why:
                    links[i][j] = why
    return links


def _bits(mask: int) -> list[int]:
    return [index for index in range(mask.bit_length()) if mask >> index & 1]


def _reaches(links: Links, explains: list[int]) -> tuple[list[int], list[int]]:
    """For each onset, as bit sets: the onsets it leads to (itself included) and the alerts they explain.
    Links only go forward, so one pass from the last onset back is enough."""
    reach, explained = [0] * len(links), [0] * len(links)
    for i in range(len(links) - 1, -1, -1):
        reach[i], explained[i] = 1 << i, explains[i]
        for j in links[i]:
            reach[i] |= reach[j]
            explained[i] |= explained[j]
    return reach, explained


def _explained(onset: Onset, alerts: list[dict], topology: Topology) -> int:
    """The alerts this onset can explain, as a bit set: on its host or service, on a service that depends
    on it, or testing what its host's records mention (``served_by``), and not started before it (MAX_LEAD
    allowed for clocks and polling)."""
    explained = 0
    for number, alert in enumerate(alerts):
        started = _parse(alert.get("started"))
        if started is not None and onset.at > started + MAX_LEAD:
            continue
        host, service = alert.get("host"), alert.get("service")
        if (host and host_key(host) == host_key(onset.host)) or (
                service and service_key(service) == service_key(onset.service)) or topology.depends(
                service, onset.service) or (
                onset.host and host_key(onset.host) in {host_key(name) for name in alert.get("served_by") or ()}):
            explained |= 1 << number
    return explained


def _earliest(root: Onset, start: datetime.datetime, end: datetime.datetime) -> float:
    """1 for a root at the window's start (or before it), 0 at its end."""
    return min(1.0, max(0.0, (end - root.at) / max(end - start, datetime.timedelta(seconds=1))))


def _upstream(root: Onset, others: list[Onset], topology: Topology) -> float:
    """The share of the chain's other services that depend on the root's service."""
    others = [o for o in others if o.service and service_key(o.service) != service_key(root.service)]
    return sum(topology.depends(o.service, root.service) for o in others) / len(others) if others else 0.0


def _chain(number: int, members: list[int], onsets: list[Onset], links: Links, ids: list[str],
           score: float, parts: dict, explained: list[str], alerts: int) -> dict:
    shown, steps = members[:MAX_STEPS], []
    for position, member in enumerate(shown):
        # what it follows from: the closest relation (the same host first), then the latest onset
        parent = min((p for p in shown[:position] if member in links[p]),
                     key=lambda p: (links[p][member][0], -p), default=None)
        steps.append({"onset": ids[member], "after": ids[parent] if parent is not None else None,
                      "why": links[parent][member][1] if parent is not None else None,
                      "lag_s": int((onsets[member].at - onsets[parent].at).total_seconds())
                      if parent is not None else None})
    return {"id": f"C{number}", "score": score, "parts": parts, "root": ids[members[0]], "steps": steps,
            "more_steps": len(members) - len(shown),
            "evidence": list(dict.fromkeys(onsets[m].evidence for m in shown)),
            "explains": explained, "alerts": alerts}


def _chatter(onsets: list[Onset], dependencies: Iterable[str], own_hosts: Iterable[str]) -> list[bool]:
    """Per onset: whether it is a change smaller than an error's on a service asked about only as a
    dependency, on a host the incident's question did not name."""
    services, hosts = {service_key(s) for s in dependencies}, {host_key(h) for h in own_hosts}
    least = _severity_size(ERROR)
    return [onset.size < least and service_key(onset.service) in services and host_key(onset.host) not in hosts
            for onset in onsets]


def _chains(onsets: list[Onset], links: Links, alerts: list[dict], topology: Topology,
            window: tuple[datetime.datetime, datetime.datetime], chatter: list[bool]) -> list[dict]:
    reaches, explaining = _reaches(links, [_explained(onset, alerts, topology) for onset in onsets])
    scored = []
    for root, onset in enumerate(onsets):
        members = _bits(reaches[root])
        explained = [alerts[number]["id"] for number in _bits(explaining[root])]
        if chatter[root] or (len(members) < 2 and not explained):
            continue
        parts = {"earliest": _earliest(onset, *window),
                 "alerts": len(explained) / len(alerts) if alerts else 0.0,
                 "upstream": _upstream(onset, [onsets[m] for m in members[1:]], topology), "size": onset.size}
        score = round(sum(WEIGHTS[name] * value for name, value in parts.items()), 3)
        scored.append((-score, root, members, {k: round(v, 2) for k, v in parts.items()}, explained))
    ids = [f"O{number}" for number in range(1, len(onsets) + 1)]
    chosen, covered = [], set()
    for negative, root, members, parts, explained in sorted(scored, key=lambda item: item[:2]):
        if root not in covered and len(chosen) < MAX_CHAINS:
            chosen.append(_chain(len(chosen) + 1, members, onsets, links, ids, -negative, parts, explained,
                                 len(alerts)))
            covered.update(members)
    return chosen


# --- the whole -------------------------------------------------------------------------------
def _onset_row(number: int, onset: Onset) -> dict:
    return {"id": f"O{number}", "evidence": onset.evidence, "kind": onset.kind, "at": _iso(onset.at),
            "until": _iso(onset.until), "module": onset.module, "host": onset.host or None,
            "service": onset.service or None, "size": onset.size, "before_window": onset.before_window,
            **onset.detail}


def _notes(reference: str | None, topology: Topology, dropped: int, routine: int, unheard: list[str]) -> list[str]:
    notes = []
    where = {DAY: "the same window a day earlier", HOUR: "the hour before the window"}.get(reference)
    if routine:
        notes.append(f"{routine} error or worse patterns seen now were also recorded in {where}, so they count "
                     "as routine.")
    if where and unheard:
        notes.append(f"The baseline has nothing from {', '.join(unheard[:10])}: their warnings and worse count as "
                     "new.")
    if reference is None:
        notes.append("No source had records for the same window a day earlier or for the hour before it, so "
                     "there is no baseline: every warning or worse pattern counts as new, and each metric is "
                     "compared with its own first values.")
    elif reference == HOUR:
        notes.append("No source had records for the same window a day earlier; the hour before the window is "
                     "the baseline.")
    if not topology:
        notes.append("No service topology is set up, so anomalies are linked only when they share a host or "
                     "service.")
    if dropped:
        notes.append(f"{dropped} later onsets are left out of the correlation.")
    return notes


def correlate(seen: Observations, baseline: Mapping[str, list[EvidenceRecord]] | None,
              depends_on: Mapping[str, Iterable[str]] | None, dependencies: Iterable[str] = (),
              own_hosts: Iterable[str] = ()) -> tuple[dict, list[str]]:
    """The onsets and the best cause chains (C1..), and notes on what limited them. ``dependencies``: the
    services asked about only because the incident's depend on them; ``own_hosts``: the hosts its question
    named."""
    day, hour = list((baseline or {}).get(DAY) or []), list((baseline or {}).get(HOUR) or [])
    reference_name = DAY if day else HOUR if hour else None
    reference, lookback = (day, hour) if day else (hour or None, [])
    windows = baseline_windows(seen.start, seen.end)
    reference_start, reference_end = windows[reference_name or HOUR]
    reference_seconds = max((reference_end - reference_start).total_seconds(), 60.0)
    topology = Topology(depends_on)
    patterns, routine = _pattern_onsets(seen, reference, lookback, reference_seconds)
    found = patterns + _metric_onsets(seen, reference, lookback)
    onsets = _ordered(found, topology)[:MAX_ONSETS]
    unheard = sorted({r.module for r in seen.events + seen.measurements} - {r.module for r in reference or []})
    chains = _chains(onsets, _links(onsets, topology), seen.alerts, topology, (seen.start, seen.end),
                     _chatter(onsets, dependencies, own_hosts))
    return {
        "baseline": {**{name: {"start": _iso(start), "end": _iso(end),
                               "records": len((baseline or {}).get(name) or [])}
                        for name, (start, end) in windows.items()}, "reference": reference_name},
        "max_lead_minutes": MAX_LEAD.total_seconds() / 60,
        "topology_services": len({*(depends_on or {})} | {d for deps in (depends_on or {}).values() for d in deps}),
        "onsets": [_onset_row(number, onset) for number, onset in enumerate(onsets, 1)],
        "chains": chains,
    }, _notes(reference_name, topology, len(found) - len(onsets), routine, unheard)
