"""/ui/saved-views — named views (filters / sort / search) per screen.

GET    /ui/saved-views?scope=findings   own views + views shared in the tenant
POST   /ui/saved-views                  create                       -> the view
PUT    /ui/saved-views/{id}             rename / re-save / (un)share -> the view   (owner only)
DELETE /ui/saved-views/{id}             remove                                     (owner only)

Any signed-in tenant user may keep views (they hold UI state, not product data). Rows are always
scoped to the tenant of the caller; a view owned by someone else is readable only while it is
shared and is never writable. The payload is opaque JSON, size-capped, only ever handed back to the UI.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import or_
from sqlalchemy.orm import Session

from grc.models import GRCUser, get_db
from grc.routers.auth_router import get_user_primary_tenant, require_auth

from .models import UISavedView

router = APIRouter(prefix="/ui/saved-views", tags=["Interactive UI"])

SCOPE_RE = r"^[A-Za-z0-9_.:/\-]{1,120}$"
MAX_PAYLOAD_BYTES = 8_000
MAX_VIEWS_PER_USER_SCOPE = 50


def _check_payload(v: Dict[str, Any]) -> Dict[str, Any]:
    if len(json.dumps(v, default=str)) > MAX_PAYLOAD_BYTES:
        raise ValueError(f"payload is larger than {MAX_PAYLOAD_BYTES} bytes")
    return v


class SavedViewIn(BaseModel):
    scope: str = Field(pattern=SCOPE_RE)
    name: str = Field(min_length=1, max_length=120)
    payload: Dict[str, Any] = Field(default_factory=dict)
    is_shared: bool = False

    @field_validator("payload")
    @classmethod
    def _payload(cls, v):
        return _check_payload(v)


class SavedViewPatch(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=120)
    payload: Optional[Dict[str, Any]] = None
    is_shared: Optional[bool] = None

    @field_validator("payload")
    @classmethod
    def _payload(cls, v):
        return v if v is None else _check_payload(v)


def _tenant(user: GRCUser, db: Session) -> int:
    tid = get_user_primary_tenant(user, db)
    if not tid:
        raise HTTPException(status_code=400, detail="User is not assigned to any tenant.")
    return tid


def visible_views(db: Session, tenant_id: int, user_id: int, scope: str):
    """The views a user may SEE for a scope: their own + shared ones, same tenant only."""
    return db.query(UISavedView).filter(
        UISavedView.tenant_id == tenant_id, UISavedView.scope == scope,
        or_(UISavedView.user_id == user_id, UISavedView.is_shared.is_(True)))


def owned_view(db: Session, tenant_id: int, user_id: int, view_id: int) -> UISavedView:
    """The view, only if the caller OWNS it (writes). 404 otherwise — never reveals a row of another user."""
    row = db.query(UISavedView).filter(
        UISavedView.id == view_id, UISavedView.tenant_id == tenant_id, UISavedView.user_id == user_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="Saved view not found")
    return row


def _out(v: UISavedView, user_id: int) -> Dict[str, Any]:
    return {"id": v.id, "scope": v.scope, "name": v.name, "payload": v.payload or {}, "is_shared": bool(v.is_shared),
            "is_mine": v.user_id == user_id,
            "created_at": v.created_at.isoformat() + "Z" if v.created_at else None,
            "updated_at": v.updated_at.isoformat() + "Z" if v.updated_at else None}


@router.get("")
def list_views(scope: str = Query(..., pattern=SCOPE_RE), db: Session = Depends(get_db),
               user: GRCUser = Depends(require_auth)) -> List[Dict[str, Any]]:
    rows = visible_views(db, _tenant(user, db), user.id, scope).order_by(UISavedView.name, UISavedView.id).all()
    return [_out(v, user.id) for v in rows]


@router.post("", status_code=201)
def create_view(body: SavedViewIn, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    tid = _tenant(user, db)
    mine = db.query(UISavedView).filter(UISavedView.tenant_id == tid, UISavedView.user_id == user.id,
                                        UISavedView.scope == body.scope).count()
    if mine >= MAX_VIEWS_PER_USER_SCOPE:
        raise HTTPException(status_code=409, detail=f"At most {MAX_VIEWS_PER_USER_SCOPE} saved views per screen. Delete one first.")
    row = UISavedView(tenant_id=tid, user_id=user.id, scope=body.scope, name=body.name.strip(),
                      payload=body.payload, is_shared=body.is_shared)
    db.add(row)
    db.commit()
    db.refresh(row)
    return _out(row, user.id)


@router.put("/{view_id}")
def update_view(view_id: int, body: SavedViewPatch, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    row = owned_view(db, _tenant(user, db), user.id, view_id)
    if body.name is not None:
        row.name = body.name.strip()
    if body.payload is not None:
        row.payload = body.payload
    if body.is_shared is not None:
        row.is_shared = body.is_shared
    db.commit()
    db.refresh(row)
    return _out(row, user.id)


@router.delete("/{view_id}")
def delete_view(view_id: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    row = owned_view(db, _tenant(user, db), user.id, view_id)
    db.delete(row)
    db.commit()
    return {"deleted": view_id}
