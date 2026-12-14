"""Read side of AI Observability: Insights, Sessions, session detail, agent graph, agent behaviour, discovery.

Customer AI gateway requests (grc_ai_gateway_requests) are read too, as source "AI gateway": each request is one
turn with one chat step, and a key's requests by one user on one day are one session (id "gw:<key>:<day>:<user
hash>"). A gateway error is a failed call (outcome error), not a blocked or rate-limited one. An application that
both exports OTLP and calls through the gateway is counted twice (once per source): pick one per app.

Tokens and cost of a telemetry source come from its turns (their model calls); a source whose turns carry none
(Claude Code exports them as metrics) is counted from its token / cost metrics: metric_use decides that once per
source and window, for totals and charts alike, so the cards are never 0 when the data exists.

Totals and per-source counts are SQL aggregates; percentiles and charts are computed in Python over the newest
ROW_CAP rows of the window (works on PostgreSQL and sqlite). Sessions are sorted and paged in SQL.
"""
from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import case, exists, func, or_, select
from sqlalchemy.orm import Session

from .models import AiObsMetricPoint, AiObsPayload, AiObsRuleHit, AiObsSession, AiObsSource, AiObsSpan, AiObsTurn

RANGES = {"15m": (timedelta(minutes=15), "minute"), "1h": (timedelta(hours=1), "minute"),
          "24h": (timedelta(hours=24), "hour"), "2d": (timedelta(days=2), "hour"), "3d": (timedelta(days=3), "hour"),
          "7d": (timedelta(days=7), "hour"), "14d": (timedelta(days=14), "day"), "30d": (timedelta(days=30), "day"),
          "60d": (timedelta(days=60), "day"), "90d": (timedelta(days=90), "day")}
ROW_CAP = 100_000                 # turns / spans read for one chart (shortcut: Python bucketing; SQL rollups past this)
GATEWAY = "AI gateway"
_COST = ("cost.usage", "cost_usage")
_TOKENS = ("token.usage", "token_usage")
_CLI_SESSIONS = ("session.count", "session_count")
LOOP_RUN = 3                      # the same tool this many times in a row within a turn = a loop
LOOP_TURNS_SHOWN = 10              # turn numbers listed per agent (loop_turn_count is the true count)
MAX_MERGE = 10_000                # sessions read to merge one page with the gateway's
_NOT_ERRORS = ("rate_limited", "concurrency_limited")
DEFAULT_STREAM = "default"        # a source sent without a stream-name header is on the default stream
TOP_MODELS = 6                    # models drawn on their own in the trend charts; the rest are "Other"
OTHER, UNKNOWN_MODEL = "Other", "Unknown model"
AGENT_DAYS = 30                   # sub-agent names offered as a filter: those seen in this many days


def gw_error(r) -> bool:
    """A failed gateway call: not a blocked (guardrail) or rate-limited one."""
    return r.outcome == "error" and (r.error_class or "") not in _NOT_ERRORS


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


def sync_view(s: AiObsSource) -> Dict[str, Any]:
    """How far the agent / agentless scan has read the program's history on its host (bytes; percent None = unknown)."""
    done, total = s.sync_done or 0, s.sync_total or 0
    return {"origin": s.sync_origin, "at": iso(s.synced_at), "files": s.sync_files, "done": done, "total": total,
            "percent": round(100 * done / total, 1) if total else None,
            "ahead": s.sync_ahead,   # bytes of new / last-24-hour history still unread (None: an older agent)
            # the older days a user asked for: their size and what is left to read (None until measured)
            "range": {"since": iso(s.want_since), "total": s.sync_range, "left": s.sync_range_left,
                      # the request: when and by whom it was confirmed, and when the PC got it (None: not yet)
                      "asked_at": iso(s.want_at), "asked_by": s.want_by, "sent_at": iso(s.want_sent_at)}
            if s.want_since else None}


def source_approval(s: AiObsSource, amap=None) -> Dict[str, Any]:
    """The AI inventory decision for the source's app on its PC: approvals are kept in one place (AI Observability >
    AI tools); the source row's own approval columns are no longer read or written."""
    from sqlalchemy.orm import object_session
    from grc.modules.ai_inventory.approval import approval_for
    ref = s.ai_item_ref or ""
    key = s.catalogue_key or (ref.partition(":")[2] if ref and not ref.startswith("otel:") else f"otel:{s.service_name}")
    return approval_for(object_session(s), s.tenant_id, key, s.host_asset_id, _map=amap)


def source_view(s: AiObsSource, host=None, suggested=None, amap=None) -> Dict[str, Any]:
    decision = source_approval(s, amap)
    return {"id": s.id, "label": source_label(s), "service_name": s.service_name, "service_version": s.service_version,
            "agent_name": s.agent_name, "host_name": s.host_name, "host_ip": s.host_ip, "stream": s.stream,
            "catalogue_key": s.catalogue_key, "host_asset_id": s.host_asset_id, "key_id": s.key_id,
            "host_asset_name": (host.host_name or host.name) if host is not None else None,
            "host_link": s.host_link if s.host_asset_id else None, "host_link_by": s.host_link_by,
            "host_link_at": iso(s.host_link_at), "suggested_host_id": s.suggested_host_id if not s.host_asset_id else None,
            "suggested_host_name": (suggested.host_name or suggested.name) if suggested is not None and not s.host_asset_id else None,
            "ai_item_ref": s.ai_item_ref,
            "registered": bool(s.host_asset_id and s.ai_item_ref and not s.ai_item_ref.startswith("otel:")),
            "texts_unscanned": s.texts_unscanned or 0, "unscanned_at": iso(s.unscanned_at),
            "approval": decision["status"], "approval_by": decision["decided_by"], "approval_at": decision["decided_at"],
            "budget_usd": s.budget_usd, "models": list(s.models_seen or []), "has_traces": bool(s.has_traces),
            "first_seen": iso(s.first_seen), "last_seen": iso(s.last_seen), "sync": sync_view(s)}


def sources(db: Session, tid: int) -> List[AiObsSource]:
    return db.query(AiObsSource).filter(AiObsSource.tenant_id == tid).order_by(AiObsSource.last_seen.desc()).all()


def _span_agents(db: Session, tid: int) -> Dict[int, List[str]]:
    """{source id: the sub-agent names (span gen_ai.agent.name) its turns ran in the last AGENT_DAYS days}."""
    S, T = AiObsSpan, AiObsTurn
    out: Dict[int, List[str]] = defaultdict(list)
    for sid, name in (db.query(T.source_id, S.agent_name).join(T, T.id == S.turn_id)
                      .filter(S.tenant_id == tid, S.started_at >= datetime.utcnow() - timedelta(days=AGENT_DAYS),
                              S.agent_name.isnot(None)).distinct().limit(500)):
        out[sid].append(name)
    return out


PC_OFFLINE = timedelta(minutes=15)   # agents check in every minute: past this the PC is off or cut off


FIRST_READ_WINDOW = timedelta(hours=24)


