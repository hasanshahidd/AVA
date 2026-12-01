"""Administration → AI provider (r16): the tenant's AI service for every Help Desk AI feature.

The settings themselves (provider, model, address, masking) and their checks are ``rca.ai.settings``; every AI
request already takes its client from ``rca.ai.client.for_tenant``, which uses what is saved here and, with
nothing saved, the server's OPENAI_* environment exactly as before. The API key is stored encrypted
(``rca.compat.secrets``) and never returned: answers carry only whether one is saved and its last four
characters. Read: ``admin:organization:view``; change and test: ``admin:settings:edit``. Every change is
written to the audit trail, without the key.
"""
from __future__ import annotations

from dataclasses import asdict
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy.orm import Session

from grc.models import get_db
from grc.routers.admin_router import check_permission, require_permission

from .common import tenant_id
from .rca import service
from .rca.ai import client as ai_client
from .rca.ai import settings as ai_settings
from .rca.ai.settings import AIUnavailable, InvalidSettings

router = APIRouter(prefix="/admin/ai-provider", tags=["Administration - AI provider"])
require_view = require_permission("admin:organization:view")
require_edit = require_permission("admin:settings:edit")
_AUDITED = ("provider", "model", "base_url", "api_version", "api_key_set", "mask_ip_addresses", "allow_http")


class ProviderIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str
    model: str = Field(..., max_length=ai_settings.MAX_MODEL_CHARS)
    base_url: Optional[str] = Field(None, max_length=ai_settings.MAX_URL_CHARS)
    api_version: Optional[str] = Field(None, max_length=40)
    api_key: Optional[str] = Field(None, max_length=ai_settings.MAX_KEY_CHARS)  # blank: keep the saved key
    mask_ip_addresses: StrictBool = False
    allow_http: StrictBool = False

    def wanted(self) -> ai_settings.AISettings:
        return ai_settings.entered(self.provider, self.model, self.base_url, self.api_version,
                                   self.mask_ip_addresses, self.allow_http)

    def key(self) -> Optional[str]:
        return self.api_key if self.api_key and self.api_key.strip() else None


def _view(tid, can_edit: bool) -> dict:
    """What the page shows; never the key. Call inside ``service.bound``."""
    error = None
    try:
        saved = ai_settings.load(tid)
    except AIUnavailable as exc:
        saved, error = None, str(exc)
    return {"providers": [{"key": k, "label": v} for k, v in ai_settings.PROVIDERS.items()],
            "saved": asdict(saved) if saved else None, "source": "tenant" if saved or error else "server",
            "server_configured": ai_client.server_configured(), "configured": ai_client.configured(tid),
            "error": error, "can_edit": can_edit}


def _audited(s: Optional[ai_settings.AISettings]) -> Optional[dict]:
    return {k: getattr(s, k) for k in _AUDITED} if s else None


def _audit(request: Request, db: Session, user, tid, summary: str, before, after, key_changed: bool) -> None:
    from grc.rich_audit import write_rich_audit_log
    request.state.audit_explicit = True
    write_rich_audit_log(db=db, tenant_id=tid, user_id=user.id, action="update", resource_type="ai_provider",
                         resource_name="AI provider", resource_url="/admin/ai-provider", summary=summary,
                         before=_audited(before), after={**(_audited(after) or {"source": "server"}),
                                                         "api_key_changed": key_changed},
                         ip_address=request.client.host if request.client else None)
    db.commit()


def _current(tid) -> Optional[ai_settings.AISettings]:
    try:
        return ai_settings.load(tid)
    except AIUnavailable:
        return None


@router.get("", description="The tenant's AI provider, model and whether a key is saved (never the key)")
def get_provider(db: Session = Depends(get_db), user=Depends(require_view)):
    tid = tenant_id(db)
    with service.bound(db):
        return _view(tid, check_permission(user, db, "admin:settings:edit"))


@router.put("", description="Save the provider, model and (optionally) a new API key")
def put_provider(body: ProviderIn, request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = tenant_id(db)
    with service.bound(db):
        before = _current(tid)
        try:
            saved = ai_settings.save(tid, body.wanted(), body.key(), getattr(user, "email", None))
        except InvalidSettings as exc:
            raise HTTPException(422, str(exc))
        except AIUnavailable as exc:
            raise HTTPException(409, str(exc))
        _audit(request, db, user, tid, "Changed the AI provider", before, saved, body.key() is not None)
        return _view(tid, True)


@router.delete("", description="Forget the saved provider and key: use the server default")
def delete_provider(request: Request, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = tenant_id(db)
    with service.bound(db):
        before = _current(tid)
        try:
            ai_settings.remove(tid)
        except AIUnavailable as exc:
            raise HTTPException(409, str(exc))
        _audit(request, db, user, tid, "Switched the AI provider back to the server default", before, None,
               before is not None and before.api_key_set)
        return _view(tid, True)


@router.post("/test", description="One tiny request to the entered (or, without a body, the current) AI service")
def test_provider(body: Optional[ProviderIn] = None, db: Session = Depends(get_db), user=Depends(require_edit)):
    tid = tenant_id(db)
    with service.bound(db):
        try:
            if body is None:
                return ai_client.test(tid)
            return ai_client.test(tid, body.wanted(), body.key())
        except InvalidSettings as exc:
            raise HTTPException(422, str(exc))
        except AIUnavailable as exc:
            return {"ok": False, "message": str(exc), "model": body.model if body else None, "latency_ms": None}
