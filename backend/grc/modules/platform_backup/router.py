"""Administration → Backups: back up the whole platform (every tenant's database and every uploaded file).

Only Administrators of the operator tenant (CAIVA_OPERATOR_TENANT, else the first tenant) may use it:
an archive holds every bank's data, so a bank's own Administrator never sees or downloads one.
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


def _is_platform_admin(request: Request, user: GRCUser, db: Session) -> bool:
    slug = getattr(request.state, "tenant_slug", None)
    if not slug or slug != service.operator_tenant_slug():
        return False
    tid = get_user_primary_tenant(user, db)
    return db.query(UserRole.id).join(Role, Role.id == UserRole.role_id).filter(
        UserRole.user_id == user.id, UserRole.tenant_id == tid, Role.name == ADMIN_ROLE).first() is not None


def require_platform_admin(request: Request, user: GRCUser = Depends(require_auth), db: Session = Depends(get_db)) -> GRCUser:
    if not _is_platform_admin(request, user, db):
        raise HTTPException(status_code=403, detail="Platform backups are run by the platform operator's Administrators.")
    return user


def _audit(db: Session, request: Request, user: GRCUser, action: str, backup_id: str, summary: str) -> None:
    write_rich_audit_log(db=db, tenant_id=get_user_primary_tenant(user, db), user_id=user.id, action=action,
                         resource_type="platform_backup", resource_name=backup_id, summary=summary,
                         ip_address=request.client.host if request.client else None)


@router.get("/access")
def backup_access(request: Request, user: GRCUser = Depends(require_auth), db: Session = Depends(get_db)) -> Dict[str, bool]:
    """Whether to show Backups in the Administration menu (never a 403, so the menu can ask quietly)."""
    return {"allowed": _is_platform_admin(request, user, db)}


@router.get("")
def list_platform_backups(_user: GRCUser = Depends(require_platform_admin)) -> Dict[str, Any]:
    return {"backups": service.list_backups(), "settings": service.settings_view()}


class BackupChoice(BaseModel):
    databases: Optional[List[str]] = None   # None = every database
    files: bool = True


@router.get("/options")
def platform_backup_options(_user: GRCUser = Depends(require_platform_admin)) -> Dict[str, Any]:
    return service.backup_options()


@router.post("", status_code=202)
def start_platform_backup(request: Request, body: Optional[BackupChoice] = None,
                          user: GRCUser = Depends(require_platform_admin),
                          db: Session = Depends(get_db)) -> Dict[str, Any]:
    from .tasks import run_platform_backup

    choice = body or BackupChoice()
    only = None
    if choice.databases is not None:
        known = {n for n, _ in service.databases()}
        unknown = sorted(set(choice.databases) - known)
        if unknown:
            raise HTTPException(status_code=400, detail=f"Unknown database: {', '.join(unknown)}")
        only = None if set(choice.databases) == known else sorted(set(choice.databases))
    try:
        st = service.start_backup(trigger="manual", by=user.email or user.username, only=only, files=choice.files)
    except service.AlreadyRunning as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except service.BackupError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    try:
        run_platform_backup.apply_async(args=[st["id"]], queue="parsing")
    except Exception as exc:  # noqa: BLE001 — no worker reachable: free the slot and say so
        logger.exception("platform backup: could not queue %s", st["id"])
        service.release_lock(st["id"])
        service._update(st, status="failed", step="Failed", error="Could not reach the background worker.")
        raise HTTPException(status_code=503, detail="The background worker is not reachable, so the backup could not start.")
    _audit(db, request, user, "platform_backup.start", st["id"], ("Started a full platform backup (all databases and uploaded files)" if st.get("scope") == "full" else
            f"Started a partial platform backup: {', '.join(only or ['all databases']) if only != [] else 'no databases'}"
            f"{' + uploaded files' if choice.files else ''}"))
    return st


@router.get("/{backup_id}")
def get_platform_backup(backup_id: str, _user: GRCUser = Depends(require_platform_admin)) -> Dict[str, Any]:
    try:
        st = service.read_status(backup_id)
    except service.BackupError:
        st = None
    if not st:
        raise HTTPException(status_code=404, detail="No such backup.")
    return service._with_liveness(st)


@router.get("/{backup_id}/download")
def download_platform_backup(backup_id: str, request: Request, user: GRCUser = Depends(require_platform_admin),
                             db: Session = Depends(get_db)):
    try:
        path = service.archive_path(backup_id)
    except service.BackupError:
        path = None
    if not path:
        raise HTTPException(status_code=404, detail="This backup is not available to download.")
    _audit(db, request, user, "platform_backup.download", backup_id, "Downloaded a full platform backup")
    return FileResponse(path, media_type="application/x-tar", filename=path.name)