def waiting_pcs(db: Session, tid: int, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """PCs whose agent was installed in the last 24 h and is checking in, but none of their AI history is here yet:
    the page says "waiting for the first AI read" instead of staying blank.
    shortcut: a PC with no AI program at all also shows for its first 24 h; past that it drops off."""
    from grc.models import ComplianceAgent, ITAsset
    now = now or datetime.utcnow()
    have = select(AiObsSource.host_asset_id).where(AiObsSource.tenant_id == tid, AiObsSource.host_asset_id.isnot(None))
    rows = (db.query(ComplianceAgent, ITAsset.name)
            .join(ITAsset, ITAsset.id == ComplianceAgent.asset_id)
            .filter(ComplianceAgent.tenant_id == tid, ComplianceAgent.status == "active",
                    func.coalesce(ComplianceAgent.enrolled_at, ComplianceAgent.created_at) >= now - FIRST_READ_WINDOW,
                    ComplianceAgent.last_heartbeat_at >= now - PC_OFFLINE, ComplianceAgent.asset_id.notin_(have))
            .order_by(ComplianceAgent.created_at.desc()).all())
    seen: Dict[int, Dict[str, Any]] = {}
    for a, name in rows:
        if a.asset_id not in seen:
            when = a.enrolled_at or a.created_at
            seen[a.asset_id] = {"host_id": a.asset_id, "name": name or a.hostname, "installed_at": when.isoformat() + "Z" if when else None,
                                "agent_version": a.agent_version}
    return list(seen.values())


def _pc_states(db: Session, tid: int, host_ids: set) -> Dict[int, Dict[str, Any]]:
    """Per PC with an agent: online / offline (no check-in for 15 min) / removed (every agent on it revoked)."""
    from grc.models import ComplianceAgent
    if not host_ids:
        return {}
    by: Dict[int, list] = {}
    for a in db.query(ComplianceAgent).filter(ComplianceAgent.tenant_id == tid, ComplianceAgent.asset_id.in_(host_ids)):
        by.setdefault(a.asset_id, []).append(a)
    now, out = datetime.utcnow(), {}
    for hid, ags in by.items():
        live = [a for a in ags if a.status != "revoked"]
        if not live:
            last = max((a.revoked_at for a in ags if a.revoked_at), default=None)
            out[hid] = {"state": "removed", "at": iso(last)}
            continue
        seen = max((a.last_heartbeat_at for a in live if a.last_heartbeat_at), default=None)
        out[hid] = {"state": "online" if seen and now - seen < PC_OFFLINE else "offline", "at": iso(seen)}
    return out


def sources_listed(db: Session, tid: int) -> List[Dict[str, Any]]:
    from grc.models import ITAsset
    rows = sources(db, tid)
    ids = {i for s in rows for i in (s.host_asset_id, s.suggested_host_id) if i}
    hosts = {h.id: h for h in db.query(ITAsset).filter(ITAsset.tenant_id == tid, ITAsset.id.in_(ids or [-1]))}
    month = datetime.utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    spent = effective(db, tid, month, None)
    agents = _span_agents(db, tid)
    pcs = _pc_states(db, tid, {s.host_asset_id for s in rows if s.host_asset_id and s.sync_origin == "agent"})
    from grc.modules.ai_inventory.approval import approval_map
    amap = approval_map(db, tid)
    out = []
    for s in rows:
        v = source_view(s, hosts.get(s.host_asset_id), hosts.get(s.suggested_host_id), amap)
        if v.get("sync") is not None and s.sync_origin == "agent" and s.host_asset_id in pcs:
            v["sync"]["pc"] = pcs[s.host_asset_id]
        elif v.get("sync") is not None and s.sync_origin == "agentless" and s.want_since is not None:
            # agentless: the PC's asset is gone, or the last read of the asked-for days could not go on (and why)
            if s.host_asset_id and s.host_asset_id not in hosts:
                v["sync"]["pc"] = {"state": "removed", "at": None, "note": "the PC was removed from the inventory"}
            elif s.want_error:
                v["sync"]["pc"] = {"state": "offline", "at": iso(s.synced_at), "note": s.want_error}
        v["month_cost_usd"], v["month_tokens"] = spent.get(s.id, (0.0, 0))
        v["agents"] = sorted(agents.get(s.id, []))
        out.append(v)
    return out


# ─── filters: source, stream, sub-agent ──────────────────────────────────────

# An app across PCs: its AI catalogue key, else (an OpenTelemetry app) its agent or service name.
APP_KEY = func.coalesce(AiObsSource.catalogue_key, AiObsSource.agent_name, AiObsSource.service_name)
PC_SEARCH_LIMIT = 20


def scope_ids(db: Session, tid: int, source_id: Optional[int], stream: Optional[str],
              host_id: Optional[int] = None, app: Optional[str] = None, model: Optional[str] = None) -> Optional[List[int]]:
    """The source ids a view is limited to (None = every source). A source without a stream is on "default";
    host_id = the sources on that inventory asset (PC); app = the sources of that app (APP_KEY) on any PC;
    model = the sources that have called that model (their models_seen): a whole app's sessions, not only its turns
    on that model, so a session's cost and steps are never split."""
    if not source_id and not stream and not host_id and not app and not model:
        return None
    q = db.query(AiObsSource.id, AiObsSource.models_seen).filter(AiObsSource.tenant_id == tid)
    if source_id:
        q = q.filter(AiObsSource.id == source_id)
    if host_id:
        q = q.filter(AiObsSource.host_asset_id == host_id)
    if stream:
        q = q.filter(func.coalesce(AiObsSource.stream, DEFAULT_STREAM) == stream)
    if app:
        q = q.filter(APP_KEY == app)
    # shortcut: models_seen is JSON (no portable "contains" in SQL), so it is matched here; fine for tens of thousands of sources
    return [i for i, seen in q if not model or model in (seen or [])]


def filter_options(db: Session, tid: int, host_id: Optional[int] = None, stream: Optional[str] = None) -> Dict[str, Any]:
    """The page's App and Model filters (on one PC, or across the estate), how many PCs the PC search covers, and the
    picked PC's name. Grouped in SQL by app; models are read off the sources' models_seen."""
    S = AiObsSource
    q = db.query(S).filter(S.tenant_id == tid)
    if stream:
        q = q.filter(func.coalesce(S.stream, DEFAULT_STREAM) == stream)
    pcs_total = q.with_entities(func.count(func.distinct(S.host_asset_id))).scalar() or 0
    if host_id:
        q = q.filter(S.host_asset_id == host_id)
    apps: Dict[str, Dict[str, Any]] = {}
    models: Counter = Counter()
    for key, agent_name, service, seen, hid in q.with_entities(APP_KEY, S.agent_name, S.service_name, S.models_seen,
                                                               S.host_asset_id):
        a = apps.setdefault(key, {"key": key, "labels": Counter(), "sources": 0, "pcs": set()})
        a["labels"][agent_name or service] += 1
        a["sources"] += 1
        if hid:
            a["pcs"].add(hid)
        models.update(set(seen or []))
    out = [{"key": a["key"], "label": a["labels"].most_common(1)[0][0], "sources": a["sources"], "pcs": len(a["pcs"])}
           for a in apps.values()]
    pc = pc_search(db, tid, None, 1, stream, host_id)["rows"] if host_id else []
    return {"apps": sorted(out, key=lambda a: (-a["sources"], a["label"].lower())),
            "models": [{"model": m, "sources": n} for m, n in sorted(models.items(), key=lambda kv: (-kv[1], kv[0]))],
            "pcs_total": pcs_total, "pc": pc[0] if pc else None}


def pc_search(db: Session, tid: int, text: Optional[str], limit: int = PC_SEARCH_LIMIT, stream: Optional[str] = None,
              host_id: Optional[int] = None) -> Dict[str, Any]:
    """PCs (inventory assets with AI sources) whose name or IP holds text: at most limit, by name, with their app
    count; total = every match. host_id = that one PC."""
    from sqlalchemy import and_
    from grc.models import ITAsset as A
    S = AiObsSource
    conds = [S.tenant_id == tid, S.host_asset_id.isnot(None)]
    if stream:
        conds.append(func.coalesce(S.stream, DEFAULT_STREAM) == stream)
    if host_id:
        conds.append(S.host_asset_id == host_id)
    if text and text.strip():
        like = "%" + text.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        conds.append(or_(*(c.ilike(like, escape="\\") for c in (A.host_name, A.name, A.ip_address, S.host_name, S.host_ip))))
    on = and_(A.id == S.host_asset_id, A.tenant_id == tid)
    match = select(S.host_asset_id).outerjoin(A, on).where(*conds).distinct()
    total = db.query(func.count()).select_from(match.subquery()).scalar() or 0
    name = func.coalesce(A.host_name, A.name, func.max(S.host_name))
    rows = (db.query(S.host_asset_id, name, A.ip_address, func.max(S.host_ip), func.count(S.id))
            .outerjoin(A, on).filter(S.tenant_id == tid, S.host_asset_id.in_(match))
            .group_by(S.host_asset_id, A.host_name, A.name, A.ip_address)
            .order_by(func.lower(name), S.host_asset_id).limit(limit).all())
    return {"total": total, "rows": [{"host_id": hid, "name": n or f"PC {hid}", "ip": ip or sip, "apps": apps}
                                     for hid, n, ip, sip, apps in rows]}


def _scoped(q, tid: int, since: datetime, sids: Optional[List[int]], agent: Optional[str]):
    """Limit a query on turns to the sources and to the turns in which the sub-agent ran a step (never the turns left on
    a row that is not a chat of its own: a copy's lines the chat holds too, an app's own job)."""
    T, S = AiObsTurn, AiObsSpan
    q = q.filter(T.session_id.notin_(select(AiObsSession.id).where(AiObsSession.tenant_id == tid,
                                                                   AiObsSession.merged_into.isnot(None))))
    if sids is not None:
        q = q.filter(T.source_id.in_(sids or [-1]))
    if agent:   # a turn's steps start at or after the turn, so the span time bound uses the span index
        q = q.filter(T.id.in_(select(S.turn_id).where(S.tenant_id == tid, S.agent_name == agent, S.started_at >= since)))
    return q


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
    out: Dict[Any, Dict[str, float]] = defaultdict(lambda: {"cost": 0.0, "in": 0, "out": 0, "cache_read": 0, "cache_write": 0,
                                                            "active_s": None, "cli_sessions": None})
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
        elif "active_time" in name:              # Claude Code's active time (seconds, by type user / cli)
            d["active_s"] = (d["active_s"] or 0.0) + v
        elif name.endswith(_CLI_SESSIONS):       # Claude Code's CLI sessions started
            d["cli_sessions"] = (d["cli_sessions"] or 0) + int(v)
    return out


def turn_sums(db: Session, tid: int, since: datetime, until: Optional[datetime],
              sids: Optional[List[int]] = None, agent: Optional[str] = None) -> Dict[int, Dict[str, Any]]:
    """{source id: turns, errors, cost, in, out, cache_read} of the turns that started in the window (SQL)."""
    T = AiObsTurn
    q = (db.query(T.source_id, func.count(T.id), func.coalesce(func.sum(case((T.status == "error", 1), else_=0)), 0),
                  func.coalesce(func.sum(T.cost_usd), 0.0), func.coalesce(func.sum(T.tokens_in), 0),
                  func.coalesce(func.sum(T.tokens_out), 0), func.coalesce(func.sum(T.cache_read), 0),
                  func.coalesce(func.sum(T.cache_write), 0), func.coalesce(func.sum(T.failed_steps), 0),
                  func.coalesce(func.sum(T.tool_calls), 0))
         .filter(T.tenant_id == tid, T.started_at >= since))
    if until is not None:
        q = q.filter(T.started_at < until)
    q = _scoped(q, tid, since, sids, agent)
    return {r[0]: {"turns": int(r[1]), "errors": int(r[2]), "cost": float(r[3] or 0), "in": int(r[4]), "out": int(r[5]),
                   "cache_read": int(r[6]), "cache_write": int(r[7]), "failed_steps": int(r[8]), "tool_calls": int(r[9])}
            for r in q.group_by(T.source_id).all()}


def metric_use(sums: Dict[int, Dict[str, Any]], mets: Dict[Any, Dict[str, float]]) -> Dict[int, set]:
    """Per source, what comes from its metrics ({"cost", "tokens"}): what its turns do not carry."""
    out: Dict[int, set] = {}
    for sid, m in mets.items():
        t = sums.get(sid) or {}
        use = set()
        if not t.get("cost") and m["cost"]:
            use.add("cost")
        if not (t.get("in") or t.get("out")) and (m["in"] or m["out"]):
            use.add("tokens")
        if use:
            out[sid] = use
    return out


def _combine(sums, mets, use) -> Dict[int, Tuple[float, int]]:
    out = {}
    for sid in set(sums) | set(use):
        t, m, u = sums.get(sid) or {}, mets.get(sid), use.get(sid, set())
        c = m["cost"] if "cost" in u else t.get("cost", 0.0)
        tk = (m["in"] + m["out"]) if "tokens" in u else t.get("in", 0) + t.get("out", 0)
        out[sid] = (round(c, 6), int(tk))
    return out


def effective(db: Session, tid: int, since: datetime, until: Optional[datetime],
              source_id: Optional[int] = None) -> Dict[int, Tuple[float, int]]:
    """{source id: (USD, tokens)} in the window: turn sums, else metric sums (metric_use)."""
    sums = turn_sums(db, tid, since, until, [source_id] if source_id else None)
    mets = _metric_sums(db, tid, since, until, [source_id] if source_id else None)
    return _combine(sums, mets, metric_use(sums, mets))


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

def _turn_rows(db: Session, tid: int, since: datetime, until: datetime, sids: Optional[List[int]], agent: Optional[str]):
    T = AiObsTurn
    q = db.query(T.id, T.source_id, T.started_at, T.duration_ms, T.tokens_in, T.tokens_out, T.cost_usd, T.status,
                 T.model, T.session_id).filter(T.tenant_id == tid, T.started_at >= since, T.started_at < until)
    return _scoped(q, tid, since, sids, agent).order_by(T.started_at.desc()).limit(ROW_CAP).all()


def _span_rows(db: Session, tid: int, since: datetime, until: datetime, sids: Optional[List[int]], agent: Optional[str]):
    S, T = AiObsSpan, AiObsTurn
    q = (db.query(S.kind, S.model, S.duration_ms, S.tokens_in, S.tokens_out, S.cost_usd, S.status, S.agent_name,
                  S.started_at, S.tool_name, T.source_id, S.turn_id, S.cache_read, S.cache_write)
         .join(T, T.id == S.turn_id).filter(S.tenant_id == tid, S.started_at >= since, S.started_at < until))
    return _scoped(q, tid, since, sids, agent).order_by(S.started_at.desc()).limit(ROW_CAP).all()


def _window(db: Session, tid: int, since: datetime, until: datetime, sids: Optional[List[int]], agent: Optional[str],
            gw_on: bool):
    """Everything one window's cards need: SQL sums per source, metric sums and their use, gateway rows. Metrics
    carry no sub-agent, so a sub-agent filter leaves them out."""
    sums = turn_sums(db, tid, since, until, sids, agent)
    mets = {} if agent else _metric_sums(db, tid, since, until, sids)
    use = metric_use(sums, mets)
    gw = _gw_rows(db, tid, since, until) if gw_on else []
    return sums, mets, use, gw


def _metric_total(mets, key: str):
    """The sum of an activity metric over the sources (None when no source sent it)."""
    vals = [m[key] for m in mets.values() if m[key] is not None]
    return sum(vals) if vals else None


def _totals(db: Session, tid: int, since: datetime, until: datetime, sids: Optional[List[int]], agent: Optional[str], w,
            turns) -> Dict[str, Any]:
    sums, mets, use, gw = w
    T = AiObsTurn
    sq = db.query(func.count(func.distinct(T.session_id))).filter(T.tenant_id == tid, T.started_at >= since, T.started_at < until)
    sq = _scoped(sq, tid, since, sids, agent)
    active = _metric_total(mets, "active_s")
    n = sum(t["turns"] for t in sums.values()) + len(gw)
    errs = sum(t["errors"] for t in sums.values()) + sum(1 for r in gw if gw_error(r))
    lat = [t.duration_ms for t in turns] + [r.latency_ms for r in gw if r.latency_ms is not None]
    eff = _combine(sums, mets, use)
    tok = {k: sum((mets[s][k] if "tokens" in use.get(s, ()) else t.get(k, 0)) for s, t in sums.items())
           + sum(mets[s][k] for s in use if s not in sums and "tokens" in use[s])
           for k in ("in", "out", "cache_read", "cache_write")}
    return {"traces": n, "errors": errs, "error_rate": round(errs / n, 4) if n else 0.0, "p50_ms": pct(lat, 0.5),
            "p95_ms": pct(lat, 0.95),
            "cost_usd": round(sum(c for c, _ in eff.values()) + sum(r.cost_usd or 0 for r in gw), 6),
            "tokens": sum(t for _, t in eff.values()) + sum((r.tokens_in or 0) + (r.tokens_out or 0) for r in gw),
            "tokens_in": tok["in"] + sum(r.tokens_in or 0 for r in gw),
            "tokens_out": tok["out"] + sum(r.tokens_out or 0 for r in gw), "cache_read": int(tok["cache_read"]),
            # tokens_in is fresh input only; input read from / written to the prompt cache is counted apart
            "cache_write": int(tok["cache_write"]),
            "failed_steps": sum(t.get("failed_steps", 0) for t in sums.values()),     # tool steps; not errors
            # the Dashboard's names: answers (model calls) that failed vs tool steps that failed; calls with no price
            "answer_errors": errs, "answer_error_rate": round(errs / n, 4) if n else 0.0,
            "tool_steps": sum(t.get("tool_calls", 0) for t in sums.values()),
            "tool_step_errors": sum(t.get("failed_steps", 0) for t in sums.values()),
            "unpriced_calls": _unpriced(db, tid, since, until, sids, agent) + sum(1 for r in gw if r.cost_usd is None
                                                                               and (r.tokens_in or r.tokens_out)),
            # sources that sent something in this range (not every source ever seen)
            "sources_active": len(set(sums) | {s for s, m in mets.items() if any(m.values())}) + (1 if gw else 0),
            "sessions": int(sq.scalar() or 0) + len({gw_session_id(r) for r in gw}),
            "active_time_s": round(active, 1) if active is not None else None,
            "cli_sessions": _metric_total(mets, "cli_sessions")}


def _unpriced(db: Session, tid: int, since: datetime, until: datetime, sids: Optional[List[int]],
              agent: Optional[str]) -> int:
    """Model calls in the window that used tokens but have no price (no list price and none set by the tenant)."""
    S, T = AiObsSpan, AiObsTurn
    q = (db.query(func.count(S.id)).join(T, T.id == S.turn_id)
         .filter(S.tenant_id == tid, S.kind == "chat", S.cost_usd.is_(None), S.started_at >= since, S.started_at < until,
                 or_(S.tokens_in > 0, S.tokens_out > 0)))
    return int(_scoped(q, tid, since, sids, agent).scalar() or 0)


def insights(db: Session, tid: int, rng: str, source_id: Optional[int] = None, include_gateway: bool = True,
             now: Optional[datetime] = None, stream: Optional[str] = None, agent: Optional[str] = None,
             host_id: Optional[int] = None, app: Optional[str] = None, model: Optional[str] = None) -> Dict[str, Any]:
    since, until, unit = window(rng, now)
    prev_since = since - (until - since)
    sids = scope_ids(db, tid, source_id, stream, host_id, app, model)
    gw_on = include_gateway and sids is None and not agent      # the gateway has no stream and no sub-agents
    turns = _turn_rows(db, tid, since, until, sids, agent)
    spans = _span_rows(db, tid, since, until, sids, agent)
    w = _window(db, tid, since, until, sids, agent, gw_on)
    sums, mets, use, gw = w
    totals = _totals(db, tid, since, until, sids, agent, w, turns)
    p_turns = _turn_rows(db, tid, prev_since, since, sids, agent)
    previous = _totals(db, tid, prev_since, since, sids, agent, _window(db, tid, prev_since, since, sids, agent, gw_on), p_turns)
    srcs = {s.id: s for s in sources(db, tid)}
    return {"range": rng, "bucket": unit, "from": iso(since), "to": iso(until), "totals": totals, "previous": previous,
            "timeline": _timeline(db, tid, since, until, unit, turns, spans, gw, use, srcs),
            "latency_by_model": _latency_by_model(spans, gw), "by_model": _by_model(spans, gw, use, db, tid, since, until),
            "by_source": _by_source(sums, gw, _combine(sums, mets, use), srcs), "health": data_health(db, turns, spans, srcs),
            "sources": [source_view(s) for s in srcs.values()], "gateway_included": gw_on}


def _timeline(db, tid, since, until, unit, turns, spans, gw, use, srcs) -> Dict[str, Any]:
    steps = _steps(since, until, unit)
    pts = {t: {"t": iso(t), "traces": 0, "errors": 0, "cost_usd": 0.0, "tokens_in": 0, "tokens_out": 0,
               "invoke_agent": 0, "chat": 0, "execute_tool": 0, "other": 0} for t in steps}
    by_service: Dict[datetime, Counter] = defaultdict(Counter)
    errs_service: Dict[datetime, Counter] = defaultdict(Counter)
    m_cost: Dict[datetime, Counter] = defaultdict(Counter)       # per bucket, per model: cost and tokens
    m_tok: Dict[datetime, Counter] = defaultdict(Counter)
    tids = {t.id for t in turns}
    # a turn's usage is its model calls' (ingest.refresh_turn): split by their model; a turn without one by its own
    chat_turns = {s.turn_id for s in spans if s.kind == "chat" and s.turn_id in tids}
    for t in turns:
        k = _floor(t.started_at, unit)
        b = pts.get(k)
        if b is None:
            continue
        u = use.get(t.source_id, ())
        b["traces"] += 1
        b["errors"] += t.status == "error"
        if "cost" not in u:
            b["cost_usd"] += t.cost_usd or 0
            if t.id not in chat_turns:
                m_cost[k][t.model or UNKNOWN_MODEL] += t.cost_usd or 0
        if "tokens" not in u:
            b["tokens_in"] += t.tokens_in or 0
            b["tokens_out"] += t.tokens_out or 0
            if t.id not in chat_turns:
                m_tok[k][t.model or UNKNOWN_MODEL] += (t.tokens_in or 0) + (t.tokens_out or 0)
        name = source_label(srcs[t.source_id]) if t.source_id in srcs else "unknown"
        by_service[k][name] += 1
        if t.status == "error":
            errs_service[k][name] += 1
    for s in spans:
        k = _floor(s.started_at, unit)
        b = pts.get(k)
        if b is None:
            continue
        b[s.kind if s.kind in ("invoke_agent", "chat", "execute_tool") else "other"] += 1
        if s.turn_id in chat_turns and s.kind == "chat":
            u = use.get(s.source_id, ())
            if "cost" not in u:
                m_cost[k][s.model or UNKNOWN_MODEL] += s.cost_usd or 0
            if "tokens" not in u:
                m_tok[k][s.model or UNKNOWN_MODEL] += (s.tokens_in or 0) + (s.tokens_out or 0)
    for r in gw:
        k = _floor(r.created_at, unit)
        b = pts.get(k)
        if b is None:
            continue
        b["traces"] += 1
        b["errors"] += gw_error(r)
        b["cost_usd"] += r.cost_usd or 0
        b["tokens_in"] += r.tokens_in or 0
        b["tokens_out"] += r.tokens_out or 0
        b["chat"] += 1
        m = r.upstream_model or r.model or UNKNOWN_MODEL
        m_cost[k][m] += r.cost_usd or 0
        m_tok[k][m] += (r.tokens_in or 0) + (r.tokens_out or 0)
        by_service[k][GATEWAY] += 1
        if gw_error(r):
            errs_service[k][GATEWAY] += 1
    if use:     # tokens / cost of sources that carry them only as metrics
        M = AiObsMetricPoint
        for sid, name, kind, model, ts, v in (db.query(M.source_id, M.name, M.kind, M.model, M.ts, M.value)
                                              .filter(M.tenant_id == tid, M.source_id.in_(list(use)), M.ts >= since, M.ts < until)
                                              .order_by(M.ts.desc()).limit(ROW_CAP).all()):
            k = _floor(ts, unit)
            b = pts.get(k)
            if b is None:
                continue
            kd = (kind or "").lower()
            if any(name.endswith(x) for x in _COST) and "cost" in use[sid]:
                b["cost_usd"] += v or 0
                m_cost[k][model or UNKNOWN_MODEL] += v or 0
            elif any(name.endswith(x) for x in _TOKENS) and kd in ("input", "output") and "tokens" in use[sid]:
                b["tokens_in" if kd == "input" else "tokens_out"] += int(v or 0)
                m_tok[k][model or UNKNOWN_MODEL] += int(v or 0)
    services = [n for n, _ in sum((c for c in by_service.values()), Counter()).most_common(6)]
    return {"points": [{**p, "cost_usd": round(p["cost_usd"], 6)} for p in pts.values()], "services": services,
            "requests_by_service": [{"t": iso(t), **{n: by_service[t].get(n, 0) for n in services}} for t in steps],
            "errors_by_service": [{"t": iso(t), **{n: errs_service[t].get(n, 0) for n in services}} for t in steps],
            **_model_series(steps, m_cost, m_tok)}


def _model_series(steps: List[datetime], m_cost: Dict[datetime, Counter], m_tok: Dict[datetime, Counter]) -> Dict[str, Any]:
    """Cost and tokens per bucket split by model: the TOP_MODELS biggest (by tokens, then cost) and "Other"."""
    tok, cost = Counter(), Counter()
    for c in m_tok.values():
        tok.update(c)
    for c in m_cost.values():
        cost.update(c)
    ranked = sorted((m for m in set(tok) | set(cost) if tok[m] or cost[m]), key=lambda m: (-tok[m], -cost[m], m))
    top = ranked[:TOP_MODELS]
    models = top + ([OTHER] if len(ranked) > TOP_MODELS else [])

    def series(by: Dict[datetime, Counter], digits: Optional[int]) -> List[Dict[str, Any]]:
        out = []
        for t in steps:
            c = by.get(t, Counter())
            row = {m: c.get(m, 0) for m in top}
            if len(models) > len(top):
                row[OTHER] = sum(v for m, v in c.items() if m not in top)
            out.append({"t": iso(t), **({m: round(v, digits) for m, v in row.items()} if digits else row)})
        return out
    return {"models": models, "cost_by_model": series(m_cost, 6), "tokens_by_model": series(m_tok, None)}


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


def _by_model(spans, gw, use, db, tid, since, until) -> List[Dict[str, Any]]:
    by: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"spans": 0, "tokens_in": 0, "tokens_out": 0, "cache_read": 0,
                                                         "cache_write": 0, "cost_usd": 0.0, "errors": 0, "unpriced": 0})
    for s in spans:
        if s.kind == "chat" and s.model:
            d = by[s.model]
            d["spans"] += 1
            d["tokens_in"] += s.tokens_in or 0
            d["tokens_out"] += s.tokens_out or 0
            d["cache_read"] += s.cache_read or 0
            d["cache_write"] += s.cache_write or 0
            d["cost_usd"] += s.cost_usd or 0
            d["errors"] += s.status == "error"
            d["unpriced"] += s.cost_usd is None and bool(s.tokens_in or s.tokens_out)   # calls with no list price
    for r in gw:
        m = r.upstream_model or r.model
        if m:
            d = by[m]
            d["spans"] += 1
            d["tokens_in"] += r.tokens_in or 0
            d["tokens_out"] += r.tokens_out or 0
            d["cost_usd"] += r.cost_usd or 0
            d["errors"] += gw_error(r)
    if use:
        M = AiObsMetricPoint
        for sid, name, kind, model, v in (db.query(M.source_id, M.name, M.kind, M.model, func.sum(M.value))
                                          .filter(M.tenant_id == tid, M.source_id.in_(list(use)), M.ts >= since,
                                                  M.ts < until, M.model.isnot(None))
                                          .group_by(M.source_id, M.name, M.kind, M.model).all()):
            k = (kind or "").lower()
            if any(name.endswith(x) for x in _COST) and "cost" in use[sid]:
                by[model]["cost_usd"] += float(v or 0)
            elif any(name.endswith(x) for x in _TOKENS) and k in ("input", "output") and "tokens" in use[sid]:
                by[model]["tokens_in" if k == "input" else "tokens_out"] += int(v or 0)
    rows = [{"model": m, **d, "cost_usd": round(d["cost_usd"], 6)} for m, d in by.items()]
    return sorted(rows, key=lambda r: -(r["tokens_in"] + r["tokens_out"] + r["spans"]))[:12]


