"""Advisory automation endpoints: status strip, settings (Administration), Fetch now, run log.

Included in grc/main.py BEFORE the main advisories router, whose ``/{advisory_id}`` route
would otherwise answer ``/advisories/automation`` with a 422.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.orm import Session

from ...models import GRCUser, get_db
from ...routers.admin_router import require_permission
from ...routers.auth_router import get_user_primary_tenant, require_auth, require_tenant_permission
from .automation import (
    DEFAULT_RECHECK_MINUTES, MIN_MINUTES, PDF_AUTO_SOURCES, default_minutes, get_settings, last_recheck,
    last_runs, next_fetch_at, source_minutes,
)
from .models import Advisory, AdvisoryRun
from .sources import SOURCE_REGISTRY

router = APIRouter(prefix="/advisories/automation", tags=["Advisories"],
                   dependencies=[Depends(require_tenant_permission("assets:asset_inventory:view"))])

MAX_MINUTES = 7 * 24 * 60
SETTABLE = {**SOURCE_REGISTRY, **PDF_AUTO_SOURCES}  # feeds + PDF sources that have a scraper


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() + "Z" if dt else None  # stored naive UTC


def _run(r: Optional[AdvisoryRun]) -> Optional[dict]:
    if r is None:
        return None
    return {"id": r.id, "kind": r.kind, "source_key": r.source_key, "source_name": r.source_name,
            "trigger": r.trigger, "started_at": _iso(r.started_at), "finished_at": _iso(r.finished_at),
            "ok": r.ok, "fetched": r.fetched or 0, "created": r.created or 0, "updated": r.updated or 0,
            "advisory_ids": r.advisory_ids or [], "affected": r.affected or 0,
            "newly_affected": r.newly_affected or [], "error": r.error}


@router.get("")
def automation_status(db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    """Everything the Automation strip shows. Each count comes with the ids it counts,
    so a click opens exactly those advisories."""
    tid = get_user_primary_tenant(user, db)
    cfg = get_settings(db, tid)
    db.commit()
    rc = last_recheck(db, tid)

    def rows(registry, kind) -> List[dict]:
        runs = last_runs(db, tid, kind)
        return [{
            "key": key, "name": meta["name"], "kind": meta.get("kind", "pdf"), "region": meta.get("region", "Global"),
            "enabled": key not in (cfg.disabled_sources or []), "minutes": source_minutes(cfg, key),
            "default_minutes": default_minutes(key), "last_run": _run(runs.get(key)),
            "next_at": _iso(next_fetch_at(cfg, key, runs.get(key))),
        } for key, meta in registry.items()]
    midnight = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    today = (db.query(AdvisoryRun).filter(AdvisoryRun.tenant_id == tid, AdvisoryRun.kind == "fetch",
                                          AdvisoryRun.started_at >= midnight).all())
    new_ids = sorted({i for r in today for i in (r.advisory_ids or [])})

    def ids(*cond) -> List[int]:
        return [r[0] for r in db.query(Advisory.id).filter(Advisory.tenant_id == tid, *cond).all()]

    next_recheck = None
    if cfg.enabled:
        next_recheck = (rc.started_at + timedelta(minutes=max(cfg.recheck_minutes or 0, MIN_MINUTES))
                        if rc else datetime.utcnow())
    return {
        "enabled": cfg.enabled,
        "recheck_minutes": cfg.recheck_minutes or DEFAULT_RECHECK_MINUTES,
        "min_minutes": MIN_MINUTES,
        "run_requested_at": _iso(cfg.run_requested_at),
        "sources": rows(SOURCE_REGISTRY, "fetch"),
        "pdf_sources": rows(PDF_AUTO_SOURCES, "scrape"),  # scraped hourly by default, filed pending
        "recheck": {"last": _run(rc), "next_at": _iso(next_recheck)},
        "today": {"new_ids": new_ids, "fetches": len(today),
                  "failed": sum(1 for r in today if r.ok is False)},
        "affected_ids": ids(Advisory.asset_affected_count > 0),
        "possible_ids": ids(Advisory.asset_possible_count > 0, Advisory.asset_affected_count == 0),
        "pending_ids": ids(Advisory.status == "pending"),
    }


class SourceSetting(BaseModel):
    enabled: Optional[bool] = None
    minutes: Optional[int] = None  # null/0 = back to the default


class AutomationSettings(BaseModel):
    enabled: Optional[bool] = None
    recheck_minutes: Optional[int] = None
    sources: Dict[str, SourceSetting] = {}


def _check_minutes(v: int, what: str) -> int:
    if not MIN_MINUTES <= v <= MAX_MINUTES:
        raise HTTPException(status_code=400,
                            detail=f"{what}: choose between {MIN_MINUTES} minutes and {MAX_MINUTES // 1440} days")
    return v


@router.put("")
def update_settings(body: AutomationSettings, db: Session = Depends(get_db),
                    user: GRCUser = Depends(require_permission("admin:settings:edit"))):
    """Administration -> Advisory automation."""
    tid = get_user_primary_tenant(user, db)
    cfg = get_settings(db, tid)
    unknown = set(body.sources) - set(SETTABLE)
    if unknown:
        raise HTTPException(status_code=400, detail=f"Unknown source: {', '.join(sorted(unknown))}")
    if body.enabled is not None:
        cfg.enabled = body.enabled
    if body.recheck_minutes is not None:
        cfg.recheck_minutes = _check_minutes(body.recheck_minutes, "Re-check interval")
    minutes = dict(cfg.source_minutes or {})
    disabled = set(cfg.disabled_sources or [])
    for key, s in body.sources.items():
        if s.enabled is not None:
            (disabled.discard if s.enabled else disabled.add)(key)
        if s.minutes is not None:
            if s.minutes:
                minutes[key] = _check_minutes(s.minutes, SETTABLE[key]["name"])
            else:
                minutes.pop(key, None)
    cfg.source_minutes, cfg.disabled_sources = minutes, sorted(disabled)  # reassign: JSON change tracking
    db.commit()
    return automation_status(db, user)


class RunNow(BaseModel):
    sources: Optional[List[str]] = None  # null = every enabled source


@router.post("/run-now")
def run_now(body: RunNow, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    """Queue a fetch (of these sources, or all enabled) and a re-check; the scheduler's
    next tick, within a minute, runs it. Never runs the fetch inside this request."""
    tid = get_user_primary_tenant(user, db)
    keys = body.sources or None
    if keys and set(keys) - set(SOURCE_REGISTRY):
        raise HTTPException(status_code=400, detail="Unknown source")
    cfg = get_settings(db, tid)
    if not cfg.enabled:
        raise HTTPException(status_code=409, detail="Advisory automation is switched off in Administration")
    cfg.run_requested_at, cfg.run_sources = datetime.utcnow(), keys
    db.commit()
    return {"queued": True, "sources": keys, "run_requested_at": _iso(cfg.run_requested_at)}


@router.get("/runs")
def list_runs(kind: Optional[str] = Query(None, pattern="^(fetch|recheck|scrape)$"),
              source: Optional[str] = None, limit: int = Query(100, ge=1, le=500),
              db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    tid = get_user_primary_tenant(user, db)
    q = db.query(AdvisoryRun).filter(AdvisoryRun.tenant_id == tid)
    if kind:
        q = q.filter(AdvisoryRun.kind == kind)
    if source:
        q = q.filter(AdvisoryRun.source_key == source)
    total = q.with_entities(func.count(AdvisoryRun.id)).scalar() or 0
    rows = q.order_by(AdvisoryRun.id.desc()).limit(limit).all()
    return {"runs": [_run(r) for r in rows], "total": total}
