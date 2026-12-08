"""Read side of AI Observability: Insights, Sessions, session detail, agent graph, agent behaviour, discovery.

Customer AI gateway requests (grc_ai_gateway_requests) are read too, as source "AI gateway": each request is one
turn with one chat step, and a key's requests by one user on one day are one session (id "gw:<key>:<day>:<user
hash>"). Tokens and cost of a telemetry source come from its spans; a source whose spans carry none (Claude Code
exports them as metrics) is counted from its token / cost metrics, so the cards are never 0 when the data exists.

Rows are bucketed and percentiles computed in Python over bounded row sets (works on PostgreSQL and sqlite).
"""
from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from .models import AiObsMetricPoint, AiObsPayload, AiObsRuleHit, AiObsSession, AiObsSource, AiObsSpan, AiObsTurn

RANGES = {"1h": (timedelta(hours=1), "minute"), "24h": (timedelta(hours=24), "hour"),
          "7d": (timedelta(days=7), "hour"), "30d": (timedelta(days=30), "day")}
ROW_CAP = 100_000                 # turns / spans read for one chart (shortcut: Python bucketing; SQL rollups past this)
GATEWAY = "AI gateway"
_COST = ("cost.usage", "cost_usage")
_TOKENS = ("token.usage", "token_usage")
LOOP_RUN = 3                      # the same tool this many times in a row within a turn = a loop


def iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() + "Z" if dt else None


def window(rng: str, now: Optional[datetime] = None) -> Tuple[datetime, datetime, str]:
    span, unit = RANGES[rng]
    now = now or datetime.utcnow()
    return now - span, now, unit


def _floor(dt: datetime, unit: str) -> datetime:
    if unit == "minute":
        return dt.replace(second=0, microsecond=0)
    dt = dt.replace(minute=0, second=0, microsecond=0)
    return dt.replace(hour=0) if unit == "day" else dt


def _steps(since: datetime, until: datetime, unit: str) -> List[datetime]:
    step = {"minute": timedelta(minutes=1), "hour": timedelta(hours=1), "day": timedelta(days=1)}[unit]
    out, t = [], _floor(since, unit)
    while t <= until:
        out.append(t)
        t += step
    return out


def pct(values: List[float], q: float) -> Optional[int]:
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    pos = (len(vals) - 1) * q
    lo, hi = int(pos), min(int(pos) + 1, len(vals) - 1)
    return round(vals[lo] + (vals[hi] - vals[lo]) * (pos - lo))


def source_label(s: AiObsSource) -> str:
    return s.agent_name or s.service_name


def source_view(s: AiObsSource, host=None) -> Dict[str, Any]:
    return {"id": s.id, "label": source_label(s), "service_name": s.service_name, "service_version": s.service_version,
            "agent_name": s.agent_name, "host_name": s.host_name, "host_ip": s.host_ip, "stream": s.stream,
            "catalogue_key": s.catalogue_key, "host_asset_id": s.host_asset_id,
            "host_asset_name": (host.host_name or host.name) if host is not None else None,
            "ai_item_ref": s.ai_item_ref, "registered": bool(s.ai_item_ref and not s.ai_item_ref.startswith("otel:")),
            "approval": s.approval, "approval_by": s.approval_by, "approval_at": iso(s.approval_at),
            "budget_usd": s.budget_usd, "models": list(s.models_seen or []), "has_traces": bool(s.has_traces),
            "first_seen": iso(s.first_seen), "last_seen": iso(s.last_seen)}


def sources(db: Session, tid: int) -> List[AiObsSource]:
    return db.query(AiObsSource).filter(AiObsSource.tenant_id == tid).order_by(AiObsSource.last_seen.desc()).all()


def sources_listed(db: Session, tid: int) -> List[Dict[str, Any]]:
    from grc.models import ITAsset
    rows = sources(db, tid)
    hosts = {h.id: h for h in db.query(ITAsset).filter(ITAsset.tenant_id == tid,
                                                        ITAsset.id.in_([s.host_asset_id for s in rows if s.host_asset_id] or [-1]))}
    month = datetime.utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    spent = effective(db, tid, month, None)
    out = []
    for s in rows:
        v = source_view(s, hosts.get(s.host_asset_id))
        v["month_cost_usd"], v["month_tokens"] = spent.get(s.id, (0.0, 0))
        out.append(v)
    return out


# ─── tokens and cost: spans, else metrics ────────────────────────────────────

def _metric_sums(db: Session, tid: int, since: datetime, until: Optional[datetime], source_ids=None,
                 by_session: bool = False) -> Dict[Any, Dict[str, float]]:
    M = AiObsMetricPoint
    group = [M.source_id, M.session_key] if by_session else [M.source_id]
    q = db.query(*group, M.name, M.kind, func.sum(M.value)).filter(M.tenant_id == tid, M.ts >= since)
    if until is not None:
        q = q.filter(M.ts < until)
    if source_ids is not None:
        q = q.filter(M.source_id.in_(list(source_ids) or [-1]))
    out: Dict[Any, Dict[str, float]] = defaultdict(lambda: {"cost": 0.0, "in": 0, "out": 0, "cache_read": 0, "cache_write": 0})
    for row in q.group_by(*group, M.name, M.kind).all():
        key = (row[0], row[1]) if by_session else row[0]
        name, kind, v = row[-3], (row[-2] or "").lower(), float(row[-1] or 0)
        d = out[key]
        if any(name.endswith(x) for x in _COST):
            d["cost"] += v
        elif any(name.endswith(x) for x in _TOKENS):
            k = {"input": "in", "output": "out", "cacheread": "cache_read", "cache_read": "cache_read",
                 "cachecreation": "cache_write", "cache_creation": "cache_write"}.get(kind.replace("-", ""))
            if k:
                d[k] += int(v)
    return out


