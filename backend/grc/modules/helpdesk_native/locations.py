"""Locations (wave-e): a site → building → floor tree, set on tickets.

One tenant-scoped table (grc_hd_location) with parent_id + level. A ticket points
at any node via grc_hd_ticket.location_id; list rows and the detail carry the full
path ("HQ › Tower B › Floor 3"). Admin CRUD is on the settings gate; the read is
open to agents, settings admins and requesters (the portal forms pick one too).
Asset locations stay free text on the asset; the detail only shows the linked
CI's asset location next to the ticket's, it never migrates it.
"""
from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from ...models import GRCUser, HDConfigurationItem, HDLocation, HDTicket, ITAsset, get_db
from ...routers.auth_router import require_auth
from .audit import hd_audit
from .common import _require_any, require_edit, require_settings_manage, tenant_id

router = APIRouter(prefix="/helpdesk", tags=["Help Desk (native)"])

LEVELS = ("site", "building", "floor")
SEP = " › "
require_location_view = _require_any(
    "helpdesk:tickets:view", "helpdesk:settings:view", "helpdesk:requests:create")


def loc_map(db: Session, tid: int) -> dict:
    """{id: HDLocation} for the tenant — a small master table, loaded whole."""
    return {r.id: r for r in db.query(HDLocation).filter(HDLocation.tenant_id == tid).all()}


def path_of(locs: dict, lid: Optional[int]) -> Optional[str]:
    parts, seen = [], set()
    while lid and lid in locs and lid not in seen:  # seen: a corrupt cycle can't loop forever
        seen.add(lid)
        parts.append(locs[lid].name)
        lid = locs[lid].parent_id
    return SEP.join(reversed(parts)) or None


def validate_location(db: Session, tid: int, location_id) -> Optional[int]:
    """None stays None; anything else must be a location of THIS tenant (400)."""
    if location_id in (None, ""):
        return None
    try:
        lid = int(location_id)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="location_id must be a number")
    if not db.query(HDLocation.id).filter(HDLocation.id == lid, HDLocation.tenant_id == tid).first():
        raise HTTPException(status_code=400, detail=f"Location {lid} does not exist in this tenant")
    return lid


def row_fields(t: HDTicket, locs: dict) -> dict:
    """The location bits a ticket list row carries."""
    return {"location_id": t.location_id, "location": path_of(locs, t.location_id)}


def detail_block(db: Session, tid: int, t: HDTicket) -> dict:
    """Ticket location + (cheap) the linked CI's asset free-text location."""
    ci_location = None
    if t.ci_id:
        asset_id = (db.query(HDConfigurationItem.ava_asset_id)
                    .filter(HDConfigurationItem.id == t.ci_id, HDConfigurationItem.tenant_id == tid).scalar())
        if asset_id:
            ci_location = (db.query(ITAsset.location)
                           .filter(ITAsset.id == asset_id, ITAsset.tenant_id == tid).scalar())
    path = path_of(loc_map(db, tid), t.location_id) if t.location_id else None
    return {"id": t.location_id, "path": path, "ci_location": ci_location or None}


def _row(r: HDLocation, locs: dict) -> dict:
    return {"id": r.id, "name": r.name, "level": r.level, "parent_id": r.parent_id,
            "path": path_of(locs, r.id)}


def _get(db: Session, tid: int, lid: int) -> HDLocation:
    r = db.query(HDLocation).filter(HDLocation.id == lid, HDLocation.tenant_id == tid).first()
    if not r:
        raise HTTPException(status_code=404, detail="Location not found")
    return r


def _check_tree(db: Session, tid: int, level: str, parent_id: Optional[int]) -> None:
    """A site has no parent; a building's parent is a site; a floor's a building."""
    want = LEVELS.index(level) - 1
    if want < 0:
        if parent_id is not None:
            raise HTTPException(status_code=400, detail="A site cannot have a parent location")
        return
    if parent_id is None:
        raise HTTPException(status_code=400, detail=f"A {level} needs a parent {LEVELS[want]}")
    parent = db.query(HDLocation).filter(HDLocation.id == parent_id, HDLocation.tenant_id == tid).first()
    if not parent:
        raise HTTPException(status_code=400, detail=f"Parent location {parent_id} does not exist in this tenant")
    if parent.level != LEVELS[want]:
        raise HTTPException(status_code=400, detail=f"A {level} must sit under a {LEVELS[want]}, not a {parent.level}")


