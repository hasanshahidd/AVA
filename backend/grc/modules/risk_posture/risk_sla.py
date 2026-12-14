"""Risk-level SLA: how many days an asset may stay at a risk level (or worse) before it is overdue.

Settings live in Tenant.settings["risk_sla"]: {"enabled": bool, "days": {"severe": n, "elevated": n, "watch": n}}
(None = no deadline for that level; "contained" never has one). Edited on Administration > Risk scoring > SLA,
Administrator only, audited. GET/PUT /risk-posture/sla.

The clock: an asset's "since" is the first day of its unbroken run at its current level or worse, read from the
daily risk snapshots (grc_asset_risk_snapshots, written by compute_tenant_posture and the daily snapshot task).
due = since + the level's days; overdue once today is past due. Getting better (a lower level) restarts the clock
at that level; getting worse keeps the original start, because the asset was never brought down.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Dict, Iterable, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from grc.models import GRCUser, Tenant, get_db
from grc.routers.auth_router import get_user_primary_tenant, require_auth

SETTINGS_KEY = "risk_sla"
LEVELS = ("watch", "elevated", "severe")              # levels that can have a deadline, least to most severe
RANK = {"contained": 0, "watch": 1, "elevated": 2, "severe": 3}
DEFAULT = {"enabled": True, "days": {"severe": 7, "elevated": 30, "watch": 90}}
MAX_DAYS = 3650
LOOKBACK_DAYS = 400                                     # snapshots older than this are not read


def validate(raw: Any) -> Dict[str, Any]:
    """A full, clean settings object from admin input. Raises ValueError on anything unexpected."""
    if not isinstance(raw, dict):
        raise ValueError("SLA settings must be an object")
    unknown = set(raw) - {"enabled", "days"}
    if unknown:
        raise ValueError(f"unknown key '{sorted(unknown)[0]}'")
    enabled = raw.get("enabled", DEFAULT["enabled"])
    if not isinstance(enabled, bool):
        raise ValueError("enabled must be true or false")
    days_in = raw.get("days", DEFAULT["days"])
    if not isinstance(days_in, dict):
        raise ValueError("days must be an object")
    bad = set(days_in) - set(LEVELS)
    if bad:
        raise ValueError(f"unknown risk level '{sorted(bad)[0]}'")
    days: Dict[str, Optional[int]] = {}
    for lv in LEVELS:
        v = days_in.get(lv, DEFAULT["days"][lv])
        if v is None:
            days[lv] = None
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)) or int(v) != v or not 1 <= v <= MAX_DAYS:
            raise ValueError(f"days for '{lv}' must be a whole number from 1 to {MAX_DAYS}, or empty for no deadline")
        days[lv] = int(v)
    return {"enabled": enabled, "days": days}


def resolve(db: Session, tenant_id: int) -> Dict[str, Any]:
    """The tenant's settings, or the defaults (also when the stored copy no longer validates)."""
    t = db.query(Tenant).filter(Tenant.id == tenant_id).first()
    raw = ((t.settings or {}) if t else {}).get(SETTINGS_KEY)
    try:
        return validate(raw) if raw is not None else validate(DEFAULT)
    except ValueError:
        return validate(DEFAULT)


def _band(row: Dict[str, Any]) -> Optional[str]:
    b = row.get("band")
    return (b.get("label") if isinstance(b, dict) else b) or None


def sla_status(db: Session, tenant_id: int, rows: Iterable[Dict[str, Any]], cfg: Optional[Dict[str, Any]] = None,
               today: Optional[date] = None) -> Dict[int, Dict[str, Any]]:
    """{asset id: {level, since, days_allowed, due, days_left, overdue}} for the rows (id + band) whose level has a
    deadline. Empty when the SLA is off."""
    from grc.models import AssetRiskSnapshot
    cfg = cfg or resolve(db, tenant_id)
    today = today or date.today()
    if not cfg["enabled"]:
        return {}
    want = {r["id"]: _band(r) for r in rows if r.get("id") is not None and cfg["days"].get(_band(r) or "")}
    if not want:
        return {}
    snaps: Dict[int, List[Any]] = {}
    for s in (db.query(AssetRiskSnapshot.asset_id, AssetRiskSnapshot.snapshot_date, AssetRiskSnapshot.band)
              .filter(AssetRiskSnapshot.tenant_id == tenant_id, AssetRiskSnapshot.asset_id.in_(list(want)),
                      AssetRiskSnapshot.snapshot_date >= today - timedelta(days=LOOKBACK_DAYS))
              .order_by(AssetRiskSnapshot.asset_id, AssetRiskSnapshot.snapshot_date.desc())):
        snaps.setdefault(s.asset_id, []).append(s)
    out: Dict[int, Dict[str, Any]] = {}
    for aid, level in want.items():
        rank, since = RANK[level], today
        # shortcut: a day with no snapshot (nobody opened Risk Posture and the daily task did not run) counts as
        # unchanged; good while the daily snapshot task runs, read the scores themselves if that ever stops
        for s in snaps.get(aid, []):
            if RANK.get(s.band or "", -1) < rank:
                break
            since = s.snapshot_date
        allowed = cfg["days"][level]
        due = since + timedelta(days=allowed)
        left = (due - today).days
        out[aid] = {"level": level, "since": since.isoformat(), "days_allowed": allowed, "due": due.isoformat(),
                    "days_left": left, "overdue": left < 0}
    return out


# ─── API: /risk-posture/sla ─────────────────────────────────────────────────────

router = APIRouter(prefix="/sla")


class SlaBody(BaseModel):
    config: Dict[str, Any]


@router.get("")
def get_sla(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    from .telemetry_router import _is_admin
    tenant_id = get_user_primary_tenant(current_user, db)
    t = db.query(Tenant).filter(Tenant.id == tenant_id).first()
    return {"config": resolve(db, tenant_id), "defaults": validate(DEFAULT),
            "is_custom": bool(t and (t.settings or {}).get(SETTINGS_KEY) is not None), "can_edit": _is_admin(db, current_user)}


@router.put("")
def put_sla(body: SlaBody, request: Request, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """Save the risk-level SLA. Administrator only, validated, audited."""
    from .telemetry_router import _is_admin
    tenant_id = get_user_primary_tenant(current_user, db)
    if not _is_admin(db, current_user):
        raise HTTPException(403, "Only Tenant Administrators can change the risk SLA.")
    try:
        cfg = validate(body.config)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    tenant = db.query(Tenant).filter(Tenant.id == tenant_id).first()
    if not tenant:
        raise HTTPException(404, "Tenant not found")
    before = resolve(db, tenant_id)
    tenant.settings = {**(tenant.settings or {}), SETTINGS_KEY: cfg}
    from grc.rich_audit import write_rich_audit_log
    request.state.audit_explicit = True
    write_rich_audit_log(
        db=db, tenant_id=tenant_id, user_id=current_user.id, action="update", resource_type="risk_sla",
        resource_name="Risk-level SLA", resource_url="/admin/risk-scoring",
        summary="Changed the risk-level SLA", before=before, after=cfg,
        ip_address=request.client.host if request.client else None,
    )
    db.commit()
    return {"config": cfg, "is_custom": True}
