"""Celery tasks for platform backups (see service.py).

Wired in grc/celery_app.py: `include` + beat "platform-backup-daily-tick" (every 15 min, `parsing` queue,
so it runs in ava-scheduler). The tick queues one backup a day at CAIVA_BACKUP_HOUR_UTC; a day missed
while the server was down catches up at the next tick. The backup runs on the scheduler worker (one
task at a time), so other `parsing` jobs wait a few minutes while it runs, at night. "Back up now" in Administration queues
run_platform_backup directly.
"""
from __future__ import annotations

import logging

from grc.celery_app import celery_app

from . import service

logger = logging.getLogger(__name__)


@celery_app.task(name="grc.modules.platform_backup.tasks.run_platform_backup", queue="parsing",
                 soft_time_limit=55 * 60, time_limit=60 * 60)
def run_platform_backup(backup_id: str) -> dict:
    st = service.run_backup(backup_id)
    return {"id": backup_id, "status": st.get("status")}


@celery_app.task(name="grc.modules.platform_backup.tasks.platform_backup_daily_tick", queue="parsing")
def platform_backup_daily_tick() -> dict:
    if not service.daily_due():
        return {"started": False}
    try:
        st = service.start_backup(trigger="daily", by="Daily schedule")
    except service.AlreadyRunning:
        return {"started": False, "reason": "already running"}
    try:
        run_platform_backup.apply_async(args=[st["id"]], queue="parsing")
    except Exception:  # noqa: BLE001
        logger.exception("platform backup: could not queue the daily backup")
        service.release_lock(st["id"])
        service._update(st, status="failed", step="Failed", error="Could not reach the background worker.")
        return {"started": False, "reason": "queue unavailable"}
    return {"started": True, "id": st["id"]}
