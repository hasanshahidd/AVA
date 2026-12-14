"""AI keys on PCs API (/ai-keys): keys found on PCs and, per provider account, where its key is used, with
assets:ai_governance:view; watching an account and its usage key with admin:settings:edit (as /ai-models).
Never a key in an answer, a log or the audit trail."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy.orm import Session

from grc.models import get_db
from grc.modules.ai_models import service as conns
from grc.modules.ai_models.router import EDIT, VIEW, _one, _tenant
from grc.modules.helpdesk_native.rca.ai.settings import MAX_KEY_CHARS, InvalidSettings, checked_key
from grc.routers.admin_router import check_permission, require_permission

from . import usage, views

router = APIRouter(prefix="/ai-keys", tags=["AI keys on PCs"])
require_view = require_permission(VIEW)
require_edit = require_permission(EDIT)


class WatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    watch_usage: StrictBool
    usage_key: Optional[str] = Field(None, max_length=MAX_KEY_CHARS)   # omitted / null: keep; "": remove


@router.get("/sightings", description="AI provider keys found on PCs, grouped by key (fingerprint), with a summary")
def list_sightings(include_gone: bool = False, db: Session = Depends(get_db), user=Depends(require_view)):
    return {**views.sightings(db, _tenant(db), include_gone), "can_edit": check_permission(user, db, EDIT)}


@router.get("/accounts/{conn_id}", description="Where a provider account's key is used")
def account_view(conn_id: int, db: Session = Depends(get_db), user=Depends(require_view)):
    tid = _tenant(db)
    return views.account(db, tid, _one(db, tid, conn_id))


@router.put("/accounts/{conn_id}/watch", description="Watch where the key is used; set or remove the usage admin key")
def set_watch(conn_id: int, body: WatchIn, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    c = _one(db, tid, conn_id)
    if c.source == "caiva":     # CAIVA's own key is not the bank's to watch: its use shows on CAIVA's AI usage page
        raise HTTPException(422, "CAIVA's own AI is counted on the AI usage page, not watched here.")
    try:
        key = checked_key(body.usage_key)
    except InvalidSettings as exc:
        raise HTTPException(422, str(exc))
    if key is not None:
        c.seal_usage(key or None)
        c.usage_error = None
    c.watch_usage = body.watch_usage
    from grc.rich_audit import write_rich_audit_log
    request.state.audit_explicit = True
    write_rich_audit_log(db=db, tenant_id=tid, user_id=user.id, action="update", resource_type="ai_model_connection",
                         resource_id=c.id, resource_name=c.name, resource_url="/ai/gateway",
                         summary=f"{'Watching' if c.watch_usage else 'Stopped watching'} where the key of {c.name} is used",
                         before=None, after={"watch_usage": c.watch_usage, "usage_key_changed": key is not None},
                         ip_address=request.client.host if request.client else None)
    db.commit()
    return conns.view(c)


@router.post("/accounts/{conn_id}/refresh", description="Read the provider's usage report now")
def refresh(conn_id: int, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = _tenant(db)
    c = _one(db, tid, conn_id)
    result = usage.pull(db, c)
    return {**result, **views.account(db, tid, c)}
