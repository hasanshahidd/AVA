"""Connector-telemetry endpoints under /risk-posture/telemetry (mounted by risk_posture/router.py, so
they carry its `erm:risks:view` gate). Saving is Administrator-only, the same rule as PUT /weights."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from grc.models import GRCUser, ITAsset, Tenant, get_db
from grc.routers.auth_router import get_user_primary_tenant, require_auth

from . import telemetry as tel

router = APIRouter(prefix="/telemetry")

PREVIEW_ASSETS = 5
PREVIEW_MAX = 10


def _is_admin(db: Session, user: GRCUser) -> bool:
    from grc.models import Role, UserRole
    return db.query(Role.id).join(UserRole, UserRole.role_id == Role.id).filter(
        UserRole.user_id == user.id, Role.name == "Administrator").first() is not None


def _owner_scope(db: Session, user: GRCUser, tenant_id: int) -> Optional[int]:
    from .router import _is_owner_scoped
    return user.id if _is_owner_scoped(user, tenant_id, db) else None


def _stored(db: Session, tenant_id: int) -> Optional[Dict[str, Any]]:
    t = db.query(Tenant).filter(Tenant.id == tenant_id).first()
    return ((t.settings or {}) if t else {}).get("risk_telemetry")


@router.get("/summary")
def get_summary(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """The Telemetry card: coverage by source, assets measured / stale / not measured, top drivers,
    the per-asset rows and the records behind them (one basis for every number and its drill)."""
    tenant_id = get_user_primary_tenant(current_user, db)
    return tel.tenant_summary(db, tenant_id, owner_id=_owner_scope(db, current_user, tenant_id))


@router.get("/config")
def get_config(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    tenant_id = get_user_primary_tenant(current_user, db)
    cat = tel.catalog()
    providers = tel._providers_by_category()
    # Connector-field factors are offered only for connectors this tenant has connected.
    from grc.models import IntegrationConnection
    mine = {p for (p,) in db.query(IntegrationConnection.integration_type)
            .filter(IntegrationConnection.tenant_id == tenant_id).distinct()}
    cat = {ck: {**c, "factors": {fk: f for fk, f in c["factors"].items() if f.get("kind") != "field" or f["provider"] in mine}}
           for ck, c in cat.items()}
    return {
        "config": tel.resolve_config(db, tenant_id),
        "defaults": tel.default_config(cat),
        "is_custom": _stored(db, tenant_id) is not None,
        "can_edit": _is_admin(db, current_user),
        "catalog": {ck: {"label": c["label"], "providers": providers.get(ck, []),
                         "factors": {fk: {k: f[k] for k in ("label", "source", "points")} for fk, f in c["factors"].items()}}
                    for ck, c in cat.items()},
    }


class ConfigBody(BaseModel):
    config: Dict[str, Any]


@router.put("/config")
def put_config(body: ConfigBody, request: Request, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """Save this tenant's telemetry weights. Administrator only; unknown keys and out-of-range values are rejected; audited."""
    tenant_id = get_user_primary_tenant(current_user, db)
    if not _is_admin(db, current_user):
        raise HTTPException(403, "Only Tenant Administrators can change risk weights.")
    try:
        cfg = tel.validate_config(body.config)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    tenant = db.query(Tenant).filter(Tenant.id == tenant_id).first()
    if not tenant:
        raise HTTPException(404, "Tenant not found")
    before = tel.resolve_config(db, tenant_id)
    settings = dict(tenant.settings or {})
    settings["risk_telemetry"] = cfg
    tenant.settings = settings
    from grc.rich_audit import write_rich_audit_log
    request.state.audit_explicit = True   # this row replaces the generic middleware row
    # the audit writer only attaches its row: it must be in the session BEFORE the commit, so the change
    # and its audit record are saved together
    write_rich_audit_log(
        db=db, tenant_id=tenant_id, user_id=current_user.id, action="update", resource_type="risk_telemetry_weights",
        resource_name="Connector telemetry weights", resource_url="/risk-posture",
        summary="Changed the connector-telemetry risk weights", before=before, after=cfg,
        ip_address=request.client.host if request.client else None,
    )
    db.commit()
    return {"config": cfg, "is_custom": True}


class PreviewBody(BaseModel):
    config: Dict[str, Any]
    asset_ids: Optional[List[int]] = Field(default=None, max_length=PREVIEW_MAX)


@router.post("/preview")
def preview(body: PreviewBody, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """Score a few assets with the saved weights and with the proposed ones. Read-only: nothing is saved."""
    from . import service
    tenant_id = get_user_primary_tenant(current_user, db)
    try:
        proposed = tel.validate_config(body.config)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    saved = tel.resolve_config(db, tenant_id)
    assets: List[ITAsset] = tel.inventory_assets(db, tenant_id, _owner_scope(db, current_user, tenant_id))
    if body.asset_ids:
        want = set(body.asset_ids)
        assets = [a for a in assets if a.id in want]
    else:
        # the assets the change can move: those carrying telemetry, most records first
        index = tel.load_index(db, tenant_id)
        assets = sorted(assets, key=lambda a: (-len(index["by_asset"].get(a.id, [])), a.id))[:PREVIEW_ASSETS]
    rows = []
    for a in assets:
        base = service._compute_asset_risk_base(db, tenant_id, a, persist=False)
        cur = tel.with_telemetry(db, tenant_id, a, base, saved)
        new = tel.with_telemetry(db, tenant_id, a, base, proposed)
        pts = lambda r: (r.get("contributions") or {}).get("telemetry", 0.0) if r["telemetry"]["counted"] else None  # noqa: E731
        rows.append({
            "id": a.id, "name": a.name, "base_score": base.get("score"), "telemetry_state": cur["telemetry"]["state"],
            "current": {"score": cur.get("score"), "band": (cur.get("band") or {}).get("label"), "telemetry_points": pts(cur)},
            "proposed": {"score": new.get("score"), "band": (new.get("band") or {}).get("label"), "telemetry_points": pts(new)},
            "delta": None if cur.get("score") is None or new.get("score") is None else round(new["score"] - cur["score"], 1),
        })
    return {"assets": rows}
