"""Database health data API: metric time series, query analytics, saved plans + comparison,
a Grafana JSON API data source and a read-only MCP endpoint.

Auth is the same as router.py: every route needs assets:asset_inventory:view in the tenant, and saving a
plan (contacts the target) needs compliance:discover:execute. Grafana / MCP clients authenticate like any
CAIVA client: `Authorization: Bearer <token>` of a CAIVA user (use a dedicated read-only service user)
plus the `X-Tenant-Slug` header (or the tenant subdomain).
"""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from grc.models import GRCUser, get_db
from grc.routers.auth_router import get_user_tenants, require_auth, require_tenant_permission

from . import mcp_server, metrics, service

router = APIRouter(prefix="/db-health", tags=["Database Health"],
                   dependencies=[Depends(require_tenant_permission("assets:asset_inventory:view"))])
_require_execute = require_tenant_permission("compliance:discover:execute")
RAW_LIMIT = 200_000            # bytes of plan "raw" kept with a saved plan
CHANGE_PCT = 20.0              # cost change that counts as regressed / improved


def _tids(db: Session, user: GRCUser) -> List[int]:
    return get_user_tenants(user, db)


def _connection(db: Session, tids: List[int], connection_id: int):
    try:
        return mcp_server._connection(db, tids, connection_id)
    except mcp_server.ToolError:
        raise HTTPException(404, "Database connection not found")


def _window(range_: str):
    try:
        return metrics.window(range_)
    except ValueError as exc:
        raise HTTPException(422, str(exc))


# ── metrics + query analytics ─────────────────────────────────────────────────