def _by_source(sums, gw, eff, srcs) -> List[Dict[str, Any]]:
    rows = []
    for sid in set(sums) | set(eff):
        s, d = srcs.get(sid), sums.get(sid) or {"turns": 0, "errors": 0}
        c, tk = eff.get(sid, (0.0, 0))
        rows.append({"source_id": sid, "label": source_label(s) if s else "unknown", "host_name": s.host_name if s else None,
                     "ai_item_ref": s.ai_item_ref if s else None, "host_asset_id": s.host_asset_id if s else None,
                     "traces": d["turns"], "errors": d["errors"], "cost_usd": c, "tokens": tk})
    if gw:
        rows.append({"source_id": None, "label": GATEWAY, "host_name": None, "ai_item_ref": None, "host_asset_id": None,
                     "traces": len(gw), "errors": sum(1 for r in gw if gw_error(r)),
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
         "hint": "Send host.name (or host.ip) as a resource attribute. A host found that way is only suggested: confirm it "
                 "under Administration → AI guardrails → PC usage rules, or list it in the ingest key's Allowed hosts to link automatically."},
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


def _first_prompt_lengths(db: Session, tid: int, session_ids: List[int]) -> Dict[int, int]:
    """{session id: the prompt length (characters) of its first turn that reported one}: metadata, never the text."""
    T = AiObsTurn
    out: Dict[int, int] = {}
    for sid, n in (db.query(T.session_id, T.prompt_length)
                   .filter(T.tenant_id == tid, T.session_id.in_(session_ids or [-1]), T.prompt_length.isnot(None))
                   .order_by(T.started_at.asc(), T.id.asc()).all()):
        out.setdefault(sid, n)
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
            # who: the account's salted hash (telemetry), else the PC user whose files hold it (agent / agentless)
            "ai_item_ref": src.ai_item_ref if src else None, "user": s.user_hash or s.user_name,
            "user_kind": "hash" if s.user_hash else "pc_user" if s.user_name else None, "session_key": s.session_key,
            "catalogue_key": src.catalogue_key if src else None,
            "turns": s.turns, "errors": s.errors, "failed_steps": s.failed_steps or 0, "duration_ms": s.duration_ms, "tokens_in": tin, "tokens_out": tout,
            "cost_usd": cost, "from_metrics": from_metrics, "status": "error" if s.errors else "ok",
            "rule_hits": s.rule_hits, "started_at": iso(s.started_at), "last_activity": iso(s.last_at),
            "first_message": None, "prompt_length": None, "content_deleted": bool(s.content_deleted_at),
            "host_user": s.user_name, "file_path": s.file_path, "project": s.project, "app_version": s.app_version,
            "origin": s.origin, "git_branch": s.git_branch, "activity": s.activity, "title": s.title}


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
                           "first_message": None, "prompt_length": None, "content_deleted": False, "app_tag": r.app_tag}
        d["turns"] += 1
        d["errors"] += gw_error(r)
        d["duration_ms"] += r.latency_ms or 0
        d["tokens_in"] += r.tokens_in or 0
        d["tokens_out"] += r.tokens_out or 0
        d["cost_usd"] = round(d["cost_usd"] + (r.cost_usd or 0), 6)
        d["started_at"] = min(d["started_at"], iso(r.created_at))
        d["last_activity"] = max(d["last_activity"], iso(r.created_at))
        d["status"] = "error" if d["errors"] else "ok"
    return list(by.values())