def effective(db: Session, tid: int, since: datetime, until: Optional[datetime],
              source_id: Optional[int] = None) -> Dict[int, Tuple[float, int]]:
    """{source id: (USD, tokens)} in the window: span sums, else metric sums."""
    S, T = AiObsSpan, AiObsTurn
    q = (db.query(T.source_id, func.sum(S.cost_usd), func.coalesce(func.sum(S.tokens_in), 0) + func.coalesce(func.sum(S.tokens_out), 0))
         .join(T, T.id == S.turn_id).filter(T.tenant_id == tid, S.started_at >= since))
    if until is not None:
        q = q.filter(S.started_at < until)
    if source_id:
        q = q.filter(T.source_id == source_id)
    spans = {sid: (float(c or 0), int(t or 0)) for sid, c, t in q.group_by(T.source_id).all()}
    metrics = _metric_sums(db, tid, since, until, [source_id] if source_id else None)
    out = {}
    for sid in set(spans) | set(metrics):
        c, t = spans.get(sid, (0.0, 0))
        m = metrics.get(sid)
        if m:
            c = c or m["cost"]
            t = t or (m["in"] + m["out"])
        out[sid] = (round(c, 6), t)
    return out


# ─── gateway as a source ─────────────────────────────────────────────────────

def _gw_rows(db: Session, tid: int, since: datetime, until: datetime, limit: int = ROW_CAP):
    try:
        from grc.ai_gateway.customer.models import AiGatewayRequest as R
    except Exception:  # noqa: BLE001
        return []
    try:
        with db.begin_nested():
            return (db.query(R.id, R.created_at, R.key_id, R.key_name, R.app_tag, R.user_ref, R.model, R.upstream_model,
                             R.provider, R.outcome, R.status_code, R.error_class, R.tokens_in, R.tokens_out, R.cost_usd,
                             R.latency_ms, R.route_name)
                    .filter(R.tenant_id == tid, R.created_at >= since, R.created_at < until, R.endpoint == "chat")
                    .order_by(R.created_at.desc()).limit(limit).all())
    except Exception:  # noqa: BLE001 - no gateway table here: the gateway simply has no traffic to show
        return []


def _uhash(v: Optional[str]) -> str:
    return hashlib.sha256((v or "").encode()).hexdigest()[:10]


def gw_session_id(r) -> str:
    return f"gw:{r.key_id or 0}:{r.created_at:%Y-%m-%d}:{_uhash(r.user_ref)}"


# ─── Insights ────────────────────────────────────────────────────────────────

def _turn_rows(db: Session, tid: int, since: datetime, until: datetime, source_id: Optional[int]):
    T = AiObsTurn
    q = db.query(T.id, T.source_id, T.started_at, T.duration_ms, T.tokens_in, T.tokens_out, T.cost_usd, T.status,
                 T.model, T.session_id).filter(T.tenant_id == tid, T.started_at >= since, T.started_at < until)
    if source_id:
        q = q.filter(T.source_id == source_id)
    return q.order_by(T.started_at.desc()).limit(ROW_CAP).all()


def _span_rows(db: Session, tid: int, since: datetime, until: datetime, source_id: Optional[int]):
    S, T = AiObsSpan, AiObsTurn
    q = (db.query(S.kind, S.model, S.duration_ms, S.tokens_in, S.tokens_out, S.cost_usd, S.status, S.agent_name,
                  S.started_at, S.tool_name, T.source_id)
         .join(T, T.id == S.turn_id).filter(T.tenant_id == tid, S.started_at >= since, S.started_at < until))
    if source_id:
        q = q.filter(T.source_id == source_id)
    return q.limit(ROW_CAP).all()


def _totals(turns, gw, eff: Dict[int, Tuple[float, int]], tin_out: Tuple[int, int]) -> Dict[str, Any]:
    n = len(turns) + len(gw)
    errs = sum(1 for t in turns if t.status == "error") + sum(1 for r in gw if r.outcome != "ok")
    lat = [t.duration_ms for t in turns] + [r.latency_ms for r in gw if r.latency_ms is not None]
    cost = sum(c for c, _ in eff.values()) + sum(r.cost_usd or 0 for r in gw)
    toks = sum(t for _, t in eff.values()) + sum((r.tokens_in or 0) + (r.tokens_out or 0) for r in gw)
    return {"traces": n, "errors": errs, "error_rate": round(errs / n, 4) if n else 0.0, "p50_ms": pct(lat, 0.5),
            "p95_ms": pct(lat, 0.95), "cost_usd": round(cost, 6), "tokens": toks, "tokens_in": tin_out[0],
            "tokens_out": tin_out[1]}


def _metric_only(eff_sources: Iterable[int], turns) -> set:
    span_tokens = defaultdict(int)
    for t in turns:
        span_tokens[t.source_id] += (t.tokens_in or 0) + (t.tokens_out or 0) + (1 if t.cost_usd else 0)
    return {s for s in eff_sources if not span_tokens.get(s)}


