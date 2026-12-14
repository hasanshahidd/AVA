"""AI model connections API (/ai-models, plan §8.21): list and read with assets:ai_governance:view; add, change,
delete, Test, price and "from AI inventory" with admin:settings:edit. Keys are never answered, logged or audited."""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from grc.models import Tenant, get_db
from grc.modules.helpdesk_native.rca.ai.settings import MAX_KEY_CHARS, MAX_URL_CHARS, InvalidSettings
from grc.routers.admin_router import check_permission, require_permission

from . import pricing, service
from .adapters import DEFAULT_URLS, PROVIDERS, SELF_HOSTED
from .models import KeyUnreadable

VIEW = "assets:ai_governance:view"
EDIT = "admin:settings:edit"
router = APIRouter(prefix="/ai-models", tags=["AI model connections"])
require_view = require_permission(VIEW)
require_edit = require_permission(EDIT)


class ConnectionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., max_length=service.MAX_NAME_CHARS)
    provider: str
    base_url: Optional[str] = Field(None, max_length=MAX_URL_CHARS)
    api_version: Optional[str] = Field(None, max_length=40)
    api_key: Optional[str] = Field(None, max_length=MAX_KEY_CHARS)   # omitted / null: keep; "": remove
    models: List[str] = Field(default_factory=list, max_length=service.MAX_MODELS)
    allow_private_network: StrictBool = False
    ai_item_ref: Optional[str] = Field(None, max_length=200)          # create only: made from this AI item

    def fields(self) -> dict:
        return service.entered(name=self.name, provider=self.provider, base_url=self.base_url,
                               api_version=self.api_version, models=self.models,
                               allow_private_network=self.allow_private_network)


class TestIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: Optional[str] = Field(None, max_length=200)


class PriceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: str
    model: str = Field(..., max_length=200)
    input: Optional[float] = None    # USD per 1M tokens; both null: remove the tenant price
    output: Optional[float] = None


def _tenant(db: Session) -> int:
    row = db.query(Tenant).first()
    if row is None:
        raise HTTPException(404, "No tenant")
    return row.id


def _one(db: Session, tid: int, conn_id: int):
    c = service.get(db, tid, conn_id)
    if c is None:
        raise HTTPException(404, "Connection not found")
    return c


def _audit(request: Request, db: Session, user, tid: int, action: str, c, summary: str, before, after,
           key_changed: bool) -> None:
    from grc.rich_audit import write_rich_audit_log
    request.state.audit_explicit = True
    write_rich_audit_log(db=db, tenant_id=tid, user_id=user.id, action=action, resource_type="ai_model_connection",
                         resource_id=c.id, resource_name=c.name, resource_url="/admin/ai-models", summary=summary,
                         before=before, after={**(after or {}), "api_key_changed": key_changed},
                         ip_address=request.client.host if request.client else None)


