"""Traffic analysis + path trace API (IT Asset Inventory -> Network map -> Traffic / Path trace). Read-only."""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from grc.models import GRCUser, get_db
from grc.routers.auth_router import get_user_tenants, require_auth, require_tenant_permission

from . import analysis, path

router = APIRouter(prefix="/netflow", tags=["Network traffic"],
                   dependencies=[Depends(require_tenant_permission("assets:asset_inventory:view"))])


def _tids(db: Session, user: GRCUser) -> List[int]:
    t = get_user_tenants(user, db)
    if not t:
        raise HTTPException(400, "Tenant context required")
    return t


@router.get("/summary")
def summary(hours: int = Query(24, ge=1, le=24 * 731), exporter_id: Optional[int] = None, asset_id: Optional[int] = None,
            subnet: Optional[str] = Query(None, max_length=64), limit: int = Query(10, ge=1, le=100),
            db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    try:
        return analysis.summary(db, _tids(db, current_user), hours, exporter_id, asset_id, subnet, limit)
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@router.get("/new-destinations")
def new_destinations(hours: int = Query(24, ge=1, le=24 * 30), db: Session = Depends(get_db),
                     current_user: GRCUser = Depends(require_auth)):
    return {"items": analysis.new_destinations(db, _tids(db, current_user), hours)}


@router.get("/ai")
def ai_services(hours: int = Query(24, ge=1, le=24 * 90), db: Session = Depends(get_db),
                current_user: GRCUser = Depends(require_auth)):
    """Cloud AI services your devices talked to (plan §8.12): per service and per device. Empty when the
    tenant switched AI discovery off."""
    from grc.modules.ai_inventory.service import ai_discovery_enabled
    from .ai_dest import ai_traffic, services
    tids = _tids(db, current_user)
    if not ai_discovery_enabled(db, tids[0]):
        return {"enabled": False, "services": [], "items": []}
    rows = [{k: v for k, v in r.items() if k != "tenant_id"} for r in ai_traffic(db, tids, hours)]
    return {"enabled": True, "services": services(rows), "items": rows}

@router.get("/status")
def status(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    return analysis.status(db, _tids(db, current_user))


def run_trace(db: Session, tids: List[int], src: str, dst: str):
    from grc.modules.network_map.service import build
    ports, alarms = path.live(db, tids)
    return path.trace(build(db, tids), src, dst, ports, alarms)


@router.get("/trace")
def trace(src: str = Query(..., alias="from", max_length=200), dst: str = Query(..., alias="to", max_length=200),
          db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """Hop-by-hop path between two assets (id), map nodes, device names or IP addresses."""
    return run_trace(db, _tids(db, current_user), src, dst)