_SQL_SORTS = {"last_activity": AiObsSession.last_at, "cost": func.coalesce(AiObsSession.cost_usd, 0.0),
              "tokens": func.coalesce(AiObsSession.tokens_in, 0) + func.coalesce(AiObsSession.tokens_out, 0),
              "turns": AiObsSession.turns, "duration": AiObsSession.duration_ms, "errors": AiObsSession.errors}
_SORTS = {"last_activity": lambda r: r["last_activity"] or "", "cost": lambda r: r["cost_usd"] or 0,
          "tokens": lambda r: (r["tokens_in"] or 0) + (r["tokens_out"] or 0), "turns": lambda r: r["turns"],
          "duration": lambda r: r["duration_ms"] or 0, "errors": lambda r: r["errors"]}


def sessions_list(db: Session, tid: int, *, rng: str, q: Optional[str], source_id: Optional[int], status: Optional[str],
                  include_gateway: bool, page: int, page_size: int, sort: str, with_text: bool,
                  stream: Optional[str] = None, agent: Optional[str] = None, host_id: Optional[int] = None,
                  since_at: Optional[datetime] = None, until_at: Optional[datetime] = None,
                  app: Optional[str] = None, model: Optional[str] = None) -> Dict[str, Any]:
    """since_at / until_at (custom dates) override the range: sessions active at some point between them."""
    since, until, _ = window(rng)
    since, until = since_at or since, until_at or until
    S = AiObsSession
    # rows that are not a chat of their own (a copy filed under its chat, an app's own job) and rows with no turn at all
    # (a file of only titles / settings) are not listed
    qry = db.query(S).filter(S.tenant_id == tid, S.last_at >= since, S.merged_into.is_(None),
                             exists().where(AiObsTurn.session_id == S.id))
    if until_at is not None:
        qry = qry.filter(S.started_at <= until_at)
    sids = scope_ids(db, tid, source_id, stream, host_id, app, model)
    if sids is not None:
        qry = qry.filter(S.source_id.in_(sids or [-1]))
    if agent:   # sessions in which the sub-agent ran a step in the window
        qry = qry.filter(S.id.in_(_scoped(db.query(AiObsTurn.session_id).filter(AiObsTurn.tenant_id == tid),
                                          tid, since, None, agent)))
    if status == "error":
        qry = qry.filter(S.errors > 0)
    elif status == "ok":
        qry = qry.filter(S.errors == 0)
    srcs = {s.id: s for s in sources(db, tid)}
    needle = (q or "").strip().lower()
    if needle:
        hit_src = [sid for sid, s in srcs.items() if needle in " ".join(filter(None, (s.service_name, s.host_name, s.agent_name))).lower()]
        conds = [S.user_hash == needle, func.lower(S.user_name) == needle, S.session_key.ilike(f"%{needle[:100]}%"), S.source_id.in_(hit_src or [-1])]
        if with_text:
            P, T = AiObsPayload, AiObsTurn
            like = "%" + needle[:200].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            conds.append(S.id.in_(db.query(T.session_id).join(P, P.turn_id == T.id)
                                  .filter(P.tenant_id == tid, P.role == "prompt", func.lower(P.text).like(like, escape="\\"))))
        qry = qry.filter(or_(*conds))
    key = sort.lstrip("-") if sort.lstrip("-") in _SQL_SORTS else "last_activity"
    desc = sort.startswith("-")
    col = _SQL_SORTS[key]
    total = qry.order_by(None).count()
    ordered = qry.order_by(col.desc() if desc else col.asc(), S.id.desc() if desc else S.id.asc())
    gw: List[Dict[str, Any]] = []
    if include_gateway and sids is None and not agent:
        gw = _gw_sessions(_gw_rows(db, tid, since, until))
        if needle:
            gw = [g for g in gw if needle in (g["source"] or "").lower() or needle == (g["user"] or "") or needle in (g.get("app_tag") or "").lower()]
        if status:
            gw = [g for g in gw if g["status"] == status]
    # the page's telemetry rows come from SQL; with gateway sessions, the top page*size of each list are merged
    rows = (ordered.limit(min(page * page_size, MAX_MERGE)).all() if gw
            else ordered.offset((page - 1) * page_size).limit(page_size).all())
    mets = _metric_sums(db, tid, since, None, {r.source_id for r in rows}, by_session=True) if rows else {}
    out = [session_row(s, srcs.get(s.source_id), mets.get((s.source_id, s.session_key))) for s in rows]
    if gw:
        out += gw
        out.sort(key=_SORTS[key], reverse=desc)
        page_rows = out[(page - 1) * page_size: page * page_size]
    else:
        page_rows = out
    total += len(gw)
    lengths = _first_prompt_lengths(db, tid, [int(r["id"]) for r in page_rows if r["kind"] == "telemetry"])
    for r in page_rows:
        if r["kind"] == "telemetry":
            r["prompt_length"] = lengths.get(int(r["id"]))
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
            "errors": t.errors, "failed_steps": t.failed_steps or 0, "rule_hits": t.rule_hits, "has_content": bool(t.has_content),
            "prompt_length": t.prompt_length, "first_token_ms": t.first_token_ms, "by_person": t.by_person is not False,
            "review_status": t.review_status, "review": t.review, "evaluation": t.evaluation}