def _commit(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError:      # two saves racing for one name
        db.rollback()
        raise HTTPException(409, "Another connection already has this name.")


@router.get("/connections", description="The tenant's AI model connections (never a key)")
def list_connections(db: Session = Depends(get_db), user=Depends(require_view)):
    tid = _tenant(db)
    service.ensure_caiva(db, tid)   # CAIVA's AI is built in (case 1a)
    return {"connections": [service.view(c) for c in service.listed(db, tid)],
            "providers": [{"key": k, "label": v, "self_hosted": k in SELF_HOSTED, "default_url": DEFAULT_URLS.get(k)}
                          for k, v in PROVIDERS.items()],
            "can_edit": check_permission(user, db, EDIT)}


@router.get("/connections/from-ai-item", description="A connection draft from an AI inventory item (not saved)")
def from_ai_item(item_id: str = Query(..., max_length=200), db: Session = Depends(get_db), user=Depends(require_edit)):
    try:
        return service.prefill(db, _tenant(db), item_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@router.post("/connections/use-caiva", description="Use CAIVA's own AI key (no key entered); made once per tenant")
def use_caiva(request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    try:
        c, made = service.use_caiva(db, tid, user.id)
    except service.NameTaken as exc:
        db.rollback()
        raise HTTPException(409, f"{exc} Rename it first.")
    except InvalidSettings as exc:
        db.rollback()
        raise HTTPException(422, str(exc))
    if made:
        _audit(request, db, user, tid, "create", c, "Turned on CAIVA's own AI for the AI gateway", None,
               service.audited(c), False)
        _commit(db)
    return service.view(c)


@router.get("/connections/{conn_id}")
def get_connection(conn_id: int, db: Session = Depends(get_db), user=Depends(require_view)):
    return service.view(_one(db, _tenant(db), conn_id))


@router.post("/connections", status_code=201)
def create_connection(body: ConnectionIn, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    source, ref = "manual", None
    if body.ai_item_ref:
        try:
            service.prefill(db, tid, body.ai_item_ref)     # the item exists and is a model server
        except (LookupError, ValueError) as exc:
            raise HTTPException(422, f"The AI item cannot back a connection: {exc}")
        source, ref = "ai_inventory", body.ai_item_ref
    try:
        c = service.create(db, tid, user.id, body.fields(), body.api_key, source, ref)
        made = service.add_routes(db, c, c.models or [], user.id)    # apps call each model by name at once
    except service.NameTaken as exc:
        db.rollback()
        raise HTTPException(409, str(exc))
    except InvalidSettings as exc:
        db.rollback()
        raise HTTPException(422, str(exc))
    _audit(request, db, user, tid, "create", c, f"Added the AI model connection {c.name}"
           + (f" and its routes {', '.join(made)}" if made else ""), None, service.audited(c), bool(c.api_key_enc))
    _commit(db)
    return service.view(c)


@router.put("/connections/{conn_id}")
def update_connection(conn_id: int, body: ConnectionIn, request: Request, db: Session = Depends(get_db),
                      user=Depends(require_edit)):
    tid = _tenant(db)
    c = _one(db, tid, conn_id)
    before = service.audited(c)
    try:
        changed = service.update(db, c, body.fields(), body.api_key)
        # a route for each model added in this edit (not CAIVA's built-in one, whose route is caiva-chat); a removed
        # model keeps its route (keys may be limited to it) and a route someone deleted is not brought back. A
        # connection with no route at all (saved before routes were made with it) gets one for every model.
        added = [m for m in (c.models or []) if m not in ((before or {}).get("models") or [])]
        if not service.has_routes(db, c):
            added = list(c.models or [])
        made = service.add_routes(db, c, added, user.id) if c.source != service.CAIVA_SOURCE else []
    except service.NameTaken as exc:
        db.rollback()
        raise HTTPException(409, str(exc))
    except InvalidSettings as exc:
        db.rollback()
        raise HTTPException(422, str(exc))
    except KeyUnreadable as exc:
        db.rollback()
        raise HTTPException(409, str(exc))
    removed = body.api_key is not None and not body.api_key.strip() and before["api_key_set"]
    _audit(request, db, user, tid, "update", c, f"Removed the saved API key of the AI model connection {c.name}"
           if removed else f"Changed the AI model connection {c.name}" + (f" and added the routes {', '.join(made)}"
                                                                          if made else ""),
           before, service.audited(c), changed)
    _commit(db)
    return service.view(c)


@router.delete("/connections/{conn_id}")
def delete_connection(conn_id: int, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    c = _one(db, tid, conn_id)
    if c.source == service.CAIVA_SOURCE:
        raise HTTPException(422, "CAIVA's own AI is built in and costs nothing until a gateway key uses it: to keep "
                                 "a key off it, limit the key to your own routes (AI gateway > Keys & access).")
    dropped = service.drop_routes(db, c)
    _audit(request, db, user, tid, "delete", c, f"Deleted the AI model connection {c.name}"
           + (f" and its routes {', '.join(dropped)}" if dropped else ""), service.audited(c), None, bool(c.api_key_enc))
    db.delete(c)
    db.commit()
    return {"deleted": conn_id}


@router.post("/connections/{conn_id}/test", description="One real 1-token request to the saved connection")
def test_connection(conn_id: int, body: Optional[TestIn] = None, db: Session = Depends(get_db),
                    user=Depends(require_edit)):
    return service.test(_one(db, _tenant(db), conn_id), body.model if body else None)


@router.get("/connections/{conn_id}/models", description="The models the service lists, else the declared ones")
def connection_models(conn_id: int, db: Session = Depends(get_db), user=Depends(require_view)):
    return service.models_of(_one(db, _tenant(db), conn_id))


@router.get("/prices", description="Model prices (USD per 1M tokens): the dated list and the tenant's own")
def prices(db: Session = Depends(get_db), user=Depends(require_view)):
    return {"list": [{"provider": p, "model": m, **v} for p, rows in pricing.PRICES.items() for m, v in rows.items()],
            "overrides": [{"provider": k.split(":", 1)[0], "model": k.split(":", 1)[1], **v}
                          for k, v in sorted(pricing.tenant_overrides(db, _tenant(db)).items())]}


@router.put("/prices", description="Set (or, with both prices null, remove) the tenant's price for a model")
def put_price(body: PriceIn, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    from grc.rich_audit import write_rich_audit_log
    if body.provider not in PROVIDERS:
        raise HTTPException(422, f"The provider must be one of {', '.join(PROVIDERS)}.")
    tid = _tenant(db)
    try:
        pricing.set_override(db, tid, body.provider, body.model, body.input, body.output, getattr(user, "email", None))
    except ValueError as exc:
        db.rollback()
        raise HTTPException(422, str(exc))
    request.state.audit_explicit = True
    write_rich_audit_log(db=db, tenant_id=tid, user_id=user.id, action="update", resource_type="ai_model_price",
                         resource_name=f"{body.provider}:{body.model.strip()}", resource_url="/admin/ai-models",
                         summary=f"Set the price of {body.model.strip()} ({PROVIDERS[body.provider]})",
                         after={"input": body.input, "output": body.output})
    db.commit()
    return prices(db, user)