def insights(db: Session, tid: int, rng: str, source_id: Optional[int] = None, include_gateway: bool = True,
             now: Optional[datetime] = None) -> Dict[str, Any]:
    since, until, unit = window(rng, now)
    prev_since = since - (until - since)
    gw_on = include_gateway and not source_id
    turns = _turn_rows(db, tid, since, until, source_id)
    spans = _span_rows(db, tid, since, until, source_id)
    gw = _gw_rows(db, tid, since, until) if gw_on else []
    eff = effective(db, tid, since, until, source_id)
    mets = _metric_sums(db, tid, since, until, [source_id] if source_id else None)
    metric_only = _metric_only(eff.keys(), turns)
    tin = sum(t.tokens_in or 0 for t in turns) + sum(mets[s]["in"] for s in metric_only if s in mets) + sum(r.tokens_in or 0 for r in gw)
    tout = sum(t.tokens_out or 0 for t in turns) + sum(mets[s]["out"] for s in metric_only if s in mets) + sum(r.tokens_out or 0 for r in gw)
    totals = _totals(turns, gw, eff, (tin, tout))
    totals["cache_read"] = sum(m["cache_read"] for m in mets.values()) if not spans else \
        int(db.query(func.coalesce(func.sum(AiObsSpan.cache_read), 0)).join(AiObsTurn, AiObsTurn.id == AiObsSpan.turn_id)
            .filter(AiObsTurn.tenant_id == tid, AiObsSpan.started_at >= since, AiObsSpan.started_at < until).scalar() or 0)
    totals["sessions"] = len({t.session_id for t in turns}) + len({gw_session_id(r) for r in gw})
    p_turns = _turn_rows(db, tid, prev_since, since, source_id)
    p_gw = _gw_rows(db, tid, prev_since, since) if gw_on else []
    previous = _totals(p_turns, p_gw, effective(db, tid, prev_since, since, source_id), (0, 0))
    srcs = {s.id: s for s in sources(db, tid)}
    return {"range": rng, "bucket": unit, "from": iso(since), "to": iso(until), "totals": totals, "previous": previous,
            "timeline": _timeline(db, tid, since, until, unit, turns, spans, gw, metric_only, srcs),
            "latency_by_model": _latency_by_model(spans, gw), "by_model": _by_model(spans, gw, mets, metric_only, db, tid, since, until),
            "by_source": _by_source(turns, gw, eff, srcs), "health": data_health(db, turns, spans, srcs),
            "sources": [source_view(s) for s in srcs.values()], "gateway_included": gw_on}


def _timeline(db, tid, since, until, unit, turns, spans, gw, metric_only, srcs) -> Dict[str, Any]:
    steps = _steps(since, until, unit)
    pts = {t: {"t": iso(t), "traces": 0, "errors": 0, "cost_usd": 0.0, "tokens_in": 0, "tokens_out": 0,
               "invoke_agent": 0, "chat": 0, "execute_tool": 0, "other": 0} for t in steps}
    by_service: Dict[datetime, Counter] = defaultdict(Counter)
    errs_service: Dict[datetime, Counter] = defaultdict(Counter)
    for t in turns:
        b = pts.get(_floor(t.started_at, unit))
        if b is None:
            continue
        b["traces"] += 1
        b["errors"] += t.status == "error"
        b["cost_usd"] += t.cost_usd or 0
        b["tokens_in"] += t.tokens_in or 0
        b["tokens_out"] += t.tokens_out or 0
        name = source_label(srcs[t.source_id]) if t.source_id in srcs else "unknown"
        by_service[_floor(t.started_at, unit)][name] += 1
        if t.status == "error":
            errs_service[_floor(t.started_at, unit)][name] += 1
    for s in spans:
        b = pts.get(_floor(s.started_at, unit))
        if b is not None:
            b[s.kind if s.kind in ("invoke_agent", "chat", "execute_tool") else "other"] += 1
    for r in gw:
        b = pts.get(_floor(r.created_at, unit))
        if b is None:
            continue
        b["traces"] += 1
        b["errors"] += r.outcome != "ok"
        b["cost_usd"] += r.cost_usd or 0
        b["tokens_in"] += r.tokens_in or 0
        b["tokens_out"] += r.tokens_out or 0
        b["chat"] += 1
        by_service[_floor(r.created_at, unit)][GATEWAY] += 1
        if r.outcome != "ok":
            errs_service[_floor(r.created_at, unit)][GATEWAY] += 1
    if metric_only:     # tokens / cost of sources that only export them as metrics
        M = AiObsMetricPoint
        for name, kind, ts, v in (db.query(M.name, M.kind, M.ts, M.value)
                                  .filter(M.tenant_id == tid, M.source_id.in_(list(metric_only)), M.ts >= since, M.ts < until)
                                  .limit(ROW_CAP).all()):
            b = pts.get(_floor(ts, unit))
            if b is None:
                continue
            k = (kind or "").lower()
            if any(name.endswith(x) for x in _COST):
                b["cost_usd"] += v or 0
            elif any(name.endswith(x) for x in _TOKENS) and k in ("input", "output"):
                b["tokens_in" if k == "input" else "tokens_out"] += int(v or 0)
    services = [n for n, _ in sum((c for c in by_service.values()), Counter()).most_common(6)]
    return {"points": [{**p, "cost_usd": round(p["cost_usd"], 6)} for p in pts.values()], "services": services,
            "requests_by_service": [{"t": iso(t), **{n: by_service[t].get(n, 0) for n in services}} for t in steps],
            "errors_by_service": [{"t": iso(t), **{n: errs_service[t].get(n, 0) for n in services}} for t in steps]}


def _latency_by_model(spans, gw) -> List[Dict[str, Any]]:
    by: Dict[str, List[int]] = defaultdict(list)
    for s in spans:
        if s.kind == "chat" and s.model:
            by[s.model].append(s.duration_ms)
    for r in gw:
        if r.latency_ms is not None and (r.upstream_model or r.model):
            by[r.upstream_model or r.model].append(r.latency_ms)
    rows = [{"model": m, "calls": len(v), "p50_ms": pct(v, .5), "p90_ms": pct(v, .9), "p95_ms": pct(v, .95),
             "p99_ms": pct(v, .99)} for m, v in by.items()]
    return sorted(rows, key=lambda r: -r["calls"])[:12]