@router.get("/connections/{connection_id}/metrics")
def connection_metrics(connection_id: int, key: str, range: str = Query("24h"),  # noqa: A002 - API name
                       db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    c = _connection(db, _tids(db, current_user), connection_id)
    since, until = _window(range)
    return {"key": key, "points": [{"t": metrics._iso(t), "v": round(v, 4)}
                                   for t, v in metrics.series(db, c.id, key, since, until)]}


@router.get("/connections/{connection_id}/queries")
def connection_queries(connection_id: int, range: str = Query("24h"), limit: int = Query(20, ge=1, le=100),  # noqa: A002
                       order: str = Query("time"), start: Optional[datetime] = None, end: Optional[datetime] = None,
                       db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """order=time|io|reads; items carry io_ms / reads window deltas (None when the engine has none).
    start / end (UTC) pick an exact window instead of `range` (chart drill-down), at most 7 days."""
    c = _connection(db, _tids(db, current_user), connection_id)
    if start or end:
        if not (start and end):
            raise HTTPException(422, "start and end must both be given")
        since, until = (t if t.tzinfo is None else t.astimezone(timezone.utc).replace(tzinfo=None) for t in (start, end))
        if until <= since or (until - since).total_seconds() > 7 * 86400:
            raise HTTPException(422, "end must be after start, at most 7 days apart")
    else:
        since, until = _window(range)
    if order not in metrics.ORDERS:
        raise HTTPException(422, f"order must be one of {', '.join(metrics.ORDERS)}")
    return metrics.top_queries(db, c.id, since, until, limit=limit, order=order)


@router.get("/connections/{connection_id}/queries/{query_id}")
def connection_query(connection_id: int, query_id: str, range: str = Query("7d"),  # noqa: A002
                     db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    c = _connection(db, _tids(db, current_user), connection_id)
    since, until = _window(range)
    out = metrics.query_detail(db, c.id, query_id, since, until)
    if out is None:
        raise HTTPException(404, "No samples for this statement")
    return out


# ── saved plans ───────────────────────────────────────────────────────────────

class PlanSaveIn(BaseModel):
    label: str
    query_id: Optional[str] = None
    query: Optional[str] = None


def _plan_row(p, with_plan: bool = False) -> Dict[str, Any]:
    d = {"id": p.id, "connection_id": p.connection_id, "query_id": p.query_id, "label": p.label,
         "created_by": p.created_by, "created_at": metrics._iso(p.created_at),
         "engine": (p.plan or {}).get("engine"), "source": (p.plan or {}).get("source"),
         "total_cost": _total_cost(p.plan or {}), "nodes": len((p.plan or {}).get("nodes") or [])}
    if with_plan:
        d["plan"] = p.plan
    return d


@router.post("/connections/{connection_id}/plans", dependencies=[Depends(_require_execute)])
def save_plan(connection_id: int, body: PlanSaveIn, db: Session = Depends(get_db),
              current_user: GRCUser = Depends(require_auth)):
    """Get the estimated / cached plan (never executes the statement, see explain.py) and keep it."""
    from grc.models import DbHealthPlan
    from grc.modules.compliance_plugins.services.credentials import resolve_credentials_for_connection
    from . import explain
    c = _connection(db, _tids(db, current_user), connection_id)
    label = (body.label or "").strip()[:200]
    if not label:
        raise HTTPException(422, "Give the plan a label")
    try:
        plan = explain.plan_for(c, resolve_credentials_for_connection(c), body.query_id, body.query)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    except Exception as exc:  # noqa: BLE001 - target-side error, shown to the operator
        raise HTTPException(502, f"Could not get the plan: {str(exc).strip()[:300]}")
    # The raw plan carries literals (Filter: email = '...', ParameterCompiledValue): never stored.
    plan = {**plan, "raw": None, "raw_dropped": True}
    p = DbHealthPlan(tenant_id=c.tenant_id, connection_id=c.id, query_id=(body.query_id or None) and body.query_id[:100],
                     label=label, created_by=current_user.username, plan=json.loads(json.dumps(plan, default=str)))
    db.add(p)
    db.commit()
    return _plan_row(p, with_plan=True)


@router.get("/connections/{connection_id}/plans")
def list_plans(connection_id: int, query_id: Optional[str] = None, db: Session = Depends(get_db),
               current_user: GRCUser = Depends(require_auth)):
    from grc.models import DbHealthPlan as P
    c = _connection(db, _tids(db, current_user), connection_id)
    q = db.query(P).filter(P.connection_id == c.id, P.tenant_id == c.tenant_id)
    if query_id:
        q = q.filter(P.query_id == query_id)
    return {"items": [_plan_row(p) for p in q.order_by(P.id.desc()).limit(200).all()]}


def _total_cost(plan: Dict[str, Any]) -> Optional[float]:
    costs = [float(n["cost"]) for n in plan.get("nodes") or [] if isinstance(n.get("cost"), (int, float))]
    return max(costs) if costs else None          # root / subtree costs are cumulative


def _paths(plan: Dict[str, Any]) -> Dict[tuple, Dict[str, Any]]:
    """Node key = (op, object) path from the root; repeated identical paths get an occurrence number."""
    nodes = {n["id"]: n for n in plan.get("nodes") or []}
    seen: Counter = Counter()
    out = {}
    for n in plan.get("nodes") or []:
        path, cur = [], n
        while cur is not None:
            path.append((cur.get("op"), cur.get("object")))
            cur = nodes.get(cur.get("parent"))
        p = tuple(reversed(path))
        seen[p] += 1
        out[(p, seen[p])] = n
    return out


def compare_plans(a: Dict[str, Any], b: Dict[str, Any]) -> Dict[str, Any]:
    """What changed from plan a to plan b."""
    pa, pb = _paths(a), _paths(b)

    def label(k):
        return " > ".join(f"{op}" + (f" [{obj}]" if obj else "") for op, obj in k[0])

    def d(x, y):
        return round(y - x, 2) if isinstance(x, (int, float)) and isinstance(y, (int, float)) else None

    matched = [{"path": label(k), "op": pb[k]["op"], "object": pb[k]["object"],
                "cost_a": pa[k].get("cost"), "cost_b": pb[k].get("cost"), "cost_delta": d(pa[k].get("cost"), pb[k].get("cost")),
                "rows_a": pa[k].get("rows"), "rows_b": pb[k].get("rows"), "rows_delta": d(pa[k].get("rows"), pb[k].get("rows"))}
               for k in pb if k in pa]
    only = lambda x, y: [{"path": label(k), "op": x[k]["op"], "object": x[k]["object"], "cost": x[k].get("cost"),  # noqa: E731
                          "rows": x[k].get("rows")} for k in x if k not in y]
    ca, cb = _total_cost(a), _total_cost(b)
    pct = round((cb - ca) / ca * 100, 1) if ca and cb is not None else None
    verdict = "same" if pct is None or abs(pct) <= CHANGE_PCT else ("regressed" if pct > 0 else "improved")
    ia, ib = set(a.get("insights") or []), set(b.get("insights") or [])
    from .explain import summarize
    # Saved plans have no raw (dropped on save); plans saved before summaries existed get one from their nodes.
    sa = a.get("summary") or summarize([dict(n) for n in a.get("nodes") or []], a.get("engine"))
    sb = b.get("summary") or summarize([dict(n) for n in b.get("nodes") or []], b.get("engine"))

    def metric(name, key, lower_better=None):
        x, y = sa.get(key), sb.get(key)
        num = all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (x, y))
        ch = round((y - x) / x * 100, 1) if num and x else None
        better = None
        if num and lower_better is not None and x != y:
            better = ("b" if y < x else "a") if lower_better else ("b" if y > x else "a")
        return {"name": name, "a": x, "b": y, "change_pct": ch, "better": better}

    metrics_ = [metric("Estimated cost", "total_cost", True), metric("Estimated rows", "est_rows"),
                metric("Operators", "operators"), metric("Warnings", "warnings", True),
                metric("Scans", "scans", True), metric("Seeks", "seeks"),
                metric("Parallelism", "parallel"), metric("Top operator", "top_operator")]
    if sa.get("memory_grant_kb") is not None or sb.get("memory_grant_kb") is not None:
        metrics_.insert(4, metric("Memory grant KB", "memory_grant_kb", True))

    oa, ob = only(pa, pb), only(pb, pa)
    diffs: List[str] = []
    if pct is not None and verdict != "same":
        diffs.append(f"Estimated cost {'up' if pct > 0 else 'down'} {abs(pct):g}% ({verdict})")
    if oa or ob:
        diffs.append(f"Plan shape changed: {len(oa)} operator(s) only in A, {len(ob)} only in B")
        left = list(ob)                    # B operators not yet paired with a removed A operator on the same object
        for n in oa:
            m = next((x for x in left if n["object"] and x["object"] == n["object"]), None)
            if m:
                left.remove(m)
            diffs.append(f"{n['op']} on {n['object']} replaced by {m['op']}" if m
                         else f"Removed: {n['op']}" + (f" on {n['object']}" if n["object"] else ""))
        diffs += [f"Added: {n['op']}" + (f" on {n['object']}" if n["object"] else "") for n in left]
    else:
        diffs.append("Plan shape unchanged")
    diffs += [f"Warning added: {i}" for i in sorted(ib - ia)] + [f"Warning removed: {i}" for i in sorted(ia - ib)]
    if sa.get("parallel") != sb.get("parallel"):
        diffs.append("Plan went parallel" if sb.get("parallel") else "Plan is no longer parallel")
    if sa.get("top_operator") and sb.get("top_operator") and sa["top_operator"] != sb["top_operator"]:
        diffs.append(f"Most expensive operator changed: {sa['top_operator']} -> {sb['top_operator']}")
    return {"total_cost_a": ca, "total_cost_b": cb, "cost_change_pct": pct, "verdict": verdict,
            "matched": matched, "only_in_a": oa, "only_in_b": ob,
            "insights": {"added": sorted(ib - ia), "removed": sorted(ia - ib)},
            "metrics": metrics_, "differences": diffs}


@router.get("/plans/{a_id}/compare/{b_id}")
def compare(a_id: int, b_id: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    from grc.models import DbHealthPlan as P
    rows = {p.id: p for p in db.query(P).filter(P.id.in_([a_id, b_id]), P.tenant_id.in_(_tids(db, current_user))).all()}
    if a_id not in rows or b_id not in rows:
        raise HTTPException(404, "Plan not found")
    return {"a": _plan_row(rows[a_id]), "b": _plan_row(rows[b_id]), **compare_plans(rows[a_id].plan, rows[b_id].plan)}


# ── Grafana JSON API / SimpleJSON data source ─────────────────────────────────
# Data source URL: https://<caiva>/api/db-health/grafana (whatever prefix main.py mounts), with custom
# headers Authorization: Bearer <service user token> and X-Tenant-Slug: <tenant>.

def _gtime(s: Any, default: datetime) -> datetime:
    if not s:
        return default
    try:
        t = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(422, f"bad time {s!r}")
    return t.astimezone(timezone.utc).replace(tzinfo=None) if t.tzinfo else t


def _grange(body: Dict[str, Any]):
    r = body.get("range") or {}
    until = _gtime(r.get("to"), datetime.utcnow())
    since = _gtime(r.get("from"), until.replace(microsecond=0) - timedelta(hours=6))
    if since >= until:
        raise HTTPException(422, "range.from must be before range.to")
    return since, until


def _ms(t: datetime) -> int:
    return int(metrics._epoch(t) * 1000)


@router.get("/grafana")
@router.get("/grafana/")
def grafana_health():
    return {"status": "ok"}


@router.post("/grafana/search")
def grafana_search(body: Dict[str, Any] = Body(default={}), db: Session = Depends(get_db),
                   current_user: GRCUser = Depends(require_auth)):
    """Metric names "conn:<id>:<key>" for every check of every supported connection (from the catalogue)."""
    from grc.models import IntegrationConnection as C
    needle = str((body or {}).get("target") or "").lower()
    conns = db.query(C.id, C.integration_type).filter(C.tenant_id.in_(_tids(db, current_user)),
                                                      C.integration_type.in_(tuple(service.ENGINES))).order_by(C.id).all()
    names = [f"conn:{cid}:{k}" for cid, it in conns for k in service.ENGINES[it].CHECKS]
    return [n for n in names if needle in n.lower()]


@router.post("/grafana/query")
def grafana_query(body: Dict[str, Any] = Body(...), db: Session = Depends(get_db),
                  current_user: GRCUser = Depends(require_auth)):
    if not isinstance(body, dict):
        raise HTTPException(422, "body must be an object")
    since, until = _grange(body)
    try:
        n = max(1, min(int(body.get("maxDataPoints") or metrics.MAX_POINTS), metrics.MAX_POINTS))
    except (TypeError, ValueError):
        raise HTTPException(422, "maxDataPoints must be a number") from None
    tids = _tids(db, current_user)
    out = []
    for t in body.get("targets") or []:
        name = str((t or {}).get("target") or "")
        parts = name.split(":", 2)
        if len(parts) != 3 or parts[0] != "conn" or not parts[1].isdigit():
            continue
        c = mcp_server._connection_or_none(db, tids, int(parts[1]))
        if c is None:
            continue
        out.append({"target": name, "datapoints": [[round(v, 4), _ms(ts)]
                                                    for ts, v in metrics.series(db, c.id, parts[2], since, until, n)]})
    return out


@router.post("/grafana/annotations")
def grafana_annotations(body: Dict[str, Any] = Body(default={}), db: Session = Depends(get_db),
                        current_user: GRCUser = Depends(require_auth)):
    """Health status changes (run whose status differs from the connection's previous run).
    Optional annotation.query "conn:<id>" limits to one connection."""
    from sqlalchemy import func
    from grc.models import DbHealthRun as R, IntegrationConnection as C
    since, until = _grange(body or {})
    q = str(((body or {}).get("annotation") or {}).get("query") or "")
    prev = func.lag(R.status).over(partition_by=R.connection_id, order_by=(R.started_at, R.id))
    # ponytail: the previous run is looked up within one day before the range; a longer gap shows no change
    sub = (db.query(R.id, R.connection_id, R.status, R.started_at, prev.label("prev"))
           .filter(R.tenant_id.in_(_tids(db, current_user)), R.started_at <= until,
                   R.started_at >= since - timedelta(days=1)))
    if q.startswith("conn:") and q[5:].isdigit():
        sub = sub.filter(R.connection_id == int(q[5:]))
    sub = sub.subquery()
    rows = (db.query(sub, C.connection_name).outerjoin(C, C.id == sub.c.connection_id)
            .filter(sub.c.started_at >= since, sub.c.prev.isnot(None), sub.c.prev != sub.c.status)
            .order_by(sub.c.started_at).limit(1000).all())
    return [{"annotation": (body or {}).get("annotation"), "time": _ms(r.started_at), "title": f"{r.connection_name or r.connection_id}: {r.prev} -> {r.status}",
             "text": f"Health changed from {r.prev} to {r.status} (run {r.id})", "tags": ["caiva", "db-health", r.status],
             "connection_id": r.connection_id, "run_id": r.id} for r in rows]


# ── MCP ───────────────────────────────────────────────────────────────────────

@router.post("/mcp")
def mcp(body: Any = Body(...), db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """Read-only MCP server (JSON-RPC 2.0 over HTTP, see mcp_server.py). No batches (removed in 2025-06-18)."""
    r = mcp_server.handle(db, _tids(db, current_user), body)
    return r if r is not None else Response(status_code=202)
