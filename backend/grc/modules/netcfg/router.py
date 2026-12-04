"""Network config backup & compliance API (IT Asset Inventory -> Network map -> Configs)."""
from __future__ import annotations

from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func
from sqlalchemy.orm import Session

from grc.models import GRCUser, get_db
from grc.routers.auth_router import get_user_tenants, require_auth, require_tenant_permission

from . import rules, service

router = APIRouter(prefix="/netcfg", tags=["Network config backup"],
                   dependencies=[Depends(require_tenant_permission("assets:asset_inventory:view"))])
_require_execute = require_tenant_permission("compliance:discover:execute")   # back up now


def _tids(db: Session, user: GRCUser) -> List[int]:
    t = get_user_tenants(user, db)
    if not t:
        raise HTTPException(400, "Tenant context required")
    return t


def _iso(d) -> Any:
    return d.isoformat() + "Z" if d else None


def _version(v, with_content: bool = False) -> Dict[str, Any]:
    out = {"id": v.id, "asset_id": v.asset_id, "driver": v.driver, "captured_at": _iso(v.captured_at), "lines": v.lines,
           "added": v.added, "removed": v.removed, "change": v.change, "ticket": v.ticket, "alarm_id": v.alarm_id,
           "score": v.score, "trigger": v.trigger,
           "failed": sum(1 for r in v.compliance or [] if r.get("status") == "fail")}
    if with_content:
        out["content"] = v.content
    return out


def _get_version(db: Session, user: GRCUser, version_id: int):
    from grc.models import NetConfigVersion
    v = db.get(NetConfigVersion, version_id)
    if v is None or v.tenant_id not in _tids(db, user):
        raise HTTPException(404, "Config version not found")
    return v


@router.get("/devices")
def devices(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """Every firewall / router / switch in the inventory with its backup state (devices without an SSH login too,
    so it is clear what is missing)."""
    from grc.models import NetConfigDevice, NetConfigVersion
    tid = _tids(db, current_user)[0]
    logins = {aid: c.connection_name for aid, (c, _) in service.ssh_logins(db, tid).items()}
    rows = {d.asset_id: d for d in db.query(NetConfigDevice).filter(NetConfigDevice.tenant_id == tid).all()}
    counts = dict(db.query(NetConfigVersion.asset_id, func.count(NetConfigVersion.id))
                  .filter(NetConfigVersion.tenant_id == tid).group_by(NetConfigVersion.asset_id).all())
    newest = {v.asset_id: v for v in db.query(NetConfigVersion).filter(NetConfigVersion.id.in_(
        db.query(func.max(NetConfigVersion.id)).filter(NetConfigVersion.tenant_id == tid)
        .group_by(NetConfigVersion.asset_id).scalar_subquery())).all()}
    last_change = {}
    for aid, ch in db.query(NetConfigVersion.asset_id, NetConfigVersion.change).filter(
            NetConfigVersion.tenant_id == tid, NetConfigVersion.change != "baseline").order_by(NetConfigVersion.id).all():
        last_change[aid] = ch
    out = []
    for a in service.network_assets(db, tid):
        d, v = rows.get(a.id), newest.get(a.id)
        out.append({
            "asset_id": a.id, "name": a.name, "ip": a.ip_address, "vendor": a.vendor or a.manufacturer,
            "driver": (d.driver if d and d.driver else service.driver_for(db, tid, a).key),
            "login": logins.get(a.id), "versions": counts.get(a.id, 0),
            "last_backup": _iso(d.last_ok_at) if d else None, "last_attempt": _iso(d.last_attempt_at) if d else None,
            "last_error": d.last_error if d else None, "last_change": _iso(d.last_change_at) if d else None,
            "last_change_status": last_change.get(a.id), "score": v.score if v else None,
            "failed": sum(1 for r in (v.compliance if v else []) or [] if r.get("status") == "fail"),
        })
    return {"items": out}


@router.get("/devices/{asset_id}")
def device(asset_id: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """Version history (newest first) and the compliance results of the newest version, with explanations."""
    from grc.models import ITAsset, NetConfigVersion
    tid = _tids(db, current_user)[0]
    a = db.get(ITAsset, asset_id)
    if a is None or a.tenant_id != tid:
        raise HTTPException(404, "Device not found")
    versions = (db.query(NetConfigVersion).filter(NetConfigVersion.tenant_id == tid, NetConfigVersion.asset_id == asset_id)
                .order_by(NetConfigVersion.id.desc()).limit(500).all())
    comp = [{**r, **rules.describe(r["rule"])} for r in (versions[0].compliance if versions else [])]
    comp.sort(key=lambda r: (r["status"] != "fail", {"high": 0, "medium": 1, "low": 2}.get(r.get("severity") or "", 3)))
    return {"asset": {"id": a.id, "name": a.name, "ip": a.ip_address}, "versions": [_version(v) for v in versions],
            "compliance": comp, "score": versions[0].score if versions else None}


@router.get("/versions/{version_id}")
def version(version_id: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    return _version(_get_version(db, current_user, version_id), with_content=True)


@router.get("/diff")
def diff(from_id: int = Query(...), to_id: int = Query(...), db: Session = Depends(get_db),
         current_user: GRCUser = Depends(require_auth)):
    a, b = _get_version(db, current_user, from_id), _get_version(db, current_user, to_id)
    if a.asset_id != b.asset_id:
        raise HTTPException(422, "Both versions must belong to the same device")
    return service.diff(a.content, b.content, f"version {a.id} ({a.captured_at:%Y-%m-%d %H:%M})",
                        f"version {b.id} ({b.captured_at:%Y-%m-%d %H:%M})")


@router.post("/devices/{asset_id}/backup", dependencies=[Depends(_require_execute)])
def backup_one(asset_id: int, db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    from grc.models import ITAsset
    tid = _tids(db, current_user)[0]
    a = db.get(ITAsset, asset_id)
    if a is None or a.tenant_id != tid:
        raise HTTPException(404, "Device not found")
    return service.backup_asset(db, tid, a, service.ssh_logins(db, tid).get(a.id), trigger="manual")


@router.post("/backup", dependencies=[Depends(_require_execute)])
def backup_all(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    """Back up every network device with an SSH login now (the schedule does it daily)."""
    return service.backup_tenant(db, _tids(db, current_user)[0], trigger="manual")