def _by_model(spans, gw, mets, metric_only, db, tid, since, until) -> List[Dict[str, Any]]:
    by: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"spans": 0, "tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0, "errors": 0})
    for s in spans:
        if s.kind == "chat" and s.model:
            d = by[s.model]
            d["spans"] += 1
            d["tokens_in"] += s.tokens_in or 0
            d["tokens_out"] += s.tokens_out or 0
            d["cost_usd"] += s.cost_usd or 0
            d["errors"] += s.status == "error"
    for r in gw:
        m = r.upstream_model or r.model
        if m:
            d = by[m]
            d["spans"] += 1
            d["tokens_in"] += r.tokens_in or 0
            d["tokens_out"] += r.tokens_out or 0
            d["cost_usd"] += r.cost_usd or 0
            d["errors"] += r.outcome != "ok"
    if metric_only:
        M = AiObsMetricPoint
        for name, kind, model, v in (db.query(M.name, M.kind, M.model, func.sum(M.value))
                                     .filter(M.tenant_id == tid, M.source_id.in_(list(metric_only)), M.ts >= since,
                                             M.ts < until, M.model.isnot(None))
                                     .group_by(M.name, M.kind, M.model).all()):
            k = (kind or "").lower()
            if any(name.endswith(x) for x in _COST):
                by[model]["cost_usd"] += float(v or 0)
            elif any(name.endswith(x) for x in _TOKENS) and k in ("input", "output"):
                by[model]["tokens_in" if k == "input" else "tokens_out"] += int(v or 0)
    rows = [{"model": m, **d, "cost_usd": round(d["cost_usd"], 6)} for m, d in by.items()]
    return sorted(rows, key=lambda r: -(r["tokens_in"] + r["tokens_out"] + r["spans"]))[:12]


def _by_source(turns, gw, eff, srcs) -> List[Dict[str, Any]]:
    by: Dict[Any, Dict[str, Any]] = {}
    for t in turns:
        d = by.setdefault(t.source_id, {"traces": 0, "errors": 0})
        d["traces"] += 1
        d["errors"] += t.status == "error"
    rows = []
    for sid, d in by.items():
        s = srcs.get(sid)
        c, tk = eff.get(sid, (0.0, 0))
        rows.append({"source_id": sid, "label": source_label(s) if s else "unknown", "host_name": s.host_name if s else None,
                     "ai_item_ref": s.ai_item_ref if s else None, "host_asset_id": s.host_asset_id if s else None,
                     **d, "cost_usd": c, "tokens": tk})
    if gw:
        rows.append({"source_id": None, "label": GATEWAY, "host_name": None, "ai_item_ref": None, "host_asset_id": None,
                     "traces": len(gw), "errors": sum(1 for r in gw if r.outcome != "ok"),
                     "cost_usd": round(sum(r.cost_usd or 0 for r in gw), 6),
                     "tokens": sum((r.tokens_in or 0) + (r.tokens_out or 0) for r in gw)})
    return sorted(rows, key=lambda r: -r["traces"])


def data_health(db: Session, turns, spans, srcs: Dict[int, AiObsSource]) -> List[Dict[str, Any]]:
    """Checks on the incoming data: what share of it lacks a field the views need (0 = healthy)."""
    used = {t.source_id for t in turns} | {s.source_id for s in spans}
    chats = [s for s in spans if s.kind == "chat"]
    named = {s.source_id for s in spans if s.agent_name}

    def share(bad: int, n: int) -> Optional[float]:
        return round(bad / n, 4) if n else None
    sess_missing = (db.query(func.count(AiObsTurn.id)).join(AiObsSession, AiObsSession.id == AiObsTurn.session_id)
                    .filter(AiObsTurn.id.in_([t.id for t in turns[:5000]] or [-1]),
                            AiObsSession.session_key == AiObsTurn.trace_id).scalar() or 0)
    return [
        {"key": "agent_identity", "label": "Missing agent identity", "pct": share(
            sum(1 for sid in used if not (srcs.get(sid) and srcs[sid].agent_name) and sid not in named), len(used)),
         "hint": "Sources that send no gen_ai.agent.name: per-agent views group them under their service name."},
        {"key": "model", "label": "Model calls without a model name", "pct": share(sum(1 for s in chats if not s.model), len(chats)),
         "hint": "gen_ai.request.model / gen_ai.response.model missing on chat steps."},
        {"key": "tokens", "label": "Model calls without token counts", "pct": share(
            sum(1 for s in chats if s.tokens_in is None and s.tokens_out is None), len(chats)),
         "hint": "gen_ai.usage.* missing: tokens and cost then come from the source's metrics when it sends them."},
        {"key": "cost", "label": "Model calls without a price", "pct": share(sum(1 for s in chats if s.cost_usd is None), len(chats)),
         "hint": "No cost sent and the model has no price: set it in Administration > AI model connections."},
        {"key": "session", "label": "Turns without a session id", "pct": share(int(sess_missing), min(len(turns), 5000)),
         "hint": "session.id / gen_ai.conversation.id missing: each turn is then its own session."},
        {"key": "host", "label": "Sources not matched to an asset", "pct": share(
            sum(1 for sid in used if srcs.get(sid) and not srcs[sid].host_asset_id), len(used)),
         "hint": "Send host.name (or host.ip) as a resource attribute so the source links to its host and AI item."},
    ]


# ─── Sessions ────────────────────────────────────────────────────────────────

def _first_messages(db: Session, tid: int, session_ids: List[int]) -> Dict[int, str]:
    P, T = AiObsPayload, AiObsTurn
    rows = (db.query(T.session_id, P.text, T.started_at).join(T, T.id == P.turn_id)
            .filter(P.tenant_id == tid, P.role == "prompt", T.session_id.in_(session_ids or [-1]))
            .order_by(T.started_at.asc(), P.id.asc()).all())
    out: Dict[int, str] = {}
    for sid, text, _ in rows:
        out.setdefault(sid, (text or "")[:300])
    return out


