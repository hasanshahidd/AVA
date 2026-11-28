import os
import csv
import io
from datetime import datetime, timedelta
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, status, Request, Cookie, Query
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.orm import Session
from sqlalchemy import text, or_, func, desc, case
from pydantic import BaseModel, EmailStr
import bcrypt

from ..models import (
    AuditLog as GlobalAuditLog,
    GRCUser,
    GRCUser as TenantUser,
    Permission,
    Role,
    RolePermission,
    Tenant,
    UserRole,
    AIUsageEvent,
    get_db,
)
from ..db import open_tenant_session

# Per-database-per-tenant: each tenant DB carries the full schema. The legacy
# `OrganizationProfile` model lived in a now-deleted per-schema base; the
# tenant's own self-row in `grc_tenants` plays that role.
OrganizationProfile = Tenant

from ..permissions import get_permission_matrix_for_ui, get_all_permissions
from .auth_router import decode_token, require_auth, get_current_user


def _generate_audit_description(
    action: str,
    resource_type: str,
    resource_id: Optional[int],
    path: str,
    request_payload: Optional[dict],
    field_changes: Optional[list] = None,
) -> str:
    """Return a plain-English summary of an audit log action."""
    payload = request_payload or {}
    path_lower = (path or "").lower()
    segments = [s for s in (path or "").replace("/grc", "", 1).strip("/").split("/") if s]
    last_seg = segments[-1] if segments else ""

    def _name() -> Optional[str]:
        for k in ("title", "name", "vendor_name", "framework_name", "display_name",
                  "subject", "label", "filename", "file_name"):
            v = payload.get(k)
            if v and isinstance(v, str) and len(v.strip()) < 120:
                return v.strip()
        return None

    RT: dict[str, str] = {
        "risks": "risk", "evidence": "evidence", "vulnerabilities": "vulnerability",
        "frameworks": "framework", "controls": "control", "governance": "document",
        "compliance": "compliance item", "vendor_risk": "vendor",
        "audits": "audit", "assessments": "assessment", "statements": "statement",
        "documents": "document", "assets": "asset", "users": "user",
        "integrations": "integration", "workflow": "workflow",
        "system": "system", "chatbot": "chat",
        # Admin sub-entities — singular labels so rows read "Deleted team #2"
        # rather than "Deleted teams #2".
        "teams": "team", "roles": "role", "departments": "department",
        "password-policy": "password policy", "organization": "organization",
    }
    rt = RT.get(resource_type, resource_type.replace("_", " ").replace("-", " ") if resource_type else "record")
    id_part = f" #{resource_id}" if resource_id else ""
    nm = _name()
    nm_part = f' "{nm}"' if nm else ""

    # Human-friendly labels for changed fields (from the ORM field-diff capture).
    _FRIENDLY_FIELDS = {
        "last_login": "last login", "display_name": "name", "is_active": "active status",
        "assigned_to": "assignee", "due_date": "due date", "cde_environment": "PCI scope",
    }
    _NOISE_FIELDS = {"id", "tenant_id", "created_at", "updated_at",
                     "created_on", "updated_on", "modified_at"}

    def _friendly(k: str) -> str:
        return _FRIENDLY_FIELDS.get(k, k.replace("_", " "))

    def _entity_name() -> Optional[str]:
        """Pull the record's display name from the captured field diff (so
        updates/deletes can name the record even when the request body didn't)."""
        for ent in (field_changes or []):
            fields = ent.get("fields") or {}
            for k in ("name", "title", "display_name", "username", "email", "label"):
                if k in fields:
                    v = fields[k].get("new") or fields[k].get("old")
                    if isinstance(v, str) and v.strip():
                        return v.strip()
        return None

    def _changed_labels() -> list:
        out: list = []
        for ent in (field_changes or []):
            for k in (ent.get("fields") or {}):
                if k in _NOISE_FIELDS or k.endswith("_id"):
                    continue
                lbl = _friendly(k)
                if lbl not in out:
                    out.append(lbl)
        return out

    # Gap analysis
    if "gap-analysis" in path_lower or "gap_analysis" in path_lower:
        doc = payload.get("document_name") or payload.get("document") or payload.get("policy_name")
        fw = payload.get("framework_name") or payload.get("framework")
        fw_id = payload.get("framework_id")
        parts = []
        if doc:
            parts.append(f'"{doc}"')
        if fw:
            parts.append(f'framework "{fw}"')
        elif fw_id:
            parts.append(f"framework #{fw_id}")
        if parts:
            return "Ran gap analysis: " + " against ".join(parts)
        return "Ran gap analysis"

    # Assessment start
    if last_seg in ("start", "begin", "initiate") or (
        "start" in last_seg and "assessment" in path_lower
    ):
        return f"Started assessment{id_part}"

    # Status update via dedicated /status endpoint
    if last_seg == "status":
        new_status = payload.get("status") or payload.get("new_status") or payload.get("value")
        if isinstance(new_status, str):
            return f'Updated {rt}{id_part} status to "{new_status}"'
        return f"Updated {rt}{id_part} status"

    # File/multipart upload
    if payload.get("multipart"):
        module_label = {"evidence": "evidence", "frameworks": "framework",
                        "governance": "document", "documents": "document"}.get(resource_type, rt)
        filename = payload.get("filename") or payload.get("file_name") or nm or "file"
        return f'Uploaded {module_label} "{filename}"'

    # Auth events
    if "login" in path_lower:
        if action.endswith("_failed"):
            who = payload.get("username") or payload.get("email")
            return f"Failed login attempt for {who}" if who else "Failed login attempt"
        if action == "create":
            return "User logged in"
    if "logout" in path_lower:
        return "User logged out"

    # Cross-link / relationship
    if "cross-link" in path_lower or "crosslink" in path_lower:
        return f"Linked {rt}{id_part} to another record"

    # Generic action-based
    if action == "create":
        if resource_type == "evidence":
            return f"Uploaded evidence{nm_part}"
        if resource_type == "frameworks":
            return f"Uploaded framework{nm_part}"
        if nm:
            return f'Created {rt} "{nm}"'
        return f"Created new {rt}{id_part}"

    if action == "update":
        status_val = payload.get("status")
        # Only claim "status to X" when status ACTUALLY changed — a payload may
        # carry an unchanged status alongside the real edits (e.g. editing an
        # asset's name) and we must not log a false "status changed".
        status_changed = (field_changes is None) or any(
            "status" in (ent.get("fields") or {}) for ent in field_changes
        )
        if isinstance(status_val, str) and status_changed:
            return f'Updated {rt}{id_part} status to "{status_val}"'
        ename = nm or _entity_name()
        target = f'{rt} "{ename}"' if ename else f"{rt}{id_part}"
        changed = _changed_labels()
        suffix = f" — changed {', '.join(changed[:4])}" if changed else ""
        return f"Updated {target}{suffix}"

    if action == "delete":
        ename = nm or _entity_name()
        if ename:
            return f'Deleted {rt} "{ename}"'
        return f"Deleted {rt}{id_part}"

    if action == "read":
        return f"Viewed {rt} #{resource_id}" if resource_id else f"Viewed {rt}"

    if action.endswith("_failed"):
        base = action.replace("_failed", "")
        return f"Failed to {base} {rt}{nm_part or id_part}"

    action_display = action.replace("_", " ").title()
    return f"{action_display} {rt}{nm_part or id_part}"

