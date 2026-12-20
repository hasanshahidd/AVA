"""Celery tasks for per-bank backups (see service.py).

Wired in grc/celery_app.py: `include` + beat "platform-backup-daily-tick" (every 15 min, `parsing` queue,
so it runs in ava-scheduler). The tick queues one backup a day PER BANK at CAIVA_BACKUP_HOUR_UTC, each bank
in its own archive; a day missed while the server was down catches up at the next tick. "Back up now" in
Administration queues run_platform_backup directly for the signed-in bank.
"""
from __future__ import annotations

import logging

from grc.celery_app import celery_app

from . import service

logger = logging.getLogger(__name__)


@celery_app.task(name="grc.modules.platform_backup.tasks.run_platform_backup", queue="parsing",
                 soft_time_limit=55 * 60, time_limit=60 * 60)
def run_platform_backup(tenant: str, backup_id: str = "") -> dict:
    if not backup_id:   # an old one-argument message queued before per-bank backups: nothing to run
        return {"id": tenant, "status": "skipped"}
    ran = (service.read_status(tenant, backup_id) or {}).get("status") == "queued"   # a redelivered message runs nothing
    st = service.run_backup(tenant, backup_id)
    if ran and st.get("status") == "failed":
        alert_failed(tenant, st)
    return {"tenant": tenant, "id": backup_id, "status": st.get("status")}


def alert_failed(tenant: str, st: dict) -> None:
    """A failed backup is told to the bank's Administrators (bell + e-mail), not only shown on the Backups page:
    a bank must not find a missed backup on the day it needs one."""
    from grc.db import open_tenant_session
    from grc.models import GRCUser, Role, UserRole
    from grc.modules.helpdesk_native.notify import notify_users
    db = None
    try:
        db = open_tenant_session(tenant)
        rows = (db.query(UserRole.tenant_id, UserRole.user_id).join(Role, Role.id == UserRole.role_id)
                .join(GRCUser, GRCUser.id == UserRole.user_id)
                .filter(Role.name == "Administrator", GRCUser.is_active.isnot(False)).distinct().all())
        by_tenant: dict = {}
        for tid, uid in rows:
            by_tenant.setdefault(tid, []).append(uid)
        what = "daily backup" if st.get("trigger") == "daily" else "backup"
        for tid, ids in by_tenant.items():
            notify_users(db, tid, user_ids=ids, kind="error", link_path="/cyber-assurance/admin/backups",
                         subject=f"The {what} failed",
                         message=f"The {what} started {(st.get('started_at') or '')[:16].replace('T', ' ')} UTC failed: "
                                 f"{st.get('error') or 'see the Backups page'}. No new backup exists until one succeeds.")
        db.commit()
    except Exception:  # noqa: BLE001 - the alert must never hide the failure itself (it stays on the Backups page)
        logger.exception("tenant backup: could not alert the administrators of %s about a failed backup", tenant)
    finally:
        if db is not None:
            db.close()


@celery_app.task(name="grc.modules.platform_backup.tasks.platform_backup_daily_tick", queue="parsing")
def platform_backup_daily_tick() -> dict:
    started = []
    for tenant in service.active_tenants():
        for st in service.fail_stale(tenant):   # a worker that died never reports its own failure
            alert_failed(tenant, st)
        if not service.daily_due(tenant):
            continue
        try:
            st = service.start_backup(tenant, trigger="daily", by="Daily schedule")
        except service.AlreadyRunning:
            continue
        try:
            run_platform_backup.apply_async(args=[tenant, st["id"]], queue="parsing")
            started.append(tenant)
        except Exception:  # noqa: BLE001
            logger.exception("tenant backup: could not queue the daily backup of %s", tenant)
            service.release_lock(tenant, st["id"])
            alert_failed(tenant, service._update(st, status="failed", step="Failed", error="Could not reach the background worker."))
    return {"started": started}
