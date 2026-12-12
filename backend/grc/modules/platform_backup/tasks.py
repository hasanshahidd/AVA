"""Celery tasks for platform backups (see service.py).

Wired in grc/celery_app.py: `include` + beat "platform-backup-daily-tick" (every 15 min, `parsing` queue,
so it runs in ava-scheduler). The tick starts one backup a day at CAIVA_BACKUP_HOUR_UTC; a day missed
while the server was down catches up at the next tick. "Back up now" in Administration queues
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
    # Run here, in this tick: the scheduler worker runs one task at a time anyway.
    return {"started": True, **run_platform_backup.run(st["id"])}
