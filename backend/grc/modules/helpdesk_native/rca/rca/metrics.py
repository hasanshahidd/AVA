# Ported from Avacom (avacom/rca/metrics.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""Performance logs become metric series (Phase 6.3).

A record is a measurement when its attributes name a metric and carry a number,
the shape the module connectors and MSN's agents send:
``{"metric": "disk.used_pct", "value": 98.5, "unit": "%", "threshold": 90}``.
Each module (``EvidenceRecord.module``: the tool that measured it), host,
service and metric is one series: its first, last, lowest and highest value
with their times, when it first reached its threshold, and a few points that
show the trend. An analysis cites a series by its id (M1...).
"""

import datetime
import math

from grc.modules.helpdesk_native.rca.providers.base_evidence_provider import EvidenceRecord

MAX_SERIES = 100
TREND_POINTS = 12
MAX_METRIC_CHARS = 100
SEVERITY_RANK = {"debug": 0, "low": 1, "info": 2, "informational": 2, "notice": 3, "medium": 4,
                 "warning": 5, "error": 6, "high": 6, "critical": 7, "alert": 7, "emergency": 8}


def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def measurement(record: EvidenceRecord) -> tuple[str, float, str] | None:
    """(metric, value, unit) when the record is a measurement."""
    attributes = record.attributes or {}
    metric, value = attributes.get("metric"), _number(attributes.get("value"))
    if not isinstance(metric, str) or not metric.strip() or value is None:
        return None
    unit = attributes.get("unit")
    return metric.strip()[:MAX_METRIC_CHARS], value, unit.strip() if isinstance(unit, str) else ""


def threshold_of(record: EvidenceRecord) -> float | None:
    """The threshold a measurement carries, when it is a finite number."""
    return _number((record.attributes or {}).get("threshold"))


def _iso(moment: datetime.datetime) -> str:
    return moment.astimezone(datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def _point(record: EvidenceRecord, value: float) -> dict:
    return {"at": _iso(record.timestamp), "value": round(value, 3)}


def _trend(values: list[float]) -> list[float]:
    """At most TREND_POINTS values, evenly spread, always with the first and the last."""
    if len(values) <= TREND_POINTS:
        return [round(v, 3) for v in values]
    step = (len(values) - 1) / (TREND_POINTS - 1)
    return [round(values[round(i * step)], 3) for i in range(TREND_POINTS)]


# the parts of a record's reference that say which query found it (a series' PromQL, a Dynatrace selector, ...)
QUERY_REFERENCE = ("expr", "datasource", "metricSelector", "entityId", "eventId", "index", "sourcetype", "view",
                   "query_id")
MAX_REFERENCE_CHARS = 2000  # a longer part is left out, not cut: a cut expression would be offered as the query


def origin(records: list[EvidenceRecord]) -> dict:
    """Where a series or pattern came from: the providers that sent its records, and the query part of the
    first one's reference (``grc.modules.helpdesk_native.rca.rca.evidence_links`` builds links from them)."""
    reference = records[0].reference if records else {}
    return {"provider_ids": sorted({r.provider_id for r in records if r.provider_id}),
            "reference": {key: str(reference[key]) for key in QUERY_REFERENCE
                          if reference.get(key) and len(str(reference[key])) <= MAX_REFERENCE_CHARS}}


def _summary(points: list[tuple[EvidenceRecord, float]]) -> dict:
    points = sorted(points, key=lambda point: point[0].timestamp)
    records = [record for record, _ in points]
    values = [value for _, value in points]
    low = min(points, key=lambda point: point[1])
    high = max(points, key=lambda point: point[1])
    thresholds = [t for t in map(threshold_of, records) if t is not None]
    threshold = thresholds[-1] if thresholds else None
    crossed = next((record for record, value in points if threshold is not None and value >= threshold), None)
    worst = max(records, key=lambda r: SEVERITY_RANK.get((r.severity or "").lower(), -1)).severity
    return {
        "count": len(points), "first": _point(*points[0]), "last": _point(*points[-1]),
        "min": _point(*low), "max": _point(*high), "threshold": threshold,
        "crossed_at": _iso(crossed.timestamp) if crossed else None, "trend": _trend(values), "severity": worst,
        "verified": {"yes": sum(r.verified is True for r in records), "no": sum(r.verified is False for r in records),
                     "unknown": sum(r.verified is None for r in records)},
        **origin(records),
    }


def movement(summary: dict) -> float:
    """How much a series moved, relative to its size: the telling ones first."""
    span = summary["max"]["value"] - summary["min"]["value"]
    scale = max(abs(summary["max"]["value"]), abs(summary["min"]["value"]), 1e-9)
    return span / scale + (1.0 if summary["crossed_at"] else 0.0)


def series_key(record: EvidenceRecord, metric: str, unit: str) -> tuple[str, str, str, str, str, str]:
    """Which series a measurement belongs to."""
    return record.source, record.module, record.host or "", record.service or "", metric, unit


def key_of(series: dict) -> tuple[str, str, str, str, str, str]:
    """The ``series_key`` of a series as ``metric_series`` describes it."""
    return (series["source"], series.get("module") or series["source"], series.get("host") or "",
            series.get("service") or "", series["metric"], series.get("unit") or "")


def metric_series(records: list[EvidenceRecord], first: int = 1,
                  limit: int | None = None) -> tuple[list[dict], int]:
    """The series (ids M<first>... in order of their first point; at most ``limit``, MAX_SERIES by default),
    and how many were left out."""
    limit = MAX_SERIES if limit is None else limit
    groups: dict[tuple, list[tuple[EvidenceRecord, float]]] = {}
    for record in records:
        found = measurement(record)
        if found:
            metric, value, unit = found
            groups.setdefault(series_key(record, metric, unit), []).append((record, value))
    summaries = [({"source": source, "module": module, "host": host or None, "service": service or None,
                   "metric": metric, "unit": unit or None}, _summary(points))
                 for (source, module, host, service, metric, unit), points in groups.items()]
    kept = sorted(summaries, key=lambda item: -movement(item[1]))[:limit]
    kept.sort(key=lambda item: item[1]["first"]["at"])
    return [{"id": f"M{number}", **names, **summary} for number, (names, summary) in enumerate(kept, first)], \
        len(summaries) - len(kept)