def _hotspots(turns: List[Dict[str, Any]], tools: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    return {"tools": sorted(({"tool": k, **v} for k, v in tools.items()), key=lambda r: -r["calls"])[:10],
            "cost": sorted((t for t in turns if t["cost_usd"]), key=lambda t: -t["cost_usd"])[:5],
            "slowest": sorted(turns, key=lambda t: -(t["duration_ms"] or 0))[:5]}


def _cards(turns: List[Dict[str, Any]], s_cost, tin, tout, cache_read, cache_write) -> Dict[str, Any]:
    n = len(turns)
    durs = [t["duration_ms"] or 0 for t in turns]
    base = tin + cache_read
    return {"turns": sum(1 for t in turns if t.get("by_person", True)), "errors": sum(1 for t in turns if t["status"] == "error"),
            "error_rate": round(sum(1 for t in turns if t["status"] == "error") / n, 4) if n else 0.0,
            "failed_steps": sum(t.get("failed_steps") or 0 for t in turns),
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
    hits = (db.query(AiObsRuleHit).filter(AiObsRuleHit.tenant_id == tid, AiObsRuleHit.session_id == s.id,
                                          AiObsRuleHit.superseded.is_(False))
            .order_by(AiObsRuleHit.created_at).all())
    return {"session": row, "source": source_view(src, host) if src else None, "cards": cards,
            "ribbon": [{"turn_id": t["id"], "idx": t["idx"], "cost_usd": t["cost_usd"], "duration_ms": t["duration_ms"],
                        "tokens": (t["tokens_in"] or 0) + (t["tokens_out"] or 0), "status": t["status"]} for t in turns],
            "turns": turns, "hotspots": _hotspots(turns, tools), "rule_hits": [hit_view(h) for h in hits],
            "rule_hit_groups": hit_groups(hits, {t["id"]: t["idx"] for t in turns}),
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
                      "cache_write": 0, "cost_usd": r.cost_usd, "status": "error" if gw_error(r) else "ok",
                      "errors": int(gw_error(r)), "rule_hits": 0, "has_content": False, "prompt_length": None,
                      "review_status": None,
                      "review": None, "evaluation": None,
                      "steps": [{"span_id": str(r.id), "parent_span_id": None, "kind": "chat", "name": f"chat {m or ''}".strip(),
                                 "offset_ms": 0, "duration_ms": r.latency_ms or 0, "model": m, "provider": r.provider,
                                 "agent_name": None, "tool_name": None, "tokens_in": r.tokens_in, "tokens_out": r.tokens_out,
                                 "cache_read": None, "cache_write": None, "cost_usd": r.cost_usd, "cost_source": "gateway",
                                 "status": "error" if gw_error(r) else "ok", "error_type": r.error_class}]})
    cards = _cards(turns, row["cost_usd"], row["tokens_in"], row["tokens_out"], 0, 0)
    return {"session": row, "source": None, "cards": cards,
            "ribbon": [{"turn_id": t["id"], "idx": t["idx"], "cost_usd": t["cost_usd"], "duration_ms": t["duration_ms"],
                        "tokens": t["tokens_in"] + t["tokens_out"], "status": t["status"]} for t in turns],
            "turns": turns, "hotspots": _hotspots(turns, {}), "rule_hits": [], "can_read_content": False}


_SEV = {"critical": 4, "high": 3, "medium": 2, "low": 1}


def hit_groups(hits: List[AiObsRuleHit], idx: Dict[int, int]) -> List[Dict[str, Any]]:
    """Rule hits summed per rule and severity: how many, on which prompts, and the findings they raised."""
    by: Dict[tuple, Dict[str, Any]] = {}
    for h in hits:
        g = by.setdefault((h.rule, h.severity), {"rule": h.rule, "severity": h.severity, "count": 0, "turns": [],
                                                 "findings": [], "first_at": iso(h.created_at), "detail": h.detail})
        g["count"] += 1
        if h.turn_id in idx and idx[h.turn_id] not in g["turns"]:
            g["turns"].append(idx[h.turn_id])
        if h.vuln_id and h.vuln_id not in g["findings"]:
            g["findings"].append(h.vuln_id)
    for g in by.values():
        g["turns"].sort()
    return sorted(by.values(), key=lambda g: (-_SEV.get((g["severity"] or "").lower(), 0), -g["count"]))


def hit_view(h: AiObsRuleHit) -> Dict[str, Any]:
    return {"id": h.id, "rule": h.rule, "severity": h.severity, "source_id": h.source_id, "session_id": h.session_id,
            "turn_id": h.turn_id, "span_id": h.span_id, "host_asset_id": h.host_asset_id, "ai_item_ref": h.ai_item_ref,
            "subject": h.subject, "detail": h.detail, "vuln_id": h.vuln_id, "created_at": iso(h.created_at)}


# ─── Agent graph and behaviour ───────────────────────────────────────────────

def _spans_with_turns(db: Session, tid: int, since: datetime, until: datetime, sids: Optional[List[int]],
                      agent: Optional[str]):
    S, T = AiObsSpan, AiObsTurn
    q = (db.query(S.turn_id, S.span_id, S.parent_span_id, S.kind, S.name, S.model, S.tool_name, S.agent_name, S.status,
                  S.error_type, S.duration_ms, S.started_at, S.tokens_in, S.tokens_out, T.source_id)
         .join(T, T.id == S.turn_id).filter(T.tenant_id == tid, T.started_at >= since, T.started_at < until))
    q = _scoped(q, tid, since, sids, agent)
    by: Dict[int, list] = defaultdict(list)
    for r in q.order_by(S.turn_id, S.started_at, S.id).limit(ROW_CAP).all():
        by[r.turn_id].append(r)
    return by


def _owner(r, idx: Dict[str, Any], root: str, alias: Optional[str] = None) -> str:
    """The agent that ran a step: the nearest invoke_agent ancestor with a name, else the source. An agent named
    like its source's service (`alias`: claude-code in claude-code) IS the source, not a sub-agent of it."""
    seen, p = set(), r.parent_span_id
    while p and p in idx and p not in seen:
        seen.add(p)
        a = idx[p]
        if a.kind == "invoke_agent" and a.agent_name:
            return root if a.agent_name == alias else f"agent:{a.agent_name}"
        p = a.parent_span_id
    return root


def graph(db: Session, tid: int, rng: str, source_id: Optional[int] = None, include_gateway: bool = True,
          stream: Optional[str] = None, agent: Optional[str] = None, host_id: Optional[int] = None,
          app: Optional[str] = None, model: Optional[str] = None) -> Dict[str, Any]:
    since, until, _ = window(rng)
    sids = scope_ids(db, tid, source_id, stream, host_id, app, model)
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
    for turn_spans in _spans_with_turns(db, tid, since, until, sids, agent).values():
        sid = turn_spans[0].source_id
        s = srcs.get(sid)
        root = node(f"source:{sid}", "agent", source_label(s) if s else "unknown", source_id=sid,
                    ai_item_ref=s.ai_item_ref if s else None, host_asset_id=s.host_asset_id if s else None,
                    host_name=s.host_name if s else None)
        idx = {r.span_id: r for r in turn_spans}
        started: set = set()
        for r in turn_spans:
            owner = _owner(r, idx, root, s.service_name if s else None)
            if owner == root and r.agent_name and r.kind != "invoke_agent" and not (s and r.agent_name == s.service_name):
                owner = f"agent:{r.agent_name}"     # a sub-agent's step without an invoke_agent span (session files)
                if owner not in started:
                    started.add(owner)
                    edge(root, node(owner, "subagent", r.agent_name), False, 0)
            err = r.status == "error"
            if (r.kind == "invoke_agent" and r.agent_name and f"agent:{r.agent_name}" != owner
                    and not (owner == root and s and r.agent_name == s.service_name)):
                edge(owner, node(f"agent:{r.agent_name}", "subagent", r.agent_name), err, r.duration_ms)
            elif r.kind == "chat" and r.model:
                edge(owner, node(f"model:{r.model}", "model", r.model), err, r.duration_ms, (r.tokens_in or 0) + (r.tokens_out or 0))
            elif r.kind == "execute_tool":
                t = r.tool_name or r.name
                edge(owner, node(f"tool:{t}", "tool", t), err, r.duration_ms)
    if include_gateway and sids is None and not agent:
        for r in _gw_rows(db, tid, since, until):
            k = node(f"gwkey:{r.key_id}", "agent", f"{GATEWAY}: {r.key_name or 'key'}", gateway=True)
            m = r.upstream_model or r.model
            if m:
                edge(k, node(f"model:{m}", "model", m), gw_error(r), r.latency_ms or 0, (r.tokens_in or 0) + (r.tokens_out or 0))
    return {"range": rng, "nodes": list(nodes.values()), "edges": sorted(edges.values(), key=lambda e: -e["count"])}


def behaviour(db: Session, tid: int, rng: str, source_id: Optional[int] = None, stream: Optional[str] = None,
              agent: Optional[str] = None, host_id: Optional[int] = None, app: Optional[str] = None,
              model: Optional[str] = None) -> Dict[str, Any]:
    since, until, _ = window(rng)
    srcs = {s.id: s for s in sources(db, tid)}
    agents: Dict[str, Dict[str, Any]] = {}
    sids = scope_ids(db, tid, source_id, stream, host_id, app, model)
    for turn_id, spans in _spans_with_turns(db, tid, since, until, sids, agent).items():
        sid = spans[0].source_id
        s = srcs.get(sid)
        root = f"source:{sid}"
        idx = {r.span_id: r for r in spans}
        seq: Dict[str, List[Any]] = defaultdict(list)
        for r in spans:
            seq[_owner(r, idx, root, s.service_name if s else None)].append(r)
        for owner, rs in seq.items():
            label = owner.split(":", 1)[1] if owner.startswith("agent:") else (source_label(s) if s else "unknown")
            a = agents.setdefault(owner, {"id": owner, "label": label, "source_id": sid, "turns": 0, "tool_calls": 0,
                                          "kind": "subagent" if owner.startswith("agent:") else "agent",
                                          "tool_errors": 0, "model_calls": 0, "loops": 0, "loop_turns": [],
                                          "loop_turn_count": 0,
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
            a["loop_turn_count"] += looped           # the true count; loop_turns lists the first LOOP_TURNS_SHOWN
            if looped and len(a["loop_turns"]) < LOOP_TURNS_SHOWN:
                a["loop_turns"].append(turn_id)
            for r in rs:
                if r.status == "error":
                    a["failures"][f"{r.tool_name or r.model or r.name} · {r.error_type or 'error'}"] += 1
                    a["tool_errors"] += r.kind == "execute_tool"
    out = []
    for a in agents.values():
        if agent and a["id"] != f"agent:{agent}":
            continue                             # a sub-agent filter shows that sub-agent only
        total = sum(a["tools"].values())
        out.append({**{k: v for k, v in a.items() if k not in ("tools", "failures")},
                    "avg_tools_per_turn": round(a["tool_calls"] / a["turns"], 2) if a["turns"] else 0,
                    "tool_error_rate": round(a["tool_errors"] / a["tool_calls"], 4) if a["tool_calls"] else 0.0,
                    "tool_preferences": [{"tool": t, "calls": n, "share": round(n / total, 4)} for t, n in a["tools"].most_common(10)],
                    "failure_patterns": [{"pattern": p, "count": n} for p, n in a["failures"].most_common(10)]})
    return {"range": rng, "agents": sorted(out, key=lambda a: -a["turns"])}


# ─── Discovery: unhealthy turns ──────────────────────────────────────────────

def discovery(db: Session, tid: int, rng: str, source_id: Optional[int] = None, limit: int = 200,
              kind: Optional[str] = None, host_id: Optional[int] = None) -> Dict[str, Any]:
    """Turns with a reason to look (kind: only those with that reason)."""
    since, until, _ = window(rng)
    T = AiObsTurn
    q = db.query(T).filter(T.tenant_id == tid, T.started_at >= since, T.started_at < until)
    sids = scope_ids(db, tid, source_id, None, host_id)
    if sids is not None:
        q = q.filter(T.source_id.in_(sids or [-1]))
    rows = q.order_by(T.started_at.desc()).limit(ROW_CAP).all()
    slow = max(pct([t.duration_ms for t in rows], 0.95) or 0, 30_000)
    costs = [t.cost_usd for t in rows if t.cost_usd]
    pricey = max(pct(costs, 0.95) or 0, 0.05) if costs else None
    srcs = {s.id: s for s in sources(db, tid)}
    out = []
    for t in rows:
        why = []
        if t.status == "error":
            why.append({"kind": "error", "label": f"{t.errors} failed answer(s)"})
        if t.duration_ms >= slow:
            why.append({"kind": "slow", "label": f"slower than {slow // 1000} s"})
        if pricey is not None and (t.cost_usd or 0) >= pricey:
            why.append({"kind": "expensive", "label": f"cost ≥ ${pricey:,.2f}"})
        if t.rule_hits:
            why.append({"kind": "rule", "label": f"{t.rule_hits} rule hit(s)"})
        if t.evaluation and t.evaluation.get("passed") is False:
            why.append({"kind": "evaluation", "label": "failed its online evaluation"})
        if why and (kind is None or any(w["kind"] == kind for w in why)):
            s = srcs.get(t.source_id)
            out.append({**turn_view(t, 0), "session_id": t.session_id, "source": source_label(s) if s else None,
                        "source_id": t.source_id, "reasons": why})
    return {"range": rng, "kind": kind, "thresholds": {"slow_ms": slow, "expensive_usd": pricey}, "total": len(out),
            "rows": out[:limit]}


# ─── Quality: online evaluation scores over time ─────────────────────────────

def quality(db: Session, tid: int, rng: str, job_id: Optional[int] = None) -> Dict[str, Any]:
    """Per bucket of the turns' start time: each scorer's mean score (0-1) and the turns that failed their online
    evaluation, from the turns' stored evaluations (scheduled jobs and "Evaluate session" alike)."""
    from grc.modules.ai_evaluations.service import all_scorers
    from .models import AiObsEvalJob
    since, until, unit = window(rng)
    T = AiObsTurn
    rows = (db.query(T.started_at, T.evaluation).filter(T.tenant_id == tid, T.started_at >= since, T.started_at < until,
                                                        T.evaluation.isnot(None))
            .order_by(T.started_at.desc()).limit(ROW_CAP).all())
    buckets = {b: {"scored": 0, "passed": 0, "failed": 0, "sums": defaultdict(float), "counts": Counter()}
               for b in _steps(since, until, unit)}
    seen: Counter = Counter()
    for started, ev in rows:
        if not ev or (job_id and ev.get("job_id") != job_id):
            continue
        b = buckets.get(_floor(started, unit))
        if b is None:
            continue
        b["scored"] += 1
        b["passed"] += ev.get("passed") is True
        b["failed"] += ev.get("passed") is False
        for k, m in (ev.get("metrics") or {}).items():
            if (m or {}).get("status") == "scored" and m.get("score") is not None:
                b["sums"][k] += m["score"]
                b["counts"][k] += 1
                seen[k] += 1
    names = {s["key"]: s["name"] for s in all_scorers(db, tid)}
    points = [{"t": iso(t), "scored": b["scored"], "passed": b["passed"], "failed": b["failed"],
               **{k: round(b["sums"][k] / n, 4) for k, n in b["counts"].items()}} for t, b in buckets.items()]
    scored, failed = sum(p["scored"] for p in points), sum(p["failed"] for p in points)
    passed = sum(p["passed"] for p in points)
    jobs = db.query(AiObsEvalJob.id, AiObsEvalJob.name).filter(AiObsEvalJob.tenant_id == tid).order_by(AiObsEvalJob.name)
    return {"range": rng, "bucket": unit, "job_id": job_id, "points": points,
            "scorers": [{"key": k, "name": names.get(k, k), "scored": n} for k, n in seen.most_common()],
            "jobs": [{"id": i, "name": n} for i, n in jobs],
            "totals": {"scored": scored, "passed": passed, "failed": failed,
                       "pass_rate": round(passed / (passed + failed), 4) if passed + failed else None}}
