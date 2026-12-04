"""DB & Device Health dashboards API: fleet overview, performance samples, alert history / rules, saved views.

Auth as router_data.py: every route needs assets:asset_inventory:view in the tenant; sampling (contacts the
target) and view changes need compliance:discover:execute. Raw perf counters, webhook URLs, email addresses
and user ids are never returned.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from grc.models import GRCUser, get_db
from grc.routers.auth_router import get_user_tenants, require_auth, require_tenant_permission

from . import perf, service
from .metrics import _iso

router = APIRouter(prefix="/db-health", tags=["Database Health"],
                   dependencies=[Depends(require_tenant_permission("assets:asset_inventory:view"))])
_require_execute = require_tenant_permission("compliance:discover:execute")

MAX_PANELS = 12
METRICS = ("cpu", "memory", "sessions", "waits", "io_mb", "io_latency", "blocking", "query_ms", "exec", "deadlocks", "cache")


def _tids(db: Session, user) -> List[int]:
    tids = get_user_tenants(user, db)
    if not tids:
        raise HTTPException(400, "Tenant context required")
    return tids


def _conns(db: Session, tids: List[int]):
    from grc.models import IntegrationConnection as C
    return db.query(C).filter(C.tenant_id.in_(tids), C.integration_type.in_(service.DB_ITYPES),
                              C.is_active.is_(True)).order_by(C.id).all()   # deleted / revoked logins: not monitored


def _connection(db: Session, tids: List[int], connection_id: int):
    from grc.models import IntegrationConnection as C
    c = db.query(C).filter(C.id == connection_id, C.tenant_id.in_(tids), C.integration_type.in_(service.DB_ITYPES)).first()
    if not c:
        raise HTTPException(404, "Database connection not found")
    return c


# ── fleet ─────────────────────────────────────────────────────────────────────

def _lvl(v: Optional[float], warn: float, crit: float) -> str:
    if v is None:
        return "none"
    return "crit" if v >= crit else ("warn" if v >= warn else "ok")


def _check_status(row: Optional[Dict[str, Any]]) -> str:
    return (row or {}).get("status") or "none"


def _offline(run) -> bool:
    return bool(run and (run.error or "").startswith("could not connect"))


def _tiles(run, p, ext: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    res = {r.get("key"): r for r in (run.results or [])} if run else {}
    g = (lambda f: getattr(p, f) if p is not None else None)
    e = ext or {}
    cpu = None if g("cpu_sql") is None and g("cpu_other") is None else round((g("cpu_sql") or 0) + (g("cpu_other") or 0), 1)
    used, mx = g("threads_used"), g("threads_max")
    tpct = used / mx * 100 if used is not None and mx else None
    blk, dl = res.get("blocking"), res.get("deadlocks")
    dd = (dl or {}).get("detail") or {}
    dl_val = dd.get("deadlocks_total", dd.get("count_7d", (dl or {}).get("value")))
    per_hr = round(dl["value"] / 24, 2) if dl and dl.get("unit") == "per day" and isinstance(dl.get("value"), (int, float)) else None
    errors = sum(1 for r in res.values() if r.get("status") == "error")
    healthy = sum(1 for r in res.values() if r.get("status") in ("ok", "warn", "crit", "n_a"))
    sess = res.get("connections")
    return {
        "cpu": {"value": cpu, "sql": g("cpu_sql"), "other": g("cpu_other"), "status": _lvl(cpu, 75, 90),
                "source": "host" if g("cpu_sql") is None and cpu is not None else ("engine" if cpu is not None else None)},
        "threads": {"free": (mx - used) if tpct is not None else None, "used": used, "max": mx,
                    "status": _lvl(tpct, 80, 90)},
        "memory": {"used_mb": g("mem_used_mb"), "total_mb": g("mem_total_mb"), "pct": g("mem_used_pct"),
                   "bp_mb": e.get("bp_mb"), "cache_hit_pct": e.get("cache_hit_pct"),
                   "status": _lvl(g("mem_used_pct"), 95, 98)},
        "sessions": {"active": g("active_sessions"), "total": g("total_sessions"),
                     "status": _check_status(sess) if sess else ("ok" if g("total_sessions") is not None else "none")},
        "blocking": {"value": (blk or {}).get("value"), "max_wait_s": ((blk or {}).get("detail") or {}).get("longest_wait_s"),
                     "now": e.get("blocked"), "status": _check_status(blk)},
        "deadlocks": {"value": dl_val, "per_hr": round(e["deadlocks_min"] * 60, 2) if e.get("deadlocks_min") is not None else per_hr,
                      "status": _check_status(dl)},
        "execution": {"exec_ms_s": e.get("exec_ms_s"), "tps": g("tps"), "iops": g("iops"), "read_mb_s": g("read_mb_s"),
                      "write_mb_s": g("write_mb_s"), "read_lat_ms": g("read_lat_ms")},
        "sampled_at": _iso(p.ts) if p is not None else None,
        "collectors": {"healthy": healthy, "failing": errors,
                       "status": "none" if not res else ("ok" if not errors else ("crit" if not healthy else "warn"))},
    }


def _summary(item: Dict[str, Any], run) -> str:
    if not item["online"] and _offline(run):
        return f"Offline: {(run.error or '')[:120]}"
    t, parts = item["tiles"], []
    if t["blocking"]["value"]:
        parts.append(f"Blocking {t['blocking']['value']}")
    if t["deadlocks"]["value"]:
        parts.append(f"Deadlocks {t['deadlocks']['value']}" + (f" ({t['deadlocks']['per_hr']}/hr)" if t["deadlocks"]["per_hr"] is not None else ""))
    bad = [r["label"] for r in (run.results or []) if r.get("status") in ("crit", "warn")
           and r.get("key") not in ("blocking", "deadlocks")] if run else []
    return ", ".join(parts + bad[:3]) or item["status"]


@router.get("/fleet")
def fleet(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    items, attention = [], []
    tiles = {"servers": 0, "healthy": 0, "warning": 0, "critical": 0, "offline": 0, "blocking": 0, "deadlocks": 0}
    for c in _conns(db, _tids(db, current_user)):
        if not c.is_active:   # revoked agent / switched-off login: not monitored (same as the dashboard tile)
            continue
        run, p = service.last_run(db, c.id), perf.latest(db, c.id, with_raw=False)
        paused = not c.is_active or not service.settings(c).get("enabled")
        live = None if paused and _offline(run) else run   # a paused login's old failed connect is not "offline" now
        off = _offline(live)
        it = {"id": c.id, "name": c.connection_name, "engine": c.integration_type, "host": c.console_url,
              "status": live.status if live else "none", "online": bool(live) and not off,
              "last_check": _iso(run.started_at) if run and run.started_at else None,
              "paused": paused, "tiles": _tiles(run, p, perf.ext_of(db, [p.id]).get(p.id) if p is not None else None)}
        items.append(it)
        tiles["servers"] += 1
        if off:
            tiles["offline"] += 1
        elif it["online"]:
            key = {"ok": "healthy", "warn": "warning", "crit": "critical"}.get(it["status"])
            if key:
                tiles[key] += 1
        for k in ("blocking", "deadlocks"):
            v = it["tiles"][k]["value"]
            tiles[k] += v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0
        if off or it["status"] in ("warn", "crit"):
            attention.append({"id": c.id, "name": c.connection_name, "engine": c.integration_type,
                              "status": "error" if off else it["status"], "summary": _summary(it, live)})
    rank = {"error": 0, "crit": 1, "warn": 2}
    attention.sort(key=lambda a: (rank.get(a["status"], 3), a["name"] or ""))
    return {"tiles": tiles, "attention": attention, "items": items}


# ── perf samples ──────────────────────────────────────────────────────────────

@router.post("/connections/{connection_id}/perf/sample", dependencies=[Depends(_require_execute)])
def perf_sample(connection_id: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """Collect one read-only sample now (the newest is returned without connecting when < 10 s old)."""
    c = _connection(db, _tids(db, current_user), connection_id)
    if not c.is_active:
        raise HTTPException(409, "This login is inactive; activate it in Asset Discovery first")
    try:
        row = perf.sample(db, c)
        return perf.point(row, perf.ext_of(db, [row.id]).get(row.id))
    except perf.PerfUnsupported as exc:
        raise HTTPException(422, str(exc))
    except ValueError as exc:                      # e.g. blocked address (SSRF guard)
        db.rollback()
        raise HTTPException(400, str(exc)[:300])
    except Exception as exc:  # noqa: BLE001 - target-side failure, shown to the operator
        db.rollback()
        raise HTTPException(502, f"Could not collect a sample: {str(exc).strip()[:300]}")


# Running queries: contacts the target, so execute permission; answers within 5 s are served from memory so a
# page left open (or several viewers) never polls a server faster than that. ponytail: per process cache.
RUNNING_MIN_S = 5
_RUNNING: Dict[int, Any] = {}


@router.get("/connections/{connection_id}/running", dependencies=[Depends(_require_execute)])
def running_now(connection_id: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """Statements running right now (read-only, at most 50, query text masked)."""
    import time as _time
    from grc.modules.compliance_plugins.services.credentials import resolve_credentials_for_connection
    c = _connection(db, _tids(db, current_user), connection_id)
    mod = service.ENGINES.get(c.integration_type)
    if mod is None or not hasattr(mod, "running"):
        raise HTTPException(422, "Running queries are available for PostgreSQL, SQL Server and MySQL / MariaDB")
    if not c.is_active:
        raise HTTPException(409, "This login is inactive; activate it in Asset Discovery first")
    hit = _RUNNING.get(c.id)
    if hit and _time.monotonic() - hit[0] < RUNNING_MIN_S:
        return hit[1]
    failed = perf._FAILED.get(c.id)
    if failed is not None and _time.monotonic() - failed < perf.FAIL_BACKOFF_S:
        raise HTTPException(503, f"The server did not answer recently; retrying in at most {perf.FAIL_BACKOFF_S} s")
    target = None
    try:
        creds = resolve_credentials_for_connection(c)
        service.guard(c, creds)                    # SSRF guard before connecting
        target = mod.connect(creds)
        items = mod.running(target)
    except ValueError as exc:
        raise HTTPException(400, str(exc)[:300])
    except Exception as exc:  # noqa: BLE001 - target-side failure, shown to the operator
        perf._FAILED[c.id] = _time.monotonic()
        raise HTTPException(502, f"Could not read running queries: {str(exc).strip()[:300]}")
    finally:
        if target is not None:
            try:
                target.close()
            except Exception:  # noqa: BLE001
                pass
    out = {"at": _iso(__import__("datetime").datetime.utcnow()), "items": items}
    _RUNNING[c.id] = (_time.monotonic(), out)
    return out


@router.get("/connections/{connection_id}/perf")
def perf_series(connection_id: int, range: str = Query("1h"),  # noqa: A002 - API name
                db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    c = _connection(db, _tids(db, current_user), connection_id)
    try:
        return perf.series(db, c, range)
    except ValueError as exc:
        raise HTTPException(422, str(exc))


# ── alerts ────────────────────────────────────────────────────────────────────

@router.get("/alerts/history")
def alert_history(connection_id: Optional[int] = None, event: Optional[str] = None,
                  limit: int = Query(100, ge=1, le=500), before_id: Optional[int] = None,
                  db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    from grc.models import DbHealthAlert as A
    if event is not None and event not in ("alert", "recovered"):
        raise HTTPException(422, "event must be 'alert' or 'recovered'")
    q = db.query(A).filter(A.tenant_id.in_(_tids(db, current_user)))
    if connection_id is not None:
        q = q.filter(A.connection_id == connection_id)
    if event:
        q = q.filter(A.event == event)
    if before_id is not None:
        q = q.filter(A.id < before_id)
    rows = q.order_by(A.id.desc()).limit(limit).all()
    return {"items": [{"id": a.id, "ts": _iso(a.ts), "connection_id": a.connection_id, "connection_name": a.connection_name,
                       "engine": a.engine, "event": a.event, "status": a.status, "subject": a.subject,
                       "checks": a.checks or [], "channels": a.channels or []} for a in rows],
            "next_before_id": rows[-1].id if len(rows) == limit else None}


def _bound(th: Dict[str, Any], prefix: str):
    return next((v for k, v in th.items() if k.startswith(prefix)), None)


@router.get("/alert-rules")
def alert_rules(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """Who is alerted and at which thresholds, per connection: channel counts / flags only, never URLs or addresses."""
    items = []
    for c in _conns(db, _tids(db, current_user)):
        s = service.settings(c)
        n = s.get("notify") or {}
        channels = {"email": len(n.get("emails") or []), "slack": bool(n.get("slack")), "teams": bool(n.get("teams")),
                    "webhook": bool(n.get("webhook")), "in_app": len(n.get("in_app_user_ids") or [])}
        over = s.get("thresholds") or {}
        ths = [{"key": k, "label": label, "warn": _bound({**d, **(over.get(k) or {})}, "warn"),
                "crit": _bound({**d, **(over.get(k) or {})}, "crit"), "custom": bool(over.get(k))}
               for k, (label, _u, _f, d) in service.ENGINES[c.integration_type].CHECKS.items() if d]
        items.append({"connection_id": c.id, "name": c.connection_name, "engine": c.integration_type,
                      "enabled": bool(s.get("enabled")) and any(channels.values()), "on": n.get("on") or "crit",
                      "channels": channels, "thresholds": ths})
    return {"items": items}


# ── saved views ───────────────────────────────────────────────────────────────

class PanelIn(BaseModel):
    connection_id: int
    metric: str = Field(..., max_length=80)
    title: Optional[str] = Field(None, max_length=100)


class ViewIn(BaseModel):
    name: str = Field(..., max_length=100)
    panels: List[PanelIn] = Field(default_factory=list, max_length=12)


class ViewPatch(BaseModel):
    name: Optional[str] = None
    panels: Optional[List[PanelIn]] = None


def _view(v) -> Dict[str, Any]:
    return {"id": v.id, "name": v.name, "created_by": v.created_by, "created_at": _iso(v.created_at),
            "panels": v.panels or []}


def _name(name: Optional[str]) -> str:
    n = (name or "").strip()
    if not 1 <= len(n) <= 100:
        raise HTTPException(422, "name must be 1-100 characters")
    return n


def _panels(db: Session, tenant_id: int, panels: List[PanelIn]) -> List[Dict[str, Any]]:
    """Every panel's connection must be a monitored login of the view's tenant (422 otherwise, no existence leak)."""
    from grc.models import IntegrationConnection as C
    if len(panels) > MAX_PANELS:
        raise HTTPException(422, f"a view holds at most {MAX_PANELS} panels")
    ids = {p.connection_id for p in panels}
    conns = {c.id: c for c in db.query(C).filter(C.id.in_(ids), C.tenant_id == tenant_id,
                                                 C.integration_type.in_(service.DB_ITYPES)).all()} if ids else {}
    out = []
    for p in panels:
        c = conns.get(p.connection_id)
        if c is None:
            raise HTTPException(422, f"connection {p.connection_id} is not a monitored login of this workspace")
        m = p.metric
        if m.startswith("check:"):
            if m[6:] not in service.ENGINES[c.integration_type].CHECKS:
                raise HTTPException(422, f"'{m[6:]}' is not a check of {c.integration_type}")
        elif m not in METRICS:
            raise HTTPException(422, f"metric must be one of {', '.join(METRICS)} or check:<key>")
        title = (p.title or "").strip()[:100] or None
        out.append({"connection_id": c.id, "metric": m, "title": title})
    return out


def _dup(db: Session, tenant_id: int, name: str, skip_id: Optional[int] = None) -> None:
    from grc.models import DbHealthView as V
    q = db.query(V.id).filter(V.tenant_id == tenant_id, V.name == name)
    if skip_id is not None:
        q = q.filter(V.id != skip_id)
    if q.first():
        raise HTTPException(409, "A view with this name already exists")


def _commit(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "A view with this name already exists")


@router.get("/views")
def list_views(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    from grc.models import DbHealthView as V
    rows = db.query(V).filter(V.tenant_id.in_(_tids(db, current_user))).order_by(V.name, V.id).all()
    return {"items": [_view(v) for v in rows]}


@router.post("/views", dependencies=[Depends(_require_execute)])
def create_view(body: ViewIn, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    from grc.models import DbHealthView
    tenant_id = _tids(db, current_user)[0]
    name = _name(body.name)
    panels = _panels(db, tenant_id, body.panels)
    _dup(db, tenant_id, name)
    v = DbHealthView(tenant_id=tenant_id, name=name, panels=panels, created_by=getattr(current_user, "username", None))
    db.add(v)
    _commit(db)
    return _view(v)


def _own_view(db: Session, user, view_id: int):
    from grc.models import DbHealthView as V
    v = db.query(V).filter(V.id == view_id, V.tenant_id.in_(_tids(db, user))).first()
    if not v:
        raise HTTPException(404, "View not found")
    return v


@router.put("/views/{view_id}", dependencies=[Depends(_require_execute)])
def update_view(view_id: int, body: ViewPatch, db: Session = Depends(get_db),
                current_user: GRCUser = Depends(require_auth)):
    v = _own_view(db, current_user, view_id)
    if body.name is not None:
        name = _name(body.name)
        _dup(db, v.tenant_id, name, skip_id=v.id)
        v.name = name
    if body.panels is not None:
        v.panels = _panels(db, v.tenant_id, body.panels)
    _commit(db)
    return _view(v)


@router.delete("/views/{view_id}", dependencies=[Depends(_require_execute)])
def delete_view(view_id: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    v = _own_view(db, current_user, view_id)
    db.delete(v)
    db.commit()
    return {"deleted": view_id}
