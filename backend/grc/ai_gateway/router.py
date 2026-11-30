"""Administration > AI guardrails: settings, Test a prompt, and the activity records.

Read: ``admin:organization:view``. Save: ``admin:settings:edit``; a guardrail locked for banks additionally
needs the Administrator role. Every save is written to the audit trail with before/after.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from grc.models import GRCUser, Tenant, get_db
from grc.routers.admin_router import check_permission, require_permission

from . import detectors, gateway, policy
from .catalog import FEATURES, GROUPS, GUARDRAILS, FEATURE_KEYS
from .settings import SETTINGS_KEY, check_locked_change, default_settings, is_bank_tenant, locked_keys, resolve, stored, validate

router = APIRouter(prefix="/admin/ai-guardrails", tags=["Administration - AI Guardrails"])
EVENTS_MAX = 5000
TEST_TEXT_MAX = 20_000


def _slug(request: Request) -> str:
    slug = getattr(request.state, "tenant_slug", None)
    if not slug:
        raise HTTPException(400, "Tenant not resolved for this request.")
    return str(slug)


def _tenant(db: Session, slug: str) -> Tenant:
    t = db.query(Tenant).filter(Tenant.slug == slug).first() or db.query(Tenant).order_by(Tenant.id).first()
    if not t:
        raise HTTPException(404, "Tenant not found")
    return t


def _is_administrator(db: Session, user: GRCUser) -> bool:
    """Administrator role, or the tenant's primary contact (same rule as auth's is_admin / check_permission)."""
    from grc.models import Role, UserRole
    t = db.query(Tenant).first()
    if t and t.primary_contact_email and (user.email or "").lower() == t.primary_contact_email.lower():
        return True
    return db.query(Role.id).join(UserRole, UserRole.role_id == Role.id).filter(
        UserRole.user_id == user.id, Role.name == "Administrator").first() is not None


def _engines() -> Dict[str, Optional[str]]:
    return {**detectors.engine_status(), "opa": policy.engine_name()}


@router.get("/settings")
def get_settings(request: Request, db: Session = Depends(get_db),
                 user: GRCUser = Depends(require_permission("admin:organization:view"))):
    t = _tenant(db, _slug(request))
    bank = is_bank_tenant(t)
    is_admin = _is_administrator(db, user)
    try:
        usage = gateway.usage_totals(_slug(request))
    except Exception:  # noqa: BLE001 - the usage table may not exist yet on a fresh tenant
        usage = None
    return {
        "settings": resolve(t), "defaults": default_settings(), "is_custom": stored(t) is not None,
        "is_bank": bank, "locked": locked_keys(bank),
        "can_edit": check_permission(user, db, "admin:settings:edit"), "can_unlock": is_admin,
        "catalog": {"groups": [{"key": k, "label": l, "description": d} for k, l, d in GROUPS],
                    "guardrails": [{k: g[k] for k in ("key", "group", "label", "description", "modes", "locked", "powered_by")}
                                   for g in GUARDRAILS],
                    "features": [{"key": k, "label": l} for k, l, _ in FEATURES if not k.startswith("guardrail_")]},
        "engines": _engines(), "usage": usage,
    }


class SettingsBody(BaseModel):
    settings: Dict[str, Any]


def _save(request: Request, db: Session, user: GRCUser, proposed_raw: Any, summary: str):
    if not check_permission(user, db, "admin:settings:edit"):
        raise HTTPException(403, "You need the 'admin:settings:edit' permission to change AI guardrails.")
    slug = _slug(request)
    t = _tenant(db, slug)
    try:
        proposed = validate(proposed_raw)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    before = resolve(t)
    try:
        check_locked_change(before, proposed, is_bank=is_bank_tenant(t), is_admin=_is_administrator(db, user))
    except PermissionError as exc:
        raise HTTPException(403, str(exc))
    t.settings = {**(t.settings or {}), SETTINGS_KEY: proposed}
    from grc.rich_audit import write_rich_audit_log
    request.state.audit_explicit = True
    write_rich_audit_log(
        db=db, tenant_id=t.id, user_id=user.id, action="update", resource_type="ai_guardrails",
        resource_name="AI guardrails", resource_url="/admin/ai-guardrails", summary=summary,
        before=before, after=proposed, ip_address=request.client.host if request.client else None,
    )
    db.commit()
    gateway.invalidate(slug)
    return {"settings": proposed, "is_custom": True}


@router.put("/settings")
def put_settings(body: SettingsBody, request: Request, db: Session = Depends(get_db),
                 user: GRCUser = Depends(require_permission("admin:organization:view"))):
    return _save(request, db, user, body.settings, "Changed the AI guardrail settings")


@router.post("/settings/reset")
def reset_settings(request: Request, db: Session = Depends(get_db),
                   user: GRCUser = Depends(require_permission("admin:organization:view"))):
    return _save(request, db, user, default_settings(), "Reset the AI guardrail settings to the defaults")


class TestBody(BaseModel):
    text: str = Field(..., min_length=1, max_length=TEST_TEXT_MAX)
    output: Optional[str] = Field(default=None, max_length=TEST_TEXT_MAX)
    feature: str = "complychat"
    settings: Optional[Dict[str, Any]] = None   # the unsaved form, so an admin can try a change before saving


@router.post("/test")
def test_prompt(body: TestBody, request: Request, db: Session = Depends(get_db),
                user: GRCUser = Depends(require_permission("admin:organization:view"))):
    """Runs the text through the input checks (and ``output`` through the answer checks). No AI model is called."""
    if body.feature not in FEATURE_KEYS:
        raise HTTPException(422, "Unknown AI feature")
    slug = _slug(request)
    try:
        settings = validate(body.settings) if body.settings is not None else resolve(_tenant(db, slug))
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    from grc.services.ai_usage import AIUsageContext
    ctx = AIUsageContext(tenant_slug=slug, actor_user_id=user.id, actor_username=user.username,
                         endpoint=str(request.url.path), http_method="POST")
    return gateway.run_test(slug=slug, ctx=ctx, settings=settings, feature=body.feature, text=body.text, output=body.output)


@router.get("/events")
def list_events(request: Request, days: int = Query(90, ge=1, le=366), db: Session = Depends(get_db),
                _user: GRCUser = Depends(require_permission("admin:organization:view"))):
    """The audit records of the window, newest first (capped). The activity view counts and lists these same rows."""
    from .models import AIGuardrailEvent
    gateway.ensure_table(db)
    since = datetime.utcnow() - timedelta(days=days)
    q = db.query(AIGuardrailEvent).filter(AIGuardrailEvent.occurred_at >= since)
    total = q.count()
    rows = q.order_by(AIGuardrailEvent.occurred_at.desc(), AIGuardrailEvent.id.desc()).limit(EVENTS_MAX).all()
    return {
        "days": days, "total": total, "capped": total > EVENTS_MAX, "since": since.isoformat() + "Z",
        "items": [{
            "id": r.id, "occurred_at": r.occurred_at.isoformat() + "Z", "user": r.actor_username, "feature": r.feature_key,
            "endpoint": r.endpoint, "callsite": r.callsite, "model": r.model, "decision": r.decision, "stage": r.stage,
            "status": r.status, "error_type": r.error_type, "guardrails": r.guardrails or [], "hits": r.hits or [],
            "redactions": r.redactions or 0, "confidence": r.confidence, "tokens": r.total_tokens or 0,
            "cost": float(r.estimated_cost) if r.estimated_cost is not None else None, "latency_ms": r.latency_ms or 0,
        } for r in rows],
    }
