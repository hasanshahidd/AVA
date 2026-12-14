"""Administration → Backups: a bank backs up ITS OWN data and uploaded files — never another bank's.

Any Administrator of the signed-in bank may use it. Every call is scoped to the bank the request is for
(request.state.tenant_slug, the same bank whose database authenticated the user): the list, the picker,
"Back up now" and every download only ever see that bank's own backups.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ...models import GRCUser, Role, UserRole, get_db
from ...rich_audit import write_rich_audit_log
from ...routers.auth_router import get_user_primary_tenant, require_auth
from . import service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/platform-backups", tags=["Administration — Backups"])

ADMIN_ROLE = "Administrator"


def _tenant_admin_slug(request: Request, user: GRCUser, db: Session):
    """The bank's slug when the user is one of ITS Administrators, else None."""
    slug = getattr(request.state, "tenant_slug", None)
    if not slug:
        return None
    tid = get_user_primary_tenant(user, db)
    is_admin = db.query(UserRole.id).join(Role, Role.id == UserRole.role_id).filter(
        UserRole.user_id == user.id, UserRole.tenant_id == tid, Role.name == ADMIN_ROLE).first() is not None
    return slug if is_admin else None


def require_tenant_admin(request: Request, user: GRCUser = Depends(require_auth), db: Session = Depends(get_db)) -> str:
    slug = _tenant_admin_slug(request, user, db)
    if not slug:
        raise HTTPException(status_code=403, detail="Backups are run by this bank's Administrators.")
    return slug


def _audit(db: Session, request: Request, user: GRCUser, action: str, backup_id: str, summary: str) -> None:
    write_rich_audit_log(db=db, tenant_id=get_user_primary_tenant(user, db), user_id=user.id, action=action,
                         resource_type="tenant_backup", resource_name=backup_id, summary=summary,
                         ip_address=request.client.host if request.client else None)


@router.get("/access")
def backup_access(request: Request, user: GRCUser = Depends(require_auth), db: Session = Depends(get_db)) -> Dict[str, bool]:
    """Whether to show Backups in the Administration menu (never a 403, so the menu can ask quietly)."""
    return {"allowed": _tenant_admin_slug(request, user, db) is not None}


@router.get("")
def list_tenant_backups(tenant: str = Depends(require_tenant_admin)) -> Dict[str, Any]:
    return {"backups": service.list_backups(tenant), "settings": service.settings_view(tenant)}


class BackupChoice(BaseModel):
    data: bool = True    # this bank's database
    files: bool = True   # the files this bank uploaded
    data_areas: Optional[List[str]] = None   # only these parts of the app keep their rows (None = all)
    file_areas: Optional[List[str]] = None   # only the files of these parts of the app (None = all)


@router.get("/options")
def tenant_backup_options(tenant: str = Depends(require_tenant_admin)) -> Dict[str, Any]:
    return service.backup_options(tenant)


def _what(sel: Dict[str, Any]) -> str:
    def part(label: str, on: bool, areas: Optional[List[str]]) -> str:
        if not on:
            return ""
        return label if areas is None else f"{label} ({', '.join(service.AREA_LABELS[a] for a in areas)})"
    return " and ".join(p for p in (part("the data", sel["data"], sel["data_areas"]),
                                     part("the uploaded files", sel["files"], sel["file_areas"])) if p)


@router.post("", status_code=202)
def start_tenant_backup(request: Request, body: BackupChoice = BackupChoice(),
                        tenant: str = Depends(require_tenant_admin),
                        user: GRCUser = Depends(require_auth), db: Session = Depends(get_db)) -> Dict[str, Any]:
    from .tasks import run_platform_backup

    try:
        st = service.start_backup(tenant, trigger="manual", by=user.email or user.username,
                                  data=body.data, files=body.files,
                                  data_areas=body.data_areas, file_areas=body.file_areas)
    except service.AlreadyRunning as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except service.BackupError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    try:
        run_platform_backup.apply_async(args=[tenant, st["id"]], queue="parsing")
    except Exception:  # noqa: BLE001 — no worker reachable: free the slot and say so
        logger.exception("tenant backup: could not queue %s/%s", tenant, st["id"])
        service.release_lock(tenant, st["id"])
        service._update(st, status="failed", step="Failed", error="Could not reach the background worker.")
        raise HTTPException(status_code=503, detail="The background worker is not reachable, so the backup could not start.")
    _audit(db, request, user, "tenant_backup.start", st["id"], f"Started a backup of {_what(st['selection'])}")
    return st


@router.get("/{backup_id}")
def get_tenant_backup(backup_id: str, tenant: str = Depends(require_tenant_admin)) -> Dict[str, Any]:
    try:
        st = service.read_status(tenant, backup_id)
    except service.BackupError:
        st = None
    if not st:
        raise HTTPException(status_code=404, detail="No such backup.")
    return service._with_liveness(st)


@router.get("/{backup_id}/download")
def download_tenant_backup(backup_id: str, request: Request, tenant: str = Depends(require_tenant_admin),
                           user: GRCUser = Depends(require_auth), db: Session = Depends(get_db)):
    try:
        path = service.archive_path(tenant, backup_id)
    except service.BackupError:
        path = None
    if not path:
        raise HTTPException(status_code=404, detail="This backup is not available to download.")
    _audit(db, request, user, "tenant_backup.download", backup_id, "Downloaded a backup")
    return FileResponse(path, media_type="application/x-tar", filename=f"{tenant}-{path.name}")