router = APIRouter(prefix="/admin", tags=["Administration"])


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')


def get_tenant_email_domain(tenant: Tenant) -> Optional[str]:
    if tenant.primary_contact_email and "@" in tenant.primary_contact_email:
        return tenant.primary_contact_email.split("@")[-1].lower().strip()
    if isinstance(tenant.settings, dict):
        domain = tenant.settings.get("email_domain")
        if isinstance(domain, str) and domain:
            return domain.lower().strip()
    return None


def get_tenant_from_request(
    request: Request,
    token: Optional[str] = None,
    db: Session = Depends(get_db)
) -> Tenant:
    """Return the request's Tenant as an ORM row.

    `request.state.tenant` is a detached dict (set by middleware to avoid
    lazy-loading after the master session closes), so we always re-query the
    current DB to hand callers a real ORM object whose attributes can be read.
    """
    state_tenant = getattr(request.state, "tenant", None)
    state_slug = None
    if isinstance(state_tenant, dict):
        state_slug = state_tenant.get("slug")
    elif state_tenant is not None:
        state_slug = getattr(state_tenant, "slug", None)

    if state_slug:
        tenant = db.query(Tenant).filter(
            Tenant.slug == state_slug,
            Tenant.is_active == True,
        ).first()
        if tenant:
            return tenant

    x_tenant_slug = request.headers.get("X-Tenant-Slug")
    if x_tenant_slug:
        tenant = db.query(Tenant).filter(
            Tenant.slug == x_tenant_slug,
            Tenant.is_active == True
        ).first()
        if tenant:
            return tenant

    resolved_token = token if isinstance(token, str) else None
    if not resolved_token:
        auth_header = request.headers.get("authorization", "")
        if auth_header.startswith("Bearer "):
            resolved_token = auth_header[7:].strip() or None
    if not resolved_token:
        resolved_token = request.cookies.get("grc_auth_token")

    if resolved_token:
        payload = decode_token(resolved_token)
        if payload:
            tenant_slug = payload.get("tenant_slug") or payload.get("subdomain")
            tenant_id = payload.get("tenant_id")
            if tenant_slug:
                tenant = db.query(Tenant).filter(
                    Tenant.slug == tenant_slug,
                    Tenant.is_active == True,
                ).first()
                if tenant:
                    return tenant
            if tenant_id:
                tenant = db.query(Tenant).filter(
                    Tenant.id == tenant_id,
                    Tenant.is_active == True,
                ).first()
                if tenant:
                    return tenant

    raise HTTPException(
        status_code=400,
        detail="Tenant not identified. Use subdomain or X-Tenant-Slug header."
    )


async def get_tenant_db(
    request: Request,
    token: Optional[str] = Cookie(None, alias="grc_auth_token"),
    db: Session = Depends(get_db),
):
    """Yield a session bound to the tenant identified by the request.

    Per-database-per-tenant: the tenant slug routes us to a dedicated DB.
    """
    from starlette.concurrency import run_in_threadpool
    tenant = await run_in_threadpool(get_tenant_from_request, request, token, db)
    tenant_db = open_tenant_session(tenant.slug)
    tenant_db.info['tenant_schema'] = tenant.slug
    from ..db import release_after_endpoint
    release_after_endpoint(request, tenant_db)
    try:
        yield tenant_db
    finally:
        tenant_db.close()


def get_current_tenant_user(
    request: Request,
    token: Optional[str] = Cookie(None, alias="grc_auth_token"),
    tenant_db: Session = Depends(get_tenant_db)
) -> TenantUser:
    resolved_token = token
    if not resolved_token:
        auth_header = request.headers.get("authorization", "")
        if auth_header.startswith("Bearer "):
            resolved_token = auth_header[7:].strip() or None

    if not resolved_token:
        raise HTTPException(status_code=401, detail="Not authenticated")
    
    payload = decode_token(resolved_token)
    if not payload:
        raise HTTPException(status_code=401, detail="Invalid token")
    
    username = payload.get("sub")
    if not username:
        raise HTTPException(status_code=401, detail="Invalid token payload")
    
    user = tenant_db.query(TenantUser).filter(TenantUser.username == username).first()

    if not user:
        raise HTTPException(status_code=401, detail="User not found in this tenant")

    from ..services.ai_usage import bind_request_context
    bind_request_context(request, user)

    return user


def _ensure_default_roles(tenant_db: Session) -> None:
    """Make sure the tenant DB has the baseline 'Administrator' system role.
    Idempotent — only inserts when missing. Tenant DBs aren't pre-seeded
    with roles, so without this the role list is empty and there's no way
    to grant a user full admin rights through the UI."""
    admin_role = tenant_db.query(Role).filter(Role.name == "Administrator").first()
    if admin_role:
        return
    tenant_row = tenant_db.query(Tenant).first()
    tenant_db.add(Role(
        tenant_id=tenant_row.id if tenant_row else None,
        name="Administrator",
        description="Full system access. Assignees bypass per-permission checks.",
        is_system_role=True,
    ))
    tenant_db.commit()


def _get_or_create_permission(tenant_db: Session, perm_name: str) -> Optional[Permission]:
    """Look up a Permission row by name; create it from the static matrix shape
    (`module:submodule:action`) if missing. Tenant DBs aren't pre-seeded with
    Permission rows, so without this RolePermission rows can't be created and
    every newly-saved role ends up with 0 permissions."""
    perm = tenant_db.query(Permission).filter(Permission.name == perm_name).first()
    if perm:
        return perm
    parts = (perm_name or "").split(":")
    if len(parts) != 3 or not all(parts):
        return None
    module, submodule, action = parts
    perm = Permission(
        name=perm_name,
        resource=f"{module}:{submodule}",
        action=action,
    )
    tenant_db.add(perm)
    tenant_db.flush()  # populate perm.id for the immediate RolePermission insert
    return perm


def check_permission(user: TenantUser, tenant_db: Session, required_permission: str) -> bool:
    # Primary-contact bypass: the email registered as the tenant's primary
    # contact gets administrator-grade access without needing a UserRole row.
    # Mirrors auth_router.require_tenant_permission so admin endpoints work
    # for the founding admin before any RBAC is configured.
    tenant_row = tenant_db.query(Tenant).first()
    if (
        tenant_row
        and tenant_row.primary_contact_email
        and getattr(user, "email", None)
        and tenant_row.primary_contact_email.lower() == user.email.lower()
    ):
        return True

    user_roles = tenant_db.query(UserRole).filter(UserRole.user_id == user.id).all()
    if not user_roles:
        return False
    role_ids = [ur.role_id for ur in user_roles]

    admin_role = tenant_db.query(Role).filter(
        Role.id.in_(role_ids),
        Role.name == "Administrator",
    ).first()
    if admin_role:
        return True

    permission = tenant_db.query(Permission).filter(Permission.name == required_permission).first()
    if not permission:
        return False

    has_perm = tenant_db.query(RolePermission).filter(
        RolePermission.role_id.in_(role_ids),
        RolePermission.permission_id == permission.id,
    ).first()
    return has_perm is not None


def require_permission(permission: str):
    def permission_checker(
        user: TenantUser = Depends(get_current_tenant_user),
        tenant_db: Session = Depends(get_tenant_db)
    ):
        if not check_permission(user, tenant_db, permission):
            raise HTTPException(
                status_code=403,
                detail=f"Permission denied: {permission}"
            )
        return user
    return permission_checker