def session_row(s: AiObsSession, src: Optional[AiObsSource], m: Optional[Dict[str, float]] = None) -> Dict[str, Any]:
    tin, tout, cost = s.tokens_in, s.tokens_out, s.cost_usd
    from_metrics = False
    if m and not (tin or tout):
        tin, tout, from_metrics = int(m["in"]), int(m["out"]), True
    if m and not cost and m["cost"]:
        cost, from_metrics = round(m["cost"], 6), True
    return {"id": str(s.id), "kind": "telemetry", "source_id": s.source_id, "source": source_label(src) if src else None,
            "host_name": src.host_name if src else None, "host_asset_id": src.host_asset_id if src else None,
            "ai_item_ref": src.ai_item_ref if src else None, "user": s.user_hash, "session_key": s.session_key,
            "turns": s.turns, "errors": s.errors, "duration_ms": s.duration_ms, "tokens_in": tin, "tokens_out": tout,
            "cost_usd": cost, "from_metrics": from_metrics, "status": "error" if s.errors else "ok",
            "rule_hits": s.rule_hits, "started_at": iso(s.started_at), "last_activity": iso(s.last_at),
            "first_message": None, "content_deleted": bool(s.content_deleted_at)}


def _gw_sessions(rows) -> List[Dict[str, Any]]:
    by: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        sid = gw_session_id(r)
        d = by.get(sid)
        if d is None:
            d = by[sid] = {"id": sid, "kind": "gateway", "source_id": None, "source": f"{GATEWAY}: {r.key_name or 'key'}",
                           "host_name": None, "host_asset_id": None, "ai_item_ref": None,
                           "user": _uhash(r.user_ref) if r.user_ref else None, "session_key": None, "turns": 0, "errors": 0,
                           "duration_ms": 0, "tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0, "from_metrics": False,
                           "status": "ok", "rule_hits": 0, "started_at": iso(r.created_at), "last_activity": iso(r.created_at),
                           "first_message": None, "content_deleted": False, "app_tag": r.app_tag}
        d["turns"] += 1
        d["errors"] += r.outcome != "ok"
        d["duration_ms"] += r.latency_ms or 0
        d["tokens_in"] += r.tokens_in or 0
        d["tokens_out"] += r.tokens_out or 0
        d["cost_usd"] = round(d["cost_usd"] + (r.cost_usd or 0), 6)
        d["started_at"] = min(d["started_at"], iso(r.created_at))
        d["last_activity"] = max(d["last_activity"], iso(r.created_at))
        d["status"] = "error" if d["errors"] else "ok"
    return list(by.values())


_SORTS = {"last_activity": lambda r: r["last_activity"] or "", "cost": lambda r: r["cost_usd"] or 0,
          "tokens": lambda r: (r["tokens_in"] or 0) + (r["tokens_out"] or 0), "turns": lambda r: r["turns"],
          "duration": lambda r: r["duration_ms"] or 0, "errors": lambda r: r["errors"]}


def sessions_list(db: Session, tid: int, *, rng: str, q: Optional[str], source_id: Optional[int], status: Optional[str],
                  include_gateway: bool, page: int, page_size: int, sort: str, with_text: bool) -> Dict[str, Any]:
    since, until, _ = window(rng)
    S = AiObsSession
    qry = db.query(S).filter(S.tenant_id == tid, S.last_at >= since)
    if source_id:
        qry = qry.filter(S.source_id == source_id)
    if status == "error":
        qry = qry.filter(S.errors > 0)
    elif status == "ok":
        qry = qry.filter(S.errors == 0)
    srcs = {s.id: s for s in sources(db, tid)}
    needle = (q or "").strip().lower()
    if needle:
        hit_src = [sid for sid, s in srcs.items() if needle in " ".join(filter(None, (s.service_name, s.host_name, s.agent_name))).lower()]
        conds = [S.user_hash == needle, S.session_key.ilike(f"%{needle[:100]}%"), S.source_id.in_(hit_src or [-1])]
        if with_text:
            P, T = AiObsPayload, AiObsTurn
            like = "%" + needle[:200].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            conds.append(S.id.in_(db.query(T.session_id).join(P, P.turn_id == T.id)
                                  .filter(P.tenant_id == tid, P.role == "prompt", func.lower(P.text).like(like, escape="\\"))))
        qry = qry.filter(or_(*conds))
    rows = qry.order_by(S.last_at.desc()).limit(ROW_CAP).all()
    mets = _metric_sums(db, tid, since, None, {r.source_id for r in rows}, by_session=True) if rows else {}
    out = [session_row(s, srcs.get(s.source_id), mets.get((s.source_id, s.session_key))) for s in rows]
    if include_gateway and not source_id:
        gw = _gw_sessions(_gw_rows(db, tid, since, until))
        if needle:
            gw = [g for g in gw if needle in (g["source"] or "").lower() or needle == (g["user"] or "") or needle in (g.get("app_tag") or "").lower()]
        if status:
            gw = [g for g in gw if g["status"] == status]
        out += gw
    desc = sort.startswith("-")
    out.sort(key=_SORTS.get(sort.lstrip("-"), _SORTS["last_activity"]), reverse=desc)
    total = len(out)
    page_rows = out[(page - 1) * page_size: page * page_size]
    if with_text:
        firsts = _first_messages(db, tid, [int(r["id"]) for r in page_rows if r["kind"] == "telemetry"])
        for r in page_rows:
            if r["kind"] == "telemetry":
                r["first_message"] = firsts.get(int(r["id"]))
    return {"rows": page_rows, "total": total, "page": page, "page_size": page_size,
            "sources": [source_view(s) for s in srcs.values()]}