def _check_unique(db: Session, tid: int, name: str, parent_id: Optional[int], skip: Optional[int] = None) -> None:
    q = db.query(HDLocation).filter(HDLocation.tenant_id == tid, HDLocation.parent_id == parent_id,
                                    func.lower(HDLocation.name) == name.lower())
    if skip:
        q = q.filter(HDLocation.id != skip)
    if q.first():
        raise HTTPException(status_code=400, detail=f"'{name}' already exists here")


class LocationIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    level: Literal["site", "building", "floor"]
    parent_id: Optional[int] = None


class LocationRename(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)


class TicketLocationIn(BaseModel):
    location_id: Optional[int] = None


@router.get("/locations")
def list_locations(db: Session = Depends(get_db), _: bool = Depends(require_location_view)):
    tid = tenant_id(db)
    locs = loc_map(db, tid)
    return {"locations": sorted((_row(r, locs) for r in locs.values()), key=lambda x: (x["path"] or "").lower())}


@router.post("/locations")
def create_location(body: LocationIn, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                    _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Name is required")
    _check_tree(db, tid, body.level, body.parent_id)
    _check_unique(db, tid, name, body.parent_id)
    r = HDLocation(tenant_id=tid, name=name, level=body.level, parent_id=body.parent_id)
    db.add(r)
    db.flush()
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="location.create", entity="location",
             entity_id=r.id, after={"name": name, "level": body.level, "parent_id": body.parent_id})
    db.commit()
    return {"ok": True, "id": r.id}


@router.put("/locations/{lid}")
def rename_location(lid: int, body: LocationRename, db: Session = Depends(get_db),
                    user: GRCUser = Depends(require_auth), _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    r = _get(db, tid, lid)
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Name is required")
    _check_unique(db, tid, name, r.parent_id, skip=r.id)
    before = r.name
    r.name = name
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="location.update", entity="location",
             entity_id=r.id, before={"name": before}, after={"name": name})
    db.commit()
    return {"ok": True}


@router.delete("/locations/{lid}")
def delete_location(lid: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                    _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    r = _get(db, tid, lid)
    if db.query(HDLocation.id).filter(HDLocation.tenant_id == tid, HDLocation.parent_id == r.id).first():
        raise HTTPException(status_code=400, detail="Delete the locations inside it first")
    used = db.query(HDTicket.id).filter(HDTicket.tenant_id == tid, HDTicket.location_id == r.id).count()
    if used:
        raise HTTPException(status_code=400, detail=f"{used} ticket(s) use this location — move them first")
    cis = (db.query(HDConfigurationItem.id)  # ui-polish: CMDB CIs carry a location too
           .filter(HDConfigurationItem.tenant_id == tid, HDConfigurationItem.location_id == r.id).count())
    if cis:
        raise HTTPException(status_code=400, detail=f"{cis} configuration item(s) use this location — move them first")
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="location.delete", entity="location",
             entity_id=r.id, before={"name": r.name, "level": r.level, "parent_id": r.parent_id}, after={})
    db.delete(r)
    db.commit()
    return {"ok": True}


@router.post("/tickets/{name}/location")
def set_ticket_location(name: str, body: TicketLocationIn, db: Session = Depends(get_db),
                        user: GRCUser = Depends(require_auth), _: bool = Depends(require_edit)):
    from . import tickets  # lazy: tickets imports this module
    tid = tenant_id(db)
    t = tickets._get_ticket(db, tid, name)
    if not t:
        raise HTTPException(status_code=404, detail="Ticket not found")
    new = validate_location(db, tid, body.location_id)
    before = t.location_id
    t.location_id = new
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="ticket.update", entity="ticket",
             entity_id=t.id, before={"location_id": before}, after={"location_id": new})
    db.commit()
    return {"ok": True}