# ---------------------------------------------------------------------------
# AI usage analytics (tenant-local; never returns prompt or response content)
# ---------------------------------------------------------------------------

def _usage_filters(query, *, date_from=None, date_to=None, username=None,
                   module_key=None, feature_key=None, model=None, usage_status=None):
    if date_from:
        query = query.filter(AIUsageEvent.occurred_at >= date_from)
    if date_to:
        query = query.filter(AIUsageEvent.occurred_at <= date_to)
    if username:
        query = query.filter(AIUsageEvent.actor_username == username)
    if module_key:
        query = query.filter(AIUsageEvent.module_key == module_key)
    if feature_key:
        query = query.filter(AIUsageEvent.feature_key == feature_key)
    if model:
        query = query.filter(func.coalesce(AIUsageEvent.response_model, AIUsageEvent.requested_model) == model)
    if usage_status:
        query = query.filter(AIUsageEvent.status == usage_status)
    return query


def _usage_totals(query):
    row = query.with_entities(
        func.count(AIUsageEvent.id),
        func.coalesce(func.sum(AIUsageEvent.prompt_tokens), 0),
        func.coalesce(func.sum(AIUsageEvent.completion_tokens), 0),
        func.coalesce(func.sum(AIUsageEvent.total_tokens), 0),
        func.coalesce(func.sum(AIUsageEvent.cached_tokens), 0),
        func.coalesce(func.sum(AIUsageEvent.reasoning_tokens), 0),
        func.coalesce(func.sum(AIUsageEvent.estimated_cost), 0),
        func.count(func.distinct(AIUsageEvent.actor_username)),
        func.coalesce(func.sum(case((AIUsageEvent.status == "failed", 1), else_=0)), 0),
        func.coalesce(func.sum(case((AIUsageEvent.pricing_version.isnot(None), 1), else_=0)), 0),
    ).one()
    calls = int(row[0] or 0)
    failed = int(row[8] or 0)
    return {
        "calls": calls,
        "prompt_tokens": int(row[1] or 0),
        "completion_tokens": int(row[2] or 0),
        "total_tokens": int(row[3] or 0),
        "cached_tokens": int(row[4] or 0),
        "reasoning_tokens": int(row[5] or 0),
        "estimated_cost": float(row[6] or 0),
        "currency": "USD",
        "active_users": int(row[7] or 0),
        "failed_calls": failed,
        "failure_rate": round((failed / calls * 100), 2) if calls else 0.0,
        "cost_configured": bool(row[9]),
    }


@router.get("/ai-usage/summary")
def ai_usage_summary(
    date_from: Optional[datetime] = None,
    date_to: Optional[datetime] = None,
    username: Optional[str] = None,
    module_key: Optional[str] = None,
    feature_key: Optional[str] = None,
    model: Optional[str] = None,
    usage_status: Optional[str] = None,
    user: TenantUser = Depends(require_permission("admin:users:view")),
    tenant_db: Session = Depends(get_tenant_db),
):
    query = _usage_filters(
        tenant_db.query(AIUsageEvent), date_from=date_from, date_to=date_to,
        username=username, module_key=module_key, feature_key=feature_key,
        model=model, usage_status=usage_status,
    )
    return _usage_totals(query)


@router.get("/ai-usage/by-module")
def ai_usage_by_module(
    date_from: Optional[datetime] = None,
    date_to: Optional[datetime] = None,
    username: Optional[str] = None,
    user: TenantUser = Depends(require_permission("admin:users:view")),
    tenant_db: Session = Depends(get_tenant_db),
):
    query = _usage_filters(tenant_db.query(AIUsageEvent), date_from=date_from, date_to=date_to, username=username)
    rows = query.with_entities(
        AIUsageEvent.module_key,
        AIUsageEvent.feature_key,
        func.count(AIUsageEvent.id),
        func.coalesce(func.sum(AIUsageEvent.prompt_tokens), 0),
        func.coalesce(func.sum(AIUsageEvent.completion_tokens), 0),
        func.coalesce(func.sum(AIUsageEvent.total_tokens), 0),
        func.coalesce(func.sum(AIUsageEvent.estimated_cost), 0),
    ).group_by(AIUsageEvent.module_key, AIUsageEvent.feature_key).order_by(desc(func.sum(AIUsageEvent.total_tokens))).all()
    return [{
        "module_key": r[0], "feature_key": r[1], "calls": int(r[2] or 0),
        "prompt_tokens": int(r[3] or 0), "completion_tokens": int(r[4] or 0),
        "total_tokens": int(r[5] or 0), "estimated_cost": float(r[6] or 0),
    } for r in rows]


@router.get("/ai-usage/by-user")
def ai_usage_by_user(
    date_from: Optional[datetime] = None,
    date_to: Optional[datetime] = None,
    user: TenantUser = Depends(require_permission("admin:users:view")),
    tenant_db: Session = Depends(get_tenant_db),
):
    query = _usage_filters(tenant_db.query(AIUsageEvent), date_from=date_from, date_to=date_to)
    rows = query.with_entities(
        AIUsageEvent.actor_user_id, AIUsageEvent.actor_username,
        func.count(AIUsageEvent.id), func.coalesce(func.sum(AIUsageEvent.total_tokens), 0),
        func.coalesce(func.sum(AIUsageEvent.estimated_cost), 0),
    ).group_by(AIUsageEvent.actor_user_id, AIUsageEvent.actor_username).order_by(desc(func.sum(AIUsageEvent.total_tokens))).all()
    return [{"user_id": r[0], "username": r[1] or "System", "calls": int(r[2] or 0),
             "total_tokens": int(r[3] or 0), "estimated_cost": float(r[4] or 0)} for r in rows]


@router.get("/ai-usage/users/{user_id}")
def ai_usage_for_user(
    user_id: int,
    date_from: Optional[datetime] = None,
    date_to: Optional[datetime] = None,
    user: TenantUser = Depends(require_permission("admin:users:view")),
    tenant_db: Session = Depends(get_tenant_db),
):
    target = tenant_db.query(GRCUser).filter(GRCUser.id == user_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="User not found")
    query = _usage_filters(tenant_db.query(AIUsageEvent), date_from=date_from, date_to=date_to, username=target.username)
    modules = ai_usage_by_module(date_from, date_to, target.username, user, tenant_db)
    recent = query.order_by(AIUsageEvent.occurred_at.desc()).limit(100).all()
    return {
        "user": {"id": target.id, "username": target.username, "display_name": target.display_name, "email": target.email},
        "summary": _usage_totals(query),
        "modules": modules,
        "recent": [_serialize_ai_usage_event(event) for event in recent],
    }


def _serialize_ai_usage_event(event):
    return {
        "id": event.id, "occurred_at": event.occurred_at.isoformat() if event.occurred_at else None,
        "username": event.actor_username, "module_key": event.module_key,
        "feature_key": event.feature_key, "endpoint": event.endpoint,
        "provider": event.provider, "model": event.response_model or event.requested_model,
        "prompt_tokens": event.prompt_tokens, "completion_tokens": event.completion_tokens,
        "total_tokens": event.total_tokens, "estimated_cost": float(event.estimated_cost or 0),
        "status": event.status, "duration_ms": event.duration_ms,
        "operation_id": event.operation_id, "attempt_number": event.attempt_number,
    }


