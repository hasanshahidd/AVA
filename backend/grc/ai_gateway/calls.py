"""Read side of CAIVA's own AI call log (plan §8.25, /admin/ai-usage): the request log, its facets, the overview
trends, and health per feature and per model. One row = one grc_ai_guardrail_events row of stage "call" that is
not a customer-gateway call (those have their own page, /ai/gateway). Pentest calls never reach the gateway.

Same rules and math as the customer gateway (customer/stats.py, customer/health.py, reused, not copied): counts
and sums are SQL aggregates; latency percentiles use percentile_cont on PostgreSQL and Python elsewhere.
Health: only calls that reached the model count toward the error rate (a guardrail block is not the model's
fault); status thresholds are customer/health.THRESHOLDS.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import case, func, or_
from sqlalchemy.orm import Session

from .catalog import FEATURE_LABELS
from .customer.health import BASELINE_DAYS, LAST_N, THRESHOLDS, WINDOW_MIN, status as health_status
from .customer.stats import (BREAKDOWN_ROWS, LIST_ROWS, RANGES, _FMT, _RANK, _as_dt, _empty, _floor, _pct, _pg, _row,
                             iso)
from .models import AIGuardrailEvent

E = AIGuardrailEvent
OUTCOME = {"success": "ok", "failed": "error", "blocked": "blocked"}
STATUS_OF = {v: k for k, v in OUTCOME.items()}
NO_USER = "(system)"


def scope() -> list:
    """The call log's rows: real calls (not guardrail tests or policy checks), not the customer gateway's."""
    return [E.stage == "call", E.feature_key != "customer_gateway"]


# ─── request log ─────────────────────────────────────────────────────────────

SORTS = {"occurred_at": E.occurred_at, "latency_ms": E.latency_ms, "tokens": E.total_tokens,
         "cost_usd": E.estimated_cost}


def filters(*, since: Optional[datetime] = None, until: Optional[datetime] = None, feature: Optional[str] = None,
            module: Optional[str] = None, model: Optional[str] = None, user: Optional[str] = None,
            outcome: Optional[str] = None, decision: Optional[str] = None, q: Optional[str] = None) -> list:
    f = scope()
    if since:
        f.append(E.occurred_at >= since)
    if until:
        f.append(E.occurred_at < until)
    for col, v in ((E.feature_key, feature), (E.module_key, module), (E.model, model), (E.decision, decision),
                   (E.status, STATUS_OF.get(outcome or ""))):
        if v:
            f.append(col == v)
    if user:
        f.append(E.actor_username.is_(None) if user == NO_USER else E.actor_username == user)
    if q and q.strip():
        from .capture import like_pattern
        like = like_pattern(q, 100)       # % and _ are literal: "100%" or "ai_usage" match as typed
        f.append(or_(*[func.lower(c).like(like, escape="\\") for c in (E.request_id, E.callsite, E.actor_username,
                                                                       E.endpoint)]))
    return f


def _tps(e: AIGuardrailEvent) -> Optional[float]:
    """Reply tokens per second of the model call (sent to the provider -> reply received)."""
    t = ((e.trace or {}).get("timings") or {})
    start, end = t.get("upstream_sent"), t.get("last_token")
    if not e.completion_tokens or start is None or end is None or end <= start:
        return None
    return round(e.completion_tokens / ((end - start) / 1000), 1)


def call_view(e: AIGuardrailEvent, full: bool = False) -> Dict[str, Any]:
    out = {"id": e.id, "request_id": e.request_id, "created_at": iso(e.occurred_at), "feature": e.feature_key,
           "feature_label": FEATURE_LABELS.get(e.feature_key, e.feature_key), "module": e.module_key,
           "user": e.actor_username, "model": e.model, "outcome": OUTCOME.get(e.status, "error"),
           "error_class": e.error_type, "tokens_in": e.prompt_tokens, "tokens_out": e.completion_tokens,
           "cost_usd": float(e.estimated_cost) if e.estimated_cost is not None else None, "latency_ms": e.latency_ms,
           "guardrail_decision": e.decision, "guardrail_count": len(e.hits or [])}
    if full:
        trace = e.trace or {}
        out.update(callsite=e.callsite, endpoint=e.endpoint, user_id=e.actor_user_id, confidence=e.confidence,
                   redactions=e.redactions, guardrails=e.guardrails or [], guardrail_hits=e.hits or [],
                   tokens_total=e.total_tokens, tokens_per_s=_tps(e), timings=trace.get("timings") or {},
                   finish_reason=trace.get("finish_reason"), requested_model=trace.get("requested_model"),
                   stream=bool(trace.get("stream")), content_deleted_by=e.content_deleted_by,
                   content_deleted_at=iso(e.content_deleted_at))
    return out


def list_calls(db: Session, f: list, page: int, page_size: int, sort: str) -> Dict[str, Any]:
    col = SORTS.get(sort.lstrip("-"), E.occurred_at)
    q = db.query(E).filter(*f)
    total = q.count()
    rows = q.order_by(col.desc() if sort.startswith("-") else col.asc(), E.id.desc()).offset(
        (page - 1) * page_size).limit(page_size).all()
    return {"items": [call_view(r) for r in rows], "total": total, "page": page, "page_size": page_size}


def facets(db: Session, since: Optional[datetime]) -> Dict[str, Any]:
    f = scope() + ([E.occurred_at >= since] if since else [])

    def distinct(col):
        return sorted({v for (v,) in db.query(col).filter(*f).distinct().all() if v})
    users = distinct(E.actor_username) + ([NO_USER] if db.query(E.id).filter(*f, E.actor_username.is_(None)).first() else [])
    return {"features": [{"key": k, "label": FEATURE_LABELS.get(k, k)} for k in distinct(E.feature_key)],
            "modules": distinct(E.module_key), "models": distinct(E.model), "users": users}


# ─── overview trends ─────────────────────────────────────────────────────────

def _metrics():
    return [func.count(E.id), func.coalesce(func.sum(case((E.status == "failed", 1), else_=0)), 0),
            func.coalesce(func.sum(case((E.status == "blocked", 1), else_=0)), 0),
            func.coalesce(func.sum(E.prompt_tokens), 0), func.coalesce(func.sum(E.completion_tokens), 0),
            func.coalesce(func.sum(E.estimated_cost), 0.0),
            func.coalesce(func.sum(case(((E.estimated_cost.is_(None)) & (E.total_tokens > 0), 1), else_=0)), 0)]


def _bucket(db: Session, unit: str):
    return func.date_trunc(unit, E.occurred_at) if _pg(db) else func.strftime(_FMT[unit], E.occurred_at)


def _grouped(db: Session, f: list, groups: list) -> Dict[tuple, Dict[str, Any]]:
    """{group values: metrics + p50_ms + p95_ms} (the customer gateway's shape)."""
    lat = [func.percentile_cont(0.5).within_group(E.latency_ms),
           func.percentile_cont(0.95).within_group(E.latency_ms)] if _pg(db) else []
    q = db.query(*groups, *_metrics(), *lat).filter(*f)
    if groups:
        q = q.group_by(*groups)
    out = {}
    for r in q.all():
        g, rest = tuple(r[:len(groups)]), r[len(groups):]
        row = _row(rest[:7])
        if lat:
            row["p50_ms"] = round(rest[7]) if rest[7] is not None else None
            row["p95_ms"] = round(rest[8]) if rest[8] is not None else None
        out[g] = row
    if not lat:
        values: Dict[tuple, List[int]] = {}
        for r in db.query(*groups, E.latency_ms).filter(*f).all():
            values.setdefault(tuple(r[:len(groups)]), []).append(r[-1])
        for g, row in out.items():
            row["p50_ms"], row["p95_ms"] = _pct(values.get(g, []), 0.5), _pct(values.get(g, []), 0.95)
    return out


def _window(since: datetime, until: datetime) -> list:
    return scope() + [E.occurred_at >= since, E.occurred_at < until]


DIMS = {"feature": E.feature_key, "module": E.module_key, "user": E.actor_username, "model": E.model}


def _label(dim: str, v: Any) -> str:
    if dim == "feature":
        return FEATURE_LABELS.get(v, v or "(none)")
    if dim == "user":
        return v or NO_USER
    return v or "(none)"


def overview(db: Session, rng: str, metric: str = "requests", now: Optional[datetime] = None) -> Dict[str, Any]:
    span, unit = RANGES[rng]
    now = now or datetime.utcnow()
    since = now - span
    f = _window(since, now)
    totals = _grouped(db, f, []).get((), _empty())
    previous = _grouped(db, _window(since - span, since), []).get((), _empty())
    b = _bucket(db, unit).label("b")
    per = {_as_dt(g[0]): row for g, row in _grouped(db, f, [b]).items()}
    step = timedelta(hours=1) if unit == "hour" else timedelta(days=1)
    t, timeline = _floor(since, unit), []
    while t <= now:
        timeline.append({"t": iso(t), **per.get(t, _empty())})
        t += step
    rank = _RANK.get(metric, _RANK["requests"])
    breakdown = {dim: sorted(({"id": g[0], "label": _label(dim, g[0]), **row} for g, row in _grouped(db, f, [col]).items()),
                             key=lambda r: (-rank(r), -r["requests"]))[:BREAKDOWN_ROWS] for dim, col in DIMS.items()}
    m = _bucket(db, "minute").label("m")
    peak = db.query(func.count(E.id)).filter(*f).group_by(m).order_by(func.count(E.id).desc()).limit(1).scalar()
    totals["rpm_avg"] = round(totals["requests"] / (span.total_seconds() / 60), 3)
    totals["rpm_peak"] = int(peak or 0)

    def rows(*w, order):
        return [call_view(r) for r in db.query(E).filter(*f, *w).order_by(order, E.id.desc()).limit(LIST_ROWS)]
    return {"range": rng, "bucket": unit, "from": iso(since), "to": iso(now), "totals": totals, "previous": previous,
            "timeline": timeline, "breakdown": breakdown,
            "slowest": rows(E.status == "success", order=E.latency_ms.desc()),
            "recent_errors": rows(E.status == "failed", order=E.occurred_at.desc())}


# ─── health per feature and per model ────────────────────────────────────────

def _counted():
    return E.status.in_(("success", "failed"))


def _baseline(db: Session, f: list, col) -> Dict[Any, Optional[int]]:
    ok = [*f, E.status == "success"]
    if _pg(db):
        return {g: (round(v) if v is not None else None) for g, v in
                db.query(col, func.percentile_cont(0.5).within_group(E.latency_ms)).filter(*ok).group_by(col)}
    vals: Dict[Any, List[int]] = {}
    for g, v in db.query(col, E.latency_ms).filter(*ok):
        vals.setdefault(g, []).append(v)
    return {g: _pct(v, 0.5) for g, v in vals.items()}


def _dimension(db: Session, dim: str, now: datetime) -> List[Dict[str, Any]]:
    """One row per feature (or model) with calls in the last 7 days, judged on the last 15 minutes."""
    col = DIMS[dim]
    week = scope() + [E.occurred_at >= now - timedelta(days=BASELINE_DAYS)]
    window: Dict[Any, list] = {}
    for r in db.query(E).filter(*week, E.occurred_at >= now - timedelta(minutes=WINDOW_MIN)):
        window.setdefault(getattr(r, col.key), []).append(r)
    base = _baseline(db, week, col)
    last_ok = dict(db.query(col, func.max(E.occurred_at)).filter(*week, E.status == "success").group_by(col))
    last_err = dict(db.query(col, func.max(E.occurred_at)).filter(*week, E.status == "failed").group_by(col))
    out = []
    for g in set(window) | set(last_ok) | set(last_err):
        rows = window.get(g, [])
        counted = [r for r in rows if r.status in ("success", "failed")]
        ok = [r for r in counted if r.status == "success"]
        errors = len(counted) - len(ok)
        rate = round(errors / len(counted), 4) if counted else 0.0
        lat = [r.latency_ms for r in ok if r.latency_ms is not None]
        p95 = _pct(lat, 0.95)
        last = [s == "success" for (s,) in db.query(E.status).filter(
            *week, _counted(), col == g if g is not None else col.is_(None))
            .order_by(E.occurred_at.desc(), E.id.desc()).limit(LAST_N)] if counted else []
        tps = [v for v in (_tps(r) for r in ok) if v is not None]
        out.append({
            "id": g, "label": _label(dim, g), "status": health_status(len(counted), rate, p95, base.get(g), last),
            "requests": len(rows), "counted": len(counted), "successes": len(ok), "errors": errors, "error_rate": rate,
            "blocked": sum(r.status == "blocked" for r in rows),
            "errors_by_class": dict(Counter(r.error_type or "unknown" for r in counted if r.status == "failed")),
            "p50_ms": _pct(lat, 0.5), "p95_ms": p95, "p99_ms": _pct(lat, 0.99), "ttft_p50_ms": None,
            "tokens_per_s": _pct(tps, 0.5) if tps else None, "baseline_p50_ms": base.get(g),
            "last_success": iso(last_ok.get(g)), "last_error": iso(last_err.get(g))})
    order = {"down": 0, "degraded": 1, "low_traffic": 2, "healthy": 3, "idle": 4}
    return sorted(out, key=lambda x: (order[x["status"]], -x["requests"], str(x["label"]).lower()))


def health(db: Session, now: Optional[datetime] = None) -> Dict[str, Any]:
    now = now or datetime.utcnow()
    return {"as_of": iso(now), "thresholds": THRESHOLDS, "features": _dimension(db, "feature", now),
            "models": _dimension(db, "model", now)}