# ─── Session detail ──────────────────────────────────────────────────────────

def _span_view(sp: AiObsSpan, t0: datetime) -> Dict[str, Any]:
    return {"span_id": sp.span_id, "parent_span_id": sp.parent_span_id, "kind": sp.kind, "name": sp.name,
            "offset_ms": max(0, int((sp.started_at - t0).total_seconds() * 1000)), "duration_ms": sp.duration_ms,
            "model": sp.model, "provider": sp.provider, "agent_name": sp.agent_name, "tool_name": sp.tool_name,
            "tokens_in": sp.tokens_in, "tokens_out": sp.tokens_out, "cache_read": sp.cache_read, "cache_write": sp.cache_write,
            "cost_usd": sp.cost_usd, "cost_source": sp.cost_source, "status": sp.status, "error_type": sp.error_type}


def turn_view(t: AiObsTurn, idx: int) -> Dict[str, Any]:
    return {"id": t.id, "idx": idx, "trace_id": t.trace_id, "started_at": iso(t.started_at), "duration_ms": t.duration_ms,
            "model": t.model, "spans": t.spans, "tool_calls": t.tool_calls, "tokens_in": t.tokens_in, "tokens_out": t.tokens_out,
            "cache_read": t.cache_read, "cache_write": t.cache_write, "cost_usd": t.cost_usd, "status": t.status,
            "errors": t.errors, "rule_hits": t.rule_hits, "has_content": bool(t.has_content),
            "review_status": t.review_status, "review": t.review, "evaluation": t.evaluation}


