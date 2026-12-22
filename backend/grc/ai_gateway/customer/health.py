"""Health of each route, connection and model from real gateway traffic (plan §8.24); no background pings.

Over the last 15 minutes: success and error rate (errors by class), p50/p95/p99 latency, TTFT, tokens/s, plus the
last success and last error. Only successes and provider faults count toward the error rate: a refused key, a
budget or rate-limit refusal, a guardrail block, or a request the provider rejected as malformed or unsupported
(upstream_bad_request, upstream_unsupported) or that the egress check refused (upstream_refused) says nothing about
the route's provider.
- down:        none of the last 10 calls succeeded (10 calls needed, over the last 7 days), or, once at least 20
               calls counted in the window, error rate >= 25 %;
- degraded:    20+ calls counted and error rate >= 5 % or p95 latency > 2x the 7-day median latency;
- low_traffic: fewer than 20 counted calls in the window and not down (too few calls to judge the rates);
- idle:        no calls in the window; otherwise healthy.
Failover ("If it fails, try"): "failovers" on a route is how many of its calls a backup answered or tried; on an
account or a model it is how many times it failed and a backup was tried, and those failed tries count as its
errors (the call's log row is under the backup that answered, so they would not show otherwise).
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session

from .models import AiGatewayRequest, AiGatewayRoute
from .stats import _pct, _pg, iso

R = AiGatewayRequest
WINDOW_MIN, DEGRADED_ERROR_RATE, DOWN_ERROR_RATE, P95_FACTOR, LAST_N, BASELINE_DAYS = 15, 0.05, 0.25, 2.0, 10, 7
MIN_SAMPLE = 20                 # counted calls in the window before the error-rate and latency rules apply
THRESHOLDS = {"window_minutes": WINDOW_MIN, "degraded_error_rate": DEGRADED_ERROR_RATE,
              "down_error_rate": DOWN_ERROR_RATE, "p95_vs_7d_median": P95_FACTOR, "last_calls": LAST_N,
              "baseline_days": BASELINE_DAYS, "min_calls": MIN_SAMPLE}
DIMS = {"route": (R.route_name,), "connection": (R.connection_id,), "model": (R.model, R.provider)}


NOT_PROVIDER = ("upstream_bad_request", "upstream_unsupported", "upstream_refused")


def is_provider_error(error_class: Optional[str]) -> bool:
    return (error_class or "").startswith("upstream_") and error_class not in NOT_PROVIDER


def _provider_error():
    """Errors that are the provider's fault, not the caller's (see the module doc)."""
    return and_(R.error_class.like("upstream\\_%", escape="\\"), R.error_class.notin_(NOT_PROVIDER))


def _counted():
    return or_(R.outcome == "ok", _provider_error())


def tokens_per_s(r: Any) -> Optional[float]:
    """Output tokens per second of generation: first to last token for a stream, else the upstream call."""
    t = r.timings or {}
    start = t.get("first_token") if r.stream and t.get("first_token") is not None and t.get("last_token") != t.get(
        "first_token") else t.get("upstream_sent")
    end = t.get("last_token")
    if not r.tokens_out or start is None or end is None or end <= start:
        return None
    return round(r.tokens_out / ((end - start) / 1000), 1)


def status(n: int, error_rate: float, p95: Optional[int], baseline: Optional[int], last: List[bool],
           degraded: float = DEGRADED_ERROR_RATE, down: float = DOWN_ERROR_RATE) -> str:
    if n == 0:
        return "idle"
    if len(last) >= LAST_N and not any(last):      # an unreachable provider shows down even on little traffic
        return "down"
    if n < MIN_SAMPLE:
        return "low_traffic"
    if error_rate >= down:
        return "down"
    if error_rate >= degraded or (p95 is not None and baseline and p95 > P95_FACTOR * baseline):
        return "degraded"
    return "healthy"


def _baseline(db: Session, f: list, cols: tuple) -> Dict[tuple, Optional[int]]:
    ok = [*f, R.outcome == "ok", R.latency_ms.isnot(None)]
    if _pg(db):
        return {tuple(r[:-1]): (round(r[-1]) if r[-1] is not None else None) for r in
                db.query(*cols, func.percentile_cont(0.5).within_group(R.latency_ms)).filter(*ok).group_by(*cols)}
    vals: Dict[tuple, List[int]] = {}
    for r in db.query(*cols, R.latency_ms).filter(*ok):
        vals.setdefault(tuple(r[:-1]), []).append(r[-1])
    return {g: _pct(v, 0.5) for g, v in vals.items()}


def _last_calls(db: Session, week: list, cols: tuple) -> Dict[tuple, List[bool]]:
    """{group: [succeeded?] of its last LAST_N counted calls, newest first}, in one query (not one per group)."""
    rn = func.row_number().over(partition_by=list(cols), order_by=(R.created_at.desc(), R.id.desc())).label("rn")
    sub = db.query(*[c.label(f"g{i}") for i, c in enumerate(cols)], R.outcome.label("o"), rn).filter(
        *week, _counted()).subquery()
    out: Dict[tuple, List[bool]] = {}
    for r in db.query(sub).filter(sub.c.rn <= LAST_N).order_by(sub.c.rn):
        out.setdefault(tuple(r[:len(cols)]), []).append(r.o == "ok")
    return out


def _dimension(db: Session, tid: int, name: str, now: datetime, labels: Dict[Any, str],
               always: bool = False, rates: tuple = (DEGRADED_ERROR_RATE, DOWN_ERROR_RATE)) -> List[Dict[str, Any]]:
    """One health row per group with traffic in the last 7 days (and, with always, per labelled group)."""
    cols = DIMS[name]
    week = [R.tenant_id == tid, R.created_at >= now - timedelta(days=BASELINE_DAYS), R.provider.isnot(None)]
    since = now - timedelta(minutes=WINDOW_MIN)
    window: Dict[tuple, list] = {}
    for r in db.query(R).filter(*week, R.created_at >= since):
        window.setdefault(tuple(getattr(r, c.key) for c in cols), []).append(r)
    base = _baseline(db, week, cols)
    last_ok = {tuple(r[:-1]): r[-1] for r in db.query(*cols, func.max(R.created_at)).filter(
        *week, R.outcome == "ok").group_by(*cols)}
    last_err = {tuple(r[:-1]): r[-1] for r in db.query(*cols, func.max(R.created_at)).filter(
        *week, _provider_error()).group_by(*cols)}
    fo, fo_classes = _failovers(name, [r for rs in window.values() for r in rs])
    groups = set(window) | set(last_ok) | set(last_err) | set(fo) | (set(labels) if always else set())
    recent = _last_calls(db, week, cols)
    out = []
    for g in groups:
        rows = window.get(g, [])
        failed_tries = fo.get(g, 0) if name != "route" else 0    # an account's or model's tries a backup took over
        counted = [r for r in rows if r.outcome == "ok" or is_provider_error(r.error_class)]
        ok = [r for r in counted if r.outcome == "ok"]
        n = len(counted) + failed_tries
        errors = n - len(ok)
        rate = round(errors / n, 4) if n else 0.0
        lat = [r.latency_ms for r in ok if r.latency_ms is not None]
        p95 = _pct(lat, 0.95)
        last = recent.get(g, []) if counted else []
        tps = [v for v in (tokens_per_s(r) for r in ok) if v is not None]
        out.append({
            "id": g[0], "label": labels.get(g, str(g[0]) if g[0] is not None else "(none)"),
            **({"provider": g[1]} if name == "model" else {}),
            "status": status(n, rate, p95, base.get(g), last, *rates),
            "requests": len(rows) + failed_tries, "counted": n, "successes": len(ok), "errors": errors,
            "error_rate": rate, "failovers": fo.get(g, 0),
            "errors_by_class": dict(Counter(r.error_class or "unknown" for r in rows if r.outcome == "error")
                                    + fo_classes.get(g, Counter())),
            "p50_ms": _pct(lat, 0.5), "p95_ms": p95, "p99_ms": _pct(lat, 0.99),
            "ttft_p50_ms": _pct([r.ttft_ms for r in ok if r.stream and r.ttft_ms is not None], 0.5),
            "tokens_per_s": _pct(tps, 0.5) if tps else None, "baseline_p50_ms": base.get(g),
            "last_success": iso(last_ok.get(g)), "last_error": iso(last_err.get(g))})
    rank = {"down": 0, "degraded": 1, "low_traffic": 2, "healthy": 3, "idle": 4}
    return sorted(out, key=lambda x: (rank[x["status"]], -x["requests"], str(x["label"]).lower()))


def _failovers(name: str, rows: list) -> tuple:
    """({group: failovers}, {group: Counter of failed tries' error classes}) for one dimension (see the module doc)."""
    fo: Counter = Counter()
    classes: Dict[tuple, Counter] = {}
    for r in rows:
        if name == "route":
            if r.failovers:
                fo[(r.route_name,)] += 1
            continue
        for a in r.attempts or []:
            g = (a.get("connection_id"),) if name == "connection" else (a.get("model"), a.get("provider"))
            fo[g] += 1
            classes.setdefault(g, Counter())[a.get("error_class") or "unknown"] += 1
    return fo, classes


def health(db: Session, tid: int, now: Optional[datetime] = None) -> Dict[str, Any]:
    from grc.modules.ai_models.models import AiModelConnection
    now = now or datetime.utcnow()
    routes = {(r.name,): r.name for r in db.query(AiGatewayRoute).filter(AiGatewayRoute.tenant_id == tid,
                                                                         AiGatewayRoute.enabled.is_(True))}
    conns = {(c.id,): c.name for c in db.query(AiModelConnection).filter(AiModelConnection.tenant_id == tid)}
    from .keys import alerts_of, tenant_row
    a = alerts_of(tenant_row(db))                   # the organization's own health rules (Settings)
    rates = (a["health_degraded_pct"] / 100, a["health_down_pct"] / 100)
    return {"as_of": iso(now), "thresholds": {**THRESHOLDS, "degraded_error_rate": rates[0], "down_error_rate": rates[1]},
            "routes": _dimension(db, tid, "route", now, routes, always=True, rates=rates),
            "connections": _dimension(db, tid, "connection", now, conns, rates=rates),
            "models": _dimension(db, tid, "model", now, {}, rates=rates)}