def _csv_safe(value):
    text_value = "" if value is None else str(value)
    return "'" + text_value if text_value.startswith(("=", "+", "-", "@", "\t", "\r")) else text_value


@router.get("/ai-usage/events")
def ai_usage_events(
    date_from: Optional[datetime] = None, date_to: Optional[datetime] = None,
    username: Optional[str] = None, module_key: Optional[str] = None,
    feature_key: Optional[str] = None, model: Optional[str] = None,
    usage_status: Optional[str] = None, skip: int = 0, limit: int = 100,
    user: TenantUser = Depends(require_permission("admin:users:view")),
    tenant_db: Session = Depends(get_tenant_db),
):
    limit = min(max(limit, 1), 500)
    query = _usage_filters(tenant_db.query(AIUsageEvent), date_from=date_from, date_to=date_to,
                           username=username, module_key=module_key, feature_key=feature_key,
                           model=model, usage_status=usage_status)
    total = query.count()
    items = query.order_by(AIUsageEvent.occurred_at.desc()).offset(max(skip, 0)).limit(limit).all()
    return {"total": total, "items": [_serialize_ai_usage_event(item) for item in items]}


@router.get("/ai-usage/export")
def export_ai_usage(
    date_from: Optional[datetime] = None, date_to: Optional[datetime] = None,
    username: Optional[str] = None, module_key: Optional[str] = None,
    user: TenantUser = Depends(require_permission("admin:users:view")),
    tenant_db: Session = Depends(get_tenant_db),
):
    rows = _usage_filters(tenant_db.query(AIUsageEvent), date_from=date_from, date_to=date_to,
                          username=username, module_key=module_key).order_by(AIUsageEvent.occurred_at.desc()).all()
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=[
        "occurred_at", "username", "module_key", "feature_key", "provider", "model",
        "prompt_tokens", "completion_tokens", "total_tokens", "estimated_cost",
        "status", "duration_ms", "operation_id", "attempt_number",
    ])
    writer.writeheader()
    for event in rows:
        data = _serialize_ai_usage_event(event)
        writer.writerow({key: _csv_safe(data.get(key)) for key in writer.fieldnames})
    return StreamingResponse(iter([output.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": "attachment; filename=ai-usage.csv"})


# ---------------------------------------------------------------------------
# Token-usage dashboard: consolidated overview + budget/quota config
# ---------------------------------------------------------------------------

@router.get("/ai-usage/overview")
def ai_usage_overview(
    range: str = "30d",
    user: TenantUser = Depends(require_permission("admin:users:view")),
    tenant_db: Session = Depends(get_tenant_db),
):
    from ..services.ai_usage_report import build_overview
    if range not in ("24h", "7d", "30d", "90d", "cycle"):
        range = "30d"
    return build_overview(tenant_db, range)


@router.get("/ai-usage/budgets")
def ai_usage_budgets(
    user: TenantUser = Depends(require_permission("admin:users:view")),
    tenant_db: Session = Depends(get_tenant_db),
):
    from ..services.ai_usage_report import budgets_payload
    return budgets_payload(tenant_db)


class ModuleBudgetIn(BaseModel):
    module_key: str
    monthly_budget: int = 0


class BudgetConfigUpdate(BaseModel):
    monthly_quota: Optional[int] = None
    blended_rate_per_million: Optional[float] = None
    billing_cycle_day: Optional[int] = None
    modules: Optional[List[ModuleBudgetIn]] = None


@router.put("/ai-usage/budgets")
def update_ai_usage_budgets(
    payload: BudgetConfigUpdate,
    user: TenantUser = Depends(require_permission("admin:organization:edit")),
    tenant_db: Session = Depends(get_tenant_db),
):
    from ..models import AITokenBudgetConfig, AIModuleBudget
    from ..services.ai_usage_report import get_or_create_config, budgets_payload

    cfg = get_or_create_config(tenant_db)
    if payload.monthly_quota is not None:
        cfg.monthly_quota = max(int(payload.monthly_quota), 0)
    if payload.blended_rate_per_million is not None:
        cfg.blended_rate_per_million = max(float(payload.blended_rate_per_million), 0)
    if payload.billing_cycle_day is not None:
        cfg.billing_cycle_day = min(max(int(payload.billing_cycle_day), 1), 28)
    cfg.updated_by = getattr(user, "username", None)

    if payload.modules is not None:
        existing = {b.module_key: b for b in tenant_db.query(AIModuleBudget).all()}
        for m in payload.modules:
            key = (m.module_key or "").strip()
            if not key:
                continue
            budget = max(int(m.monthly_budget or 0), 0)
            row = existing.get(key)
            if row:
                row.monthly_budget = budget
                row.updated_by = getattr(user, "username", None)
            else:
                tenant_db.add(AIModuleBudget(module_key=key, monthly_budget=budget,
                                             updated_by=getattr(user, "username", None)))
    tenant_db.commit()
    return budgets_payload(tenant_db)


class OrganizationProfileUpdate(BaseModel):
    name: Optional[str] = None
    legal_entity: Optional[str] = None
    industry: Optional[str] = None
    company_size: Optional[str] = None
    geography: Optional[str] = None
    regulatory_scope: Optional[str] = None
    primary_contact_name: Optional[str] = None
    primary_contact_email: Optional[str] = None
    primary_contact_phone: Optional[str] = None
    address: Optional[str] = None
    website: Optional[str] = None


class UserCreate(BaseModel):
    username: str
    email: EmailStr
    password: str
    display_name: Optional[str] = None
    role_ids: Optional[List[int]] = []


class UserUpdate(BaseModel):
    display_name: Optional[str] = None
    email: Optional[EmailStr] = None
    is_active: Optional[bool] = None
    role_ids: Optional[List[int]] = None
    # Admin-set password reset. Empty/None leaves the password unchanged.
    password: Optional[str] = None


class RoleCreate(BaseModel):
    name: str
    description: Optional[str] = None
    permission_names: List[str] = []


class RoleUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    permission_names: Optional[List[str]] = None


@router.get("/organization")
def get_organization_profile(
    user: TenantUser = Depends(require_permission("admin:organization:view")),
    tenant_db: Session = Depends(get_tenant_db)
):
    profile = tenant_db.query(OrganizationProfile).first()
    if not profile:
        return {"id": None, "name": "Not configured"}
    
    # OrganizationProfile is now an alias for the tenant's self-row in `grc_tenants`,
    # which doesn't carry the legacy address/website/logo_url/updated_at columns.
    # Use getattr with defaults so existing UI fields render as empty rather than 500.
    return {
        "id": profile.id,
        "name": profile.name,
        "legal_entity": profile.legal_entity,
        "industry": profile.industry,
        "company_size": profile.company_size,
        "geography": profile.geography,
        "regulatory_scope": profile.regulatory_scope,
        "primary_contact_name": profile.primary_contact_name,
        "primary_contact_email": profile.primary_contact_email,
        "primary_contact_phone": profile.primary_contact_phone,
        "address": getattr(profile, "address", None),
        "website": getattr(profile, "website", None),
        "logo_url": getattr(profile, "logo_url", None),
        "settings": getattr(profile, "settings", None),
        "created_at": profile.created_at.isoformat() if getattr(profile, "created_at", None) else None,
        "updated_at": profile.updated_at.isoformat() if getattr(profile, "updated_at", None) else None,
    }


@router.put("/organization")
def update_organization_profile(
    data: OrganizationProfileUpdate,
    user: TenantUser = Depends(require_permission("admin:organization:edit")),
    tenant_db: Session = Depends(get_tenant_db)
):
    profile = tenant_db.query(OrganizationProfile).first()
    if not profile:
        # Should never happen — provisioning inserts a self-row — but degrade gracefully.
        raise HTTPException(status_code=404, detail="Tenant profile not found")

    # Only assign fields that actually exist on the Tenant model (skip legacy
    # OrganizationProfile-only fields like address/website/logo_url).
    profile_columns = {c.name for c in profile.__table__.columns}
    for field, value in data.dict(exclude_unset=True).items():
        if field in profile_columns:
            setattr(profile, field, value)

    if "updated_at" in profile_columns:
        profile.updated_at = datetime.utcnow()
    tenant_db.commit()
    tenant_db.refresh(profile)

    return {"message": "Organization profile updated", "id": profile.id}


@router.get("/users")
def list_users(
    user: TenantUser = Depends(require_permission("admin:users:view")),
    tenant_db: Session = Depends(get_tenant_db)
):
    users = tenant_db.query(TenantUser).all()

    result = []
    for u in users:
        roles = tenant_db.query(Role).join(UserRole).filter(UserRole.user_id == u.id).all()
        
        result.append({
            "id": u.id,
            "username": u.username,
            "email": u.email,
            "display_name": u.display_name,
            "is_active": u.is_active,
            "created_at": u.created_at.isoformat() if u.created_at else None,
            "last_login": u.last_login.isoformat() if u.last_login else None,
            "roles": [{"id": r.id, "name": r.name} for r in roles]
        })
    return result


@router.get("/users/{user_id}")
def get_user(
    user_id: int,
    user: TenantUser = Depends(require_permission("admin:users:view")),
    tenant_db: Session = Depends(get_tenant_db)
):
    target_user = tenant_db.query(TenantUser).filter(TenantUser.id == user_id).first()
    if not target_user:
        raise HTTPException(status_code=404, detail="User not found")

    roles = tenant_db.query(Role).join(UserRole).filter(UserRole.user_id == target_user.id).all()
    
    return {
        "id": target_user.id,
        "username": target_user.username,
        "email": target_user.email,
        "display_name": target_user.display_name,
        "is_active": target_user.is_active,
        "created_at": target_user.created_at.isoformat() if target_user.created_at else None,
        "last_login": target_user.last_login.isoformat() if target_user.last_login else None,
        "roles": [{"id": r.id, "name": r.name} for r in roles]
    }


@router.post("/users", status_code=201)
def create_user(
    data: UserCreate,
    user: TenantUser = Depends(require_permission("admin:users:create")),
    tenant_db: Session = Depends(get_tenant_db),
    request: Request = None,
    db: Session = Depends(get_db)
):
    tenant = get_tenant_from_request(request, None, db)
    tenant_domain = get_tenant_email_domain(tenant)
    if tenant_domain and "@" in data.email:
        email_domain = data.email.split("@")[-1].lower().strip()
        if email_domain != tenant_domain:
            raise HTTPException(
                status_code=400,
                detail="User email domain must match the company domain"
            )
    local_tenant_id = tenant.id

    existing = tenant_db.query(TenantUser).filter(
        (TenantUser.username == data.username) | (TenantUser.email == data.email)
    ).first()

    if existing:
        raise HTTPException(status_code=400, detail="Username or email already exists")

    # Enforce this tenant's password complexity policy. The admin "Password
    # Policy" page writes the policy row that get_active_password_policy reads.
    from ..services.password_policy import get_active_password_policy, validate_password
    _pw_ok, _pw_err = validate_password(data.password, get_active_password_policy(tenant_db))
    if not _pw_ok:
        raise HTTPException(status_code=400, detail=_pw_err)

    new_user = TenantUser(
        username=data.username,
        email=data.email,
        password_hash=hash_password(data.password),
        display_name=data.display_name or data.username,
    )
    tenant_db.add(new_user)
    tenant_db.commit()
    tenant_db.refresh(new_user)

    for role_id in data.role_ids:
        role = tenant_db.query(Role).filter(Role.id == role_id).first()
        if role:
            user_role = UserRole(
                tenant_id=local_tenant_id,
                user_id=new_user.id,
                role_id=role_id,
                assigned_by=user.id,
            )
            tenant_db.add(user_role)
    tenant_db.commit()
    
    return {
        "message": "User created successfully",
        "user": {
            "id": new_user.id,
            "username": new_user.username,
            "email": new_user.email,
            "display_name": new_user.display_name
        }
    }


@router.put("/users/{user_id}")
def update_user(
    user_id: int,
    data: UserUpdate,
    user: TenantUser = Depends(require_permission("admin:users:edit")),
    tenant_db: Session = Depends(get_tenant_db),
    request: Request = None,
    db: Session = Depends(get_db)
):
    tenant = get_tenant_from_request(request, None, db)
    tenant_domain = get_tenant_email_domain(tenant)
    local_tenant_id = tenant.id

    target_user = tenant_db.query(TenantUser).filter(TenantUser.id == user_id).first()
    if not target_user:
        raise HTTPException(status_code=404, detail="User not found")

    if data.display_name is not None:
        target_user.display_name = data.display_name
    if data.email is not None:
        if tenant_domain and "@" in data.email:
            email_domain = data.email.split("@")[-1].lower().strip()
            if email_domain != tenant_domain:
                raise HTTPException(
                    status_code=400,
                    detail="User email domain must match the company domain"
                )
        existing = tenant_db.query(TenantUser).filter(
            TenantUser.email == data.email,
            TenantUser.id != user_id,
        ).first()
        if existing:
            raise HTTPException(status_code=400, detail="Email already in use")
        target_user.email = data.email
    if data.is_active is not None:
        target_user.is_active = data.is_active

    if data.password:
        from ..services.password_policy import get_active_password_policy, validate_password
        _pw_ok, _pw_err = validate_password(data.password, get_active_password_policy(tenant_db))
        if not _pw_ok:
            raise HTTPException(status_code=400, detail=_pw_err or "Password does not meet the tenant policy")
        target_user.password_hash = hash_password(data.password)

    if data.role_ids is not None:
        tenant_db.query(UserRole).filter(UserRole.user_id == user_id).delete()
        for role_id in data.role_ids:
            role = tenant_db.query(Role).filter(Role.id == role_id).first()
            if role:
                user_role = UserRole(
                    tenant_id=local_tenant_id,
                    user_id=user_id,
                    role_id=role_id,
                    assigned_by=user.id,
                )
                tenant_db.add(user_role)

    tenant_db.commit()
    return {"message": "User updated successfully"}


@router.delete("/users/{user_id}")
def delete_user(
    user_id: int,
    user: TenantUser = Depends(require_permission("admin:users:delete")),
    tenant_db: Session = Depends(get_tenant_db)
):
    if user_id == user.id:
        raise HTTPException(status_code=400, detail="Cannot delete your own account")

    target_user = tenant_db.query(TenantUser).filter(TenantUser.id == user_id).first()
    if not target_user:
        raise HTTPException(status_code=404, detail="User not found")
    
    tenant_db.delete(target_user)
    tenant_db.commit()
    
    return {"message": "User deleted successfully"}


@router.get("/roles")
def list_roles(
    user: TenantUser = Depends(require_permission("admin:users:view")),
    tenant_db: Session = Depends(get_tenant_db)
):
    _ensure_default_roles(tenant_db)
    roles = tenant_db.query(Role).all()

    result = []
    for role in roles:
        # Connector discovery once wrote a connected database's OWN roles
        # (pg_read_all_settings, pg_stat_scan_tables, 'DB Superuser', …) into
        # grc_roles tagged 'Imported from connector'. Those are Postgres roles,
        # not assignable app RBAC roles — keep them out of the role picker.
        if (role.description or "").strip() == "Imported from connector":
            continue

        perms = tenant_db.query(Permission).join(RolePermission).filter(
            RolePermission.role_id == role.id
        ).all()
        user_count = tenant_db.query(UserRole).filter(UserRole.role_id == role.id).count()

        # The Administrator role bypasses per-permission checks (grants *:*:*), so it
        # legitimately holds zero RolePermission rows. Flag it so the UI shows "full
        # access" instead of a misleading "0 permissions".
        bypasses_all = bool(role.is_system_role) and role.name == "Administrator"

        result.append({
            "id": role.id,
            "name": role.name,
            "description": role.description,
            "is_system_role": role.is_system_role,
            "bypasses_all": bypasses_all,
            "user_count": user_count,
            "permissions": [p.name for p in perms],
            "created_at": role.created_at.isoformat() if role.created_at else None
        })
    return result


@router.get("/roles/{role_id}")
def get_role(
    role_id: int,
    user: TenantUser = Depends(require_permission("admin:roles:view")),
    tenant_db: Session = Depends(get_tenant_db)
):
    role = tenant_db.query(Role).filter(Role.id == role_id).first()
    if not role:
        raise HTTPException(status_code=404, detail="Role not found")

    perms = tenant_db.query(Permission).join(RolePermission).filter(
        RolePermission.role_id == role.id
    ).all()
    
    return {
        "id": role.id,
        "name": role.name,
        "description": role.description,
        "is_system_role": role.is_system_role,
        "permissions": [p.name for p in perms],
        "created_at": role.created_at.isoformat() if role.created_at else None
    }


@router.post("/roles", status_code=201)
def create_role(
    data: RoleCreate,
    user: TenantUser = Depends(require_permission("admin:roles:create")),
    tenant_db: Session = Depends(get_tenant_db)
):
    local_tenant_id = (tenant_db.query(Tenant).first() or Tenant()).id

    existing = tenant_db.query(Role).filter(Role.name == data.name).first()
    if existing:
        raise HTTPException(status_code=400, detail="Role name already exists")

    role = Role(
        tenant_id=local_tenant_id,
        name=data.name,
        description=data.description,
        is_system_role=False,
    )
    tenant_db.add(role)
    tenant_db.commit()
    tenant_db.refresh(role)

    for perm_name in data.permission_names:
        perm = _get_or_create_permission(tenant_db, perm_name)
        if perm:
            rp = RolePermission(
                role_id=role.id,
                permission_id=perm.id,
            )
            tenant_db.add(rp)
    tenant_db.commit()

    return {"message": "Role created successfully", "role": {"id": role.id, "name": role.name}}


@router.put("/roles/{role_id}")
def update_role(
    role_id: int,
    data: RoleUpdate,
    user: TenantUser = Depends(require_permission("admin:roles:edit")),
    tenant_db: Session = Depends(get_tenant_db)
):
    role = tenant_db.query(Role).filter(Role.id == role_id).first()
    if not role:
        raise HTTPException(status_code=404, detail="Role not found")

    if role.is_system_role and role.name == "Administrator":
        raise HTTPException(status_code=400, detail="Cannot modify system Administrator role")

    local_tenant_id = (tenant_db.query(Tenant).first() or Tenant()).id

    if data.name is not None:
        existing = tenant_db.query(Role).filter(
            Role.name == data.name, Role.id != role_id
        ).first()
        if existing:
            raise HTTPException(status_code=400, detail="Role name already exists")
        role.name = data.name

    if data.description is not None:
        role.description = data.description

    if data.permission_names is not None:
        tenant_db.query(RolePermission).filter(RolePermission.role_id == role_id).delete()
        for perm_name in data.permission_names:
            perm = _get_or_create_permission(tenant_db, perm_name)
            if perm:
                rp = RolePermission(
                    role_id=role.id,
                    permission_id=perm.id,
                )
                tenant_db.add(rp)

    role.updated_at = datetime.utcnow()
    tenant_db.commit()

    return {"message": "Role updated successfully"}


@router.delete("/roles/{role_id}")
def delete_role(
    role_id: int,
    user: TenantUser = Depends(require_permission("admin:roles:delete")),
    tenant_db: Session = Depends(get_tenant_db)
):
    role = tenant_db.query(Role).filter(Role.id == role_id).first()
    if not role:
        raise HTTPException(status_code=404, detail="Role not found")

    if role.is_system_role:
        raise HTTPException(status_code=400, detail="Cannot delete system role")

    user_count = tenant_db.query(UserRole).filter(UserRole.role_id == role_id).count()
    if user_count > 0:
        raise HTTPException(status_code=400, detail=f"Role is assigned to {user_count} users. Unassign first.")
    
    tenant_db.delete(role)
    tenant_db.commit()
    
    return {"message": "Role deleted successfully"}


@router.get("/permissions")
def list_permissions(
    user: TenantUser = Depends(require_permission("admin:permissions:view")),
    tenant_db: Session = Depends(get_tenant_db)
):
    return get_all_permissions()


@router.get("/permissions/matrix")
def get_permissions_matrix(
    user: TenantUser = Depends(require_permission("admin:permissions:view")),
    tenant_db: Session = Depends(get_tenant_db)
):
    return get_permission_matrix_for_ui()


@router.get("/audit-logs")
def list_audit_logs(
    request: Request,
    limit: int = 100,
    offset: int = 0,
    action: Optional[str] = None,
    module: Optional[str] = None,
    user_id: Optional[int] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    # Interactive search (all optional, additive): free text, exact action, and counts under the same filters.
    search: Optional[str] = Query(None, max_length=200),
    action_eq: Optional[str] = Query(None, max_length=100),
    group_by: Optional[str] = Query(None, description="also return the top counts per action | module | user"),
    user: TenantUser = Depends(require_permission("admin:audit_logs:view")),
    tenant_db: Session = Depends(get_tenant_db),
    db: Session = Depends(get_db)
):
    tenant = get_tenant_from_request(request, db=db)

    query = db.query(GlobalAuditLog).filter(GlobalAuditLog.tenant_id == tenant.id)

    _GROUPS = {"action": GlobalAuditLog.action, "module": GlobalAuditLog.resource_type, "user": GlobalAuditLog.user_id}
    if group_by and group_by not in _GROUPS:
        raise HTTPException(status_code=400, detail="group_by must be one of: action, module, user")
    if action_eq:
        query = query.filter(GlobalAuditLog.action == action_eq)
    _text = (search or "").strip()
    if _text:
        from sqlalchemy import String as _Str, cast as _cast, or_ as _or
        _pat = "%" + _text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        _actors = db.query(GRCUser.id).filter(_or(GRCUser.display_name.ilike(_pat, escape="\\"), GRCUser.username.ilike(_pat, escape="\\")))
        query = query.filter(_or(
            GlobalAuditLog.action.ilike(_pat, escape="\\"),
            GlobalAuditLog.resource_type.ilike(_pat, escape="\\"),
            _cast(GlobalAuditLog.resource_id, _Str).ilike(_pat, escape="\\"),
            GlobalAuditLog.ip_address.ilike(_pat, escape="\\"),
            # the recorded request path, sentence, summary and actor name (not the whole JSON: user agents and payloads would match everything)
            *[func.json_extract_path_text(GlobalAuditLog.changes, _k).ilike(_pat, escape="\\") for _k in ("path", "detail", "summary", "actor_display")],
            GlobalAuditLog.user_id.in_(_actors),
        ))

    if action:
        query = query.filter(GlobalAuditLog.action.ilike(f"%{action}%"))
    if module:
        query = query.filter(GlobalAuditLog.resource_type.ilike(f"%{module}%"))
    if user_id:
        query = query.filter(GlobalAuditLog.user_id == user_id)

    if start_date:
        try:
            start_dt = datetime.strptime(start_date, "%Y-%m-%d")
            query = query.filter(GlobalAuditLog.timestamp >= start_dt)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid start_date format. Use YYYY-MM-DD")

    if end_date:
        try:
            end_dt = datetime.strptime(end_date, "%Y-%m-%d") + timedelta(days=1)
            query = query.filter(GlobalAuditLog.timestamp < end_dt)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid end_date format. Use YYYY-MM-DD")

    total = query.count()
    logs = query.order_by(GlobalAuditLog.timestamp.desc()).offset(offset).limit(limit).all()

    result = []
    for log in logs:
        log_user = None
        if log.user_id:
            log_user = db.query(GRCUser).filter(GRCUser.id == log.user_id).first()

        changes = log.changes if isinstance(log.changes, dict) else {}

        # Resolve display name: DB lookup → stored actor_display → stored actor → fallback
        if log_user:
            user_name = log_user.display_name or log_user.username
        else:
            user_name = (
                changes.get("actor_display")
                or changes.get("actor")
                or "Unknown User"
            )

        # Endpoints that journal their own transition store a ready-made
        # sentence in changes["detail"] (e.g. "Status changed from open to
        # closed") — prefer it over the generic builder.
        _detail = changes.get("detail")
        if isinstance(_detail, str) and _detail.strip():
            description = _detail.strip()
        else:
            description = _generate_audit_description(
                action=log.action,
                resource_type=log.resource_type,
                resource_id=log.resource_id,
                path=changes.get("path", ""),
                request_payload=changes.get("request"),
                field_changes=changes.get("field_changes"),
            )

        result.append({
            "id": log.id,
            "user_id": log.user_id,
            "user_name": user_name,
            "action": log.action,
            "resource_type": log.resource_type,
            "resource_id": log.resource_id,
            "description": description,
            "details": changes,
            "method": changes.get("method"),
            "path": changes.get("path"),
            "status_code": changes.get("status_code"),
            "duration_ms": changes.get("duration_ms"),
            "ip_address": log.ip_address,
            "timestamp": log.timestamp.isoformat() if log.timestamp else None
        })

    out = {"logs": result, "total": total}
    if group_by:
        from sqlalchemy import func as _fn
        _col = _GROUPS[group_by]
        _rows = query.with_entities(_col, _fn.count(GlobalAuditLog.id)).group_by(_col).order_by(_fn.count(GlobalAuditLog.id).desc()).limit(12).all()
        _names = {}
        if group_by == "user":
            _ids = [k for k, _ in _rows if k is not None]
            if _ids:
                _names = {u.id: (u.display_name or u.username) for u in db.query(GRCUser).filter(GRCUser.id.in_(_ids)).all()}
        out["groups"] = [
            {"key": "" if k is None else str(k), "label": (_names.get(k) or ("Unknown user" if k is None else f"User #{k}")) if group_by == "user" else (k or ""), "count": int(n)}
            for k, n in _rows
        ]
    return out


@router.get("/audit-logs/filters")
def get_audit_log_filters(
    request: Request,
    user: TenantUser = Depends(require_permission("admin:audit_logs:view")),
    tenant_db: Session = Depends(get_tenant_db),
    db: Session = Depends(get_db)
):
    tenant = get_tenant_from_request(request, db=db)

    base_query = db.query(GlobalAuditLog).filter(GlobalAuditLog.tenant_id == tenant.id)

    actions = [
        row[0] for row in base_query.with_entities(GlobalAuditLog.action).distinct().order_by(GlobalAuditLog.action).all()
        if row[0]
    ]
    modules = [
        row[0] for row in base_query.with_entities(GlobalAuditLog.resource_type).distinct().order_by(GlobalAuditLog.resource_type).all()
        if row[0]
    ]

    return {
        "actions": actions,
        "modules": modules,
        "date_presets": ["all", "today", "last_7_days", "last_30_days"],
    }


# ---------------------------------------------------------------------------
# Password / lockout policy
# ---------------------------------------------------------------------------
# Single-row-per-tenant `PasswordPolicy` rules. The admin page reads + writes
# these; the auth flow + middleware enforce them. All fields have safe
# defaults so a tenant with no row (or a partial row) still authenticates.

class _PasswordPolicyPayload(BaseModel):
    """All fields optional so the admin page can patch one at a time. We
    apply only the fields the caller actually supplied."""
    min_length: Optional[int] = None
    require_uppercase: Optional[bool] = None
    require_lowercase: Optional[bool] = None
    require_digit: Optional[bool] = None
    require_special: Optional[bool] = None
    lockout_threshold: Optional[int] = None
    lockout_minutes: Optional[int] = None
    session_idle_timeout_minutes: Optional[int] = None
    password_history_count: Optional[int] = None
    max_password_age_days: Optional[int] = None


def _serialize_policy(p) -> dict:
    return {
        "id": p.id,
        "min_length": p.min_length,
        "require_uppercase": p.require_uppercase,
        "require_lowercase": p.require_lowercase,
        "require_digit": p.require_digit,
        "require_special": p.require_special,
        "lockout_threshold": p.lockout_threshold,
        "lockout_minutes": p.lockout_minutes,
        "session_idle_timeout_minutes": p.session_idle_timeout_minutes,
        "password_history_count": p.password_history_count,
        "max_password_age_days": p.max_password_age_days,
        "updated_at": p.updated_at.isoformat() if getattr(p, "updated_at", None) else None,
    }


@router.get("/password-policy")
def get_password_policy(
    tenant_db: Session = Depends(get_tenant_db),
    user: GRCUser = Depends(require_auth),
):
    """Return the active password policy for this tenant (auto-creates the row
    on first call). Read-only for any authenticated user — UI uses this to
    render the password-strength meter on signup forms."""
    from ..services.password_policy import get_active_password_policy
    return _serialize_policy(get_active_password_policy(tenant_db))


@router.put("/password-policy")
def update_password_policy(
    payload: _PasswordPolicyPayload,
    tenant_db: Session = Depends(get_tenant_db),
    user: TenantUser = Depends(require_permission("admin:settings:edit")),  # was require_auth: any user could weaken the policy
):
    """Patch the password policy. Only superuser / org admin should reach
    this in practice; the frontend hides the page from other roles.

    Validation rules:
      - min_length 8..128 (NIST minimum 8; cap stops accidental DoS)
      - lockout_threshold 3..50, lockout_minutes 1..1440 (24h)
      - session_idle_timeout_minutes 5..1440
    """
    from ..models import PasswordPolicy as _PP
    from ..services.password_policy import get_active_password_policy

    policy = get_active_password_policy(tenant_db)
    # Defensive: get_active_password_policy might return the DEFAULT_POLICY
    # in-memory object if the table doesn't exist yet. Persist it so we have
    # something to update.
    if policy.id is None:
        try:
            new_row = _PP(
                min_length=policy.min_length,
                require_uppercase=policy.require_uppercase,
                require_lowercase=policy.require_lowercase,
                require_digit=policy.require_digit,
                require_special=policy.require_special,
                lockout_threshold=policy.lockout_threshold,
                lockout_minutes=policy.lockout_minutes,
                session_idle_timeout_minutes=policy.session_idle_timeout_minutes,
                password_history_count=policy.password_history_count,
                max_password_age_days=policy.max_password_age_days,
            )
            tenant_db.add(new_row)
            tenant_db.commit()
            tenant_db.refresh(new_row)
            policy = new_row
        except Exception:
            tenant_db.rollback()
            raise HTTPException(status_code=500, detail="Could not initialise password policy row")

    data = payload.dict(exclude_unset=True)

    # Range checks — clamp obviously-bad inputs with a 400 so the UI can show
    # the user which field is wrong.
    if "min_length" in data and not (8 <= data["min_length"] <= 128):
        raise HTTPException(status_code=400, detail="min_length must be between 8 and 128.")
    if "lockout_threshold" in data and not (3 <= data["lockout_threshold"] <= 50):
        raise HTTPException(status_code=400, detail="lockout_threshold must be between 3 and 50.")
    if "lockout_minutes" in data and not (1 <= data["lockout_minutes"] <= 24 * 60):
        raise HTTPException(status_code=400, detail="lockout_minutes must be between 1 and 1440.")
    if "session_idle_timeout_minutes" in data and not (5 <= data["session_idle_timeout_minutes"] <= 24 * 60):
        raise HTTPException(status_code=400, detail="session_idle_timeout_minutes must be between 5 and 1440.")

    for field, value in data.items():
        setattr(policy, field, value)

    try:
        tenant_db.commit()
        tenant_db.refresh(policy)
    except Exception:
        tenant_db.rollback()
        raise HTTPException(status_code=500, detail="Failed to save password policy.")

    return _serialize_policy(policy)


# ---------------------------------------------------------------------------
# Role members — drill-down for the "Role Management" page
# ---------------------------------------------------------------------------

@router.get("/roles/{role_id}/members")
def list_role_members(
    role_id: int,
    tenant_db: Session = Depends(get_tenant_db),
    user: TenantUser = Depends(require_permission("admin:roles:view")),  # was require_auth: leaked role membership to any user
):
    """Return the users assigned to this role, with assignment metadata.

    Used by the Role Management page to expand a role and show *who* has it.
    """
    role = tenant_db.query(Role).filter(Role.id == role_id).first()
    if not role:
        raise HTTPException(status_code=404, detail="Role not found")

    rows = (
        tenant_db.query(UserRole, TenantUser)
        .join(TenantUser, TenantUser.id == UserRole.user_id)
        .filter(UserRole.role_id == role_id)
        .order_by(UserRole.assigned_at.desc().nullslast(), TenantUser.email.asc())
        .all()
    )

    members = []
    for ur, u in rows:
        members.append({
            "user_id": u.id,
            "username": u.username,
            "email": u.email,
            "display_name": u.display_name,
            "is_active": bool(u.is_active),
            "assigned_at": ur.assigned_at.isoformat() if getattr(ur, "assigned_at", None) else None,
            "assigned_by_user_id": getattr(ur, "assigned_by", None),
            "user_role_id": ur.id,
        })

    return {
        "role_id": role.id,
        "role_name": role.name,
        "member_count": len(members),
        "members": members,
    }


# ────────────────────────────────────────────────────────────────────────
# Audit-log AI summary — Workflow/Audit-AI integration (v2)
# On-demand natural-language summary of an audit row, generated by OpenAI
# and cached inline at `changes.ai_summary` so each row is summarised at
# most once. Falls back to the template summary on any failure (missing
# key, rate limit, network) — the UI degrades gracefully.
# ────────────────────────────────────────────────────────────────────────
@router.post("/audit-logs/{log_id}/ai-summary")
def generate_audit_log_ai_summary(
    log_id: int,
    request: Request,
    force: bool = False,
    user: TenantUser = Depends(require_permission("admin:audit_logs:view")),
    db: Session = Depends(get_db),
):
    """Generate (or return cached) AI summary for one audit row.

    Cache behaviour: if `changes.ai_summary` is already set and `force=false`
    (default), returns the cached value. Otherwise calls OpenAI, persists
    the result back to `changes.ai_summary`, and returns it.

    Response shape: `{ai_summary, cached, fallback}`.
    `fallback=true` means OpenAI was unavailable (no key / error) and the
    caller should render the row's template `summary` instead.
    """
    from sqlalchemy.orm.attributes import flag_modified
    from ..audit_ai_summary import generate_ai_summary

    tenant = get_tenant_from_request(request, db=db)
    log = db.query(GlobalAuditLog).filter(
        GlobalAuditLog.id == log_id,
        GlobalAuditLog.tenant_id == tenant.id,
    ).first()
    if not log:
        raise HTTPException(status_code=404, detail="Audit log not found")

    changes = log.changes if isinstance(log.changes, dict) else {}

    if not force and changes.get("ai_summary"):
        return {"ai_summary": changes["ai_summary"], "cached": True, "fallback": False}

    # Resolve the actor display name so the prompt can use a human reference
    # rather than just a numeric user id.
    actor_display = None
    if log.user_id:
        u = db.query(GRCUser).filter(GRCUser.id == log.user_id).first()
        if u:
            actor_display = u.display_name or u.username
    if not actor_display:
        actor_display = changes.get("actor_display") or changes.get("actor") or "System"

    # Build the row dict consumed by the AI summary helper. The helper reads
    # straight off the dict (not the ORM model) so callers can synthesise
    # missing fields if needed.
    row_for_ai = {
        "user_name": actor_display,
        "actor_type": changes.get("actor_type", "user"),
        "action": log.action,
        "resource_type": log.resource_type,
        "resource_id": log.resource_id,
        "resource_name": changes.get("resource_name"),
        "method": changes.get("method"),
        "path": changes.get("path"),
        "status_code": changes.get("status_code"),
        "summary": changes.get("summary"),
        "request": changes.get("request"),
        "snapshot": changes.get("snapshot"),
        "field_diff": changes.get("field_diff"),
        "response_error": changes.get("response_error"),
    }

    ai_text = generate_ai_summary(row_for_ai)
    if not ai_text:
        # Graceful fallback — UI renders existing template summary.
        return {
            "ai_summary": changes.get("summary") or "",
            "cached": False,
            "fallback": True,
        }

    # Persist back into the audit row so subsequent opens are instant.
    changes["ai_summary"] = ai_text
    log.changes = changes
    flag_modified(log, "changes")
    db.commit()
    return {"ai_summary": ai_text, "cached": False, "fallback": False}