def _hotspots(turns: List[Dict[str, Any]], tools: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    return {"tools": sorted(({"tool": k, **v} for k, v in tools.items()), key=lambda r: -r["calls"])[:10],
            "cost": sorted((t for t in turns if t["cost_usd"]), key=lambda t: -t["cost_usd"])[:5],
            "slowest": sorted(turns, key=lambda t: -(t["duration_ms"] or 0))[:5]}


def _cards(turns: List[Dict[str, Any]], s_cost, tin, tout, cache_read, cache_write) -> Dict[str, Any]:
    n = len(turns)
    durs = [t["duration_ms"] or 0 for t in turns]
    base = tin + cache_read
    return {"turns": n, "errors": sum(1 for t in turns if t["status"] == "error"),
            "error_rate": round(sum(1 for t in turns if t["status"] == "error") / n, 4) if n else 0.0,
            "duration_avg_ms": round(sum(durs) / n) if n else None, "duration_max_ms": max(durs) if durs else None,
            "duration_total_ms": sum(durs), "cost_usd": s_cost, "tokens_in": tin, "tokens_out": tout,
            "cache_read": cache_read, "cache_write": cache_write,
            "cache_share": round(cache_read / base, 4) if base else None}


def session_detail(db: Session, tid: int, s: AiObsSession, can_read_content: bool) -> Dict[str, Any]:
    from grc.models import ITAsset
    src = db.query(AiObsSource).filter(AiObsSource.id == s.source_id, AiObsSource.tenant_id == tid).first()
    host = db.query(ITAsset).filter(ITAsset.id == src.host_asset_id, ITAsset.tenant_id == tid).first() \
        if src is not None and src.host_asset_id else None
    trows = db.query(AiObsTurn).filter(AiObsTurn.session_id == s.id, AiObsTurn.tenant_id == tid).order_by(AiObsTurn.started_at).all()
    spans_by: Dict[int, List[AiObsSpan]] = defaultdict(list)
    for sp in (db.query(AiObsSpan).filter(AiObsSpan.turn_id.in_([t.id for t in trows] or [-1]))
               .order_by(AiObsSpan.started_at, AiObsSpan.id).all()):
        spans_by[sp.turn_id].append(sp)
    turns, tools = [], defaultdict(lambda: {"calls": 0, "total_ms": 0, "errors": 0})
    for i, t in enumerate(trows, 1):
        v = turn_view(t, i)
        v["steps"] = [_span_view(sp, t.started_at) for sp in spans_by.get(t.id, [])]
        for sp in spans_by.get(t.id, []):
            if sp.kind == "execute_tool":
                d = tools[sp.tool_name or sp.name]
                d["calls"] += 1
                d["total_ms"] += sp.duration_ms or 0
                d["errors"] += sp.status == "error"
        turns.append(v)
    m = _metric_sums(db, tid, s.started_at - timedelta(minutes=5), None, [s.source_id], by_session=True).get((s.source_id, s.session_key))
    row = session_row(s, src, m)
    cards = _cards(turns, row["cost_usd"], row["tokens_in"], row["tokens_out"],
                   s.cache_read or (int(m["cache_read"]) if m else 0), s.cache_write or (int(m["cache_write"]) if m else 0))
    hits = (db.query(AiObsRuleHit).filter(AiObsRuleHit.tenant_id == tid, AiObsRuleHit.session_id == s.id)
            .order_by(AiObsRuleHit.created_at).all())
    return {"session": row, "source": source_view(src, host) if src else None, "cards": cards,
            "ribbon": [{"turn_id": t["id"], "idx": t["idx"], "cost_usd": t["cost_usd"], "duration_ms": t["duration_ms"],
                        "tokens": (t["tokens_in"] or 0) + (t["tokens_out"] or 0), "status": t["status"]} for t in turns],
            "turns": turns, "hotspots": _hotspots(turns, tools), "rule_hits": [hit_view(h) for h in hits],
            "can_read_content": can_read_content}


def gateway_session_detail(db: Session, tid: int, sid: str) -> Optional[Dict[str, Any]]:
    try:
        _, key_id, day, uh = sid.split(":", 3)
        start = datetime.strptime(day, "%Y-%m-%d")
        key_id = int(key_id)
    except ValueError:
        return None
    rows = [r for r in _gw_rows(db, tid, start, start + timedelta(days=1))
            if (r.key_id or 0) == key_id and _uhash(r.user_ref) == uh]
    if not rows:
        return None
    rows.sort(key=lambda r: r.created_at)
    (row,) = _gw_sessions(rows)
    turns = []
    for i, r in enumerate(rows, 1):
        m = r.upstream_model or r.model
        turns.append({"id": f"gw-{r.id}", "gateway_request_id": r.id, "idx": i, "trace_id": None,
                      "started_at": iso(r.created_at), "duration_ms": r.latency_ms or 0, "model": m, "spans": 1,
                      "tool_calls": 0, "tokens_in": r.tokens_in or 0, "tokens_out": r.tokens_out or 0, "cache_read": 0,
                      "cache_write": 0, "cost_usd": r.cost_usd, "status": "ok" if r.outcome == "ok" else "error",
                      "errors": int(r.outcome != "ok"), "rule_hits": 0, "has_content": False, "review_status": None,
                      "review": None, "evaluation": None,
                      "steps": [{"span_id": str(r.id), "parent_span_id": None, "kind": "chat", "name": f"chat {m or ''}".strip(),
                                 "offset_ms": 0, "duration_ms": r.latency_ms or 0, "model": m, "provider": r.provider,
                                 "agent_name": None, "tool_name": None, "tokens_in": r.tokens_in, "tokens_out": r.tokens_out,
                                 "cache_read": None, "cache_write": None, "cost_usd": r.cost_usd, "cost_source": "gateway",
                                 "status": "ok" if r.outcome == "ok" else "error", "error_type": r.error_class}]})
    cards = _cards(turns, row["cost_usd"], row["tokens_in"], row["tokens_out"], 0, 0)
    return {"session": row, "source": None, "cards": cards,
            "ribbon": [{"turn_id": t["id"], "idx": t["idx"], "cost_usd": t["cost_usd"], "duration_ms": t["duration_ms"],
                        "tokens": t["tokens_in"] + t["tokens_out"], "status": t["status"]} for t in turns],
            "turns": turns, "hotspots": _hotspots(turns, {}), "rule_hits": [], "can_read_content": False}


def hit_view(h: AiObsRuleHit) -> Dict[str, Any]:
    return {"id": h.id, "rule": h.rule, "severity": h.severity, "source_id": h.source_id, "session_id": h.session_id,
            "turn_id": h.turn_id, "span_id": h.span_id, "host_asset_id": h.host_asset_id, "ai_item_ref": h.ai_item_ref,
            "subject": h.subject, "detail": h.detail, "vuln_id": h.vuln_id, "created_at": iso(h.created_at)}


# ─── Agent graph and behaviour ───────────────────────────────────────────────

def _spans_with_turns(db: Session, tid: int, since: datetime, until: datetime, source_id: Optional[int]):
    S, T = AiObsSpan, AiObsTurn
    q = (db.query(S.turn_id, S.span_id, S.parent_span_id, S.kind, S.name, S.model, S.tool_name, S.agent_name, S.status,
                  S.error_type, S.duration_ms, S.started_at, S.tokens_in, S.tokens_out, T.source_id)
         .join(T, T.id == S.turn_id).filter(T.tenant_id == tid, T.started_at >= since, T.started_at < until))
    if source_id:
        q = q.filter(T.source_id == source_id)
    by: Dict[int, list] = defaultdict(list)
    for r in q.order_by(S.turn_id, S.started_at, S.id).limit(ROW_CAP).all():
        by[r.turn_id].append(r)
    return by


def _owner(r, idx: Dict[str, Any], root: str) -> str:
    """The agent that ran a step: the nearest invoke_agent ancestor with a name, else the source."""
    seen, p = set(), r.parent_span_id
    while p and p in idx and p not in seen:
        seen.add(p)
        a = idx[p]
        if a.kind == "invoke_agent" and a.agent_name:
            return f"agent:{a.agent_name}"
        p = a.parent_span_id
    return root


def graph(db: Session, tid: int, rng: str, source_id: Optional[int] = None, include_gateway: bool = True) -> Dict[str, Any]:
    since, until, _ = window(rng)
    srcs = {s.id: s for s in sources(db, tid)}
    nodes: Dict[str, Dict[str, Any]] = {}
    edges: Dict[Tuple[str, str], Dict[str, Any]] = {}

    def node(nid: str, kind: str, label: str, **extra) -> str:
        n = nodes.setdefault(nid, {"id": nid, "kind": kind, "label": label, "calls": 0, "errors": 0, **extra})
        n["calls"] += 1
        return nid

    def edge(a: str, b: str, err: bool, ms: int, tokens: int = 0) -> None:
        e = edges.setdefault((a, b), {"source": a, "target": b, "count": 0, "errors": 0, "total_ms": 0, "tokens": 0})
        e["count"] += 1
        e["errors"] += err
        e["total_ms"] += ms or 0
        e["tokens"] += tokens
        if err:
            nodes[b]["errors"] += 1
    for turn_spans in _spans_with_turns(db, tid, since, until, source_id).values():
        sid = turn_spans[0].source_id
        s = srcs.get(sid)
        root = node(f"source:{sid}", "agent", source_label(s) if s else "unknown", source_id=sid,
                    ai_item_ref=s.ai_item_ref if s else None, host_asset_id=s.host_asset_id if s else None)
        idx = {r.span_id: r for r in turn_spans}
        for r in turn_spans:
            owner = _owner(r, idx, root)
            err = r.status == "error"
            if r.kind == "invoke_agent" and r.agent_name and f"agent:{r.agent_name}" != owner:
                edge(owner, node(f"agent:{r.agent_name}", "subagent", r.agent_name), err, r.duration_ms)
            elif r.kind == "chat" and r.model:
                edge(owner, node(f"model:{r.model}", "model", r.model), err, r.duration_ms, (r.tokens_in or 0) + (r.tokens_out or 0))
            elif r.kind == "execute_tool":
                t = r.tool_name or r.name
                edge(owner, node(f"tool:{t}", "tool", t), err, r.duration_ms)
    if include_gateway and not source_id:
        for r in _gw_rows(db, tid, since, until):
            k = node(f"gwkey:{r.key_id}", "agent", f"{GATEWAY}: {r.key_name or 'key'}", gateway=True)
            m = r.upstream_model or r.model
            if m:
                edge(k, node(f"model:{m}", "model", m), r.outcome != "ok", r.latency_ms or 0, (r.tokens_in or 0) + (r.tokens_out or 0))
    return {"range": rng, "nodes": list(nodes.values()), "edges": sorted(edges.values(), key=lambda e: -e["count"])}


def behaviour(db: Session, tid: int, rng: str, source_id: Optional[int] = None) -> Dict[str, Any]:
    since, until, _ = window(rng)
    srcs = {s.id: s for s in sources(db, tid)}
    agents: Dict[str, Dict[str, Any]] = {}
    for turn_id, spans in _spans_with_turns(db, tid, since, until, source_id).items():
        sid = spans[0].source_id
        s = srcs.get(sid)
        root = f"source:{sid}"
        idx = {r.span_id: r for r in spans}
        seq: Dict[str, List[Any]] = defaultdict(list)
        for r in spans:
            seq[_owner(r, idx, root)].append(r)
        for owner, rs in seq.items():
            label = owner.split(":", 1)[1] if owner.startswith("agent:") else (source_label(s) if s else "unknown")
            a = agents.setdefault(owner, {"id": owner, "label": label, "source_id": sid, "turns": 0, "tool_calls": 0,
                                          "tool_errors": 0, "model_calls": 0, "loops": 0, "loop_turns": [],
                                          "tools": Counter(), "failures": Counter(), "max_tools_in_turn": 0})
            a["turns"] += 1
            tools = [r for r in rs if r.kind == "execute_tool"]
            a["tool_calls"] += len(tools)
            a["model_calls"] += sum(1 for r in rs if r.kind == "chat")
            a["max_tools_in_turn"] = max(a["max_tools_in_turn"], len(tools))
            run, last, looped = 0, None, False
            for r in tools:
                name = r.tool_name or r.name
                a["tools"][name] += 1
                run = run + 1 if name == last else 1
                last = name
                if run == LOOP_RUN:
                    a["loops"] += 1
                    looped = True
            if looped and len(a["loop_turns"]) < 10:
                a["loop_turns"].append(turn_id)
            for r in rs:
                if r.status == "error":
                    a["failures"][f"{r.tool_name or r.model or r.name} · {r.error_type or 'error'}"] += 1
                    a["tool_errors"] += r.kind == "execute_tool"
    out = []
    for a in agents.values():
        total = sum(a["tools"].values())
        out.append({**{k: v for k, v in a.items() if k not in ("tools", "failures")},
                    "avg_tools_per_turn": round(a["tool_calls"] / a["turns"], 2) if a["turns"] else 0,
                    "tool_error_rate": round(a["tool_errors"] / a["tool_calls"], 4) if a["tool_calls"] else 0.0,
                    "tool_preferences": [{"tool": t, "calls": n, "share": round(n / total, 4)} for t, n in a["tools"].most_common(10)],
                    "failure_patterns": [{"pattern": p, "count": n} for p, n in a["failures"].most_common(10)]})
    return {"range": rng, "agents": sorted(out, key=lambda a: -a["turns"])}


# ─── Discovery: unhealthy turns ──────────────────────────────────────────────

def discovery(db: Session, tid: int, rng: str, source_id: Optional[int] = None, limit: int = 200) -> Dict[str, Any]:
    since, until, _ = window(rng)
    T = AiObsTurn
    q = db.query(T).filter(T.tenant_id == tid, T.started_at >= since, T.started_at < until)
    if source_id:
        q = q.filter(T.source_id == source_id)
    rows = q.order_by(T.started_at.desc()).limit(ROW_CAP).all()
    slow = max(pct([t.duration_ms for t in rows], 0.95) or 0, 30_000)
    costs = [t.cost_usd for t in rows if t.cost_usd]
    pricey = max(pct(costs, 0.95) or 0, 0.05) if costs else None
    srcs = {s.id: s for s in sources(db, tid)}
    out = []
    for t in rows:
        why = []
        if t.status == "error":
            why.append({"kind": "error", "label": f"{t.errors} failed step(s)"})
        if t.duration_ms >= slow:
            why.append({"kind": "slow", "label": f"slower than {slow // 1000} s"})
        if pricey is not None and (t.cost_usd or 0) >= pricey:
            why.append({"kind": "expensive", "label": f"cost ≥ ${pricey:,.2f}"})
        if t.rule_hits:
            why.append({"kind": "rule", "label": f"{t.rule_hits} rule hit(s)"})
        if t.evaluation and t.evaluation.get("passed") is False:
            why.append({"kind": "evaluation", "label": "failed its online evaluation"})
        if why:
            s = srcs.get(t.source_id)
            out.append({**turn_view(t, 0), "session_id": t.session_id, "source": source_label(s) if s else None,
                        "source_id": t.source_id, "reasons": why})
    return {"range": rng, "thresholds": {"slow_ms": slow, "expensive_usd": pricey}, "total": len(out), "rows": out[:limit]}
