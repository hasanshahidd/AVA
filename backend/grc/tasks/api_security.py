"""Scheduled API scans (API catalogue). Same pattern as scheduled discovery: a beat tick walks every active
tenant, queues the APIs whose schedule is due (scheduling.queue_due advances next_run at queue time) and
starts queued scans up to the tenant's parallel limit, one Celery task per scan. When a scan ends its task
starts the next queued one."""
from __future__ import annotations

import logging
import os
from datetime import datetime

from ..celery_app import celery_app

logger = logging.getLogger(__name__)


def _tenant_ids(db) -> list:
    from ..models import ITAsset
    return [r[0] for r in db.query(ITAsset.tenant_id).filter(ITAsset.asset_type == "api").distinct()]


def fan_out_one_tenant(db, tenant_slug: str, now: datetime, start=None) -> int:
    """Queue due APIs and start what fits. start(job_id) defaults to one Celery task per scan."""
    from ..modules.api_security import scheduling
    start = start or (lambda job_id: start_scan_task(tenant_slug, job_id))
    started = 0
    for tid in _tenant_ids(db):
        scheduling.queue_due(db, tid, now)
        started += len(scheduling.dispatch(db.get_bind(), tid, start))
    return started


API_SCAN_QUEUE_ENV = "AVA_API_SCAN_QUEUE"


def start_scan_task(tenant_slug: str, job_id: int):
    """One Celery task for one API scan: on the queue AVA_API_SCAN_QUEUE names (a worker must consume it:
    celery worker -Q <name>), else the task's default queue (parsing) as before, so no install breaks."""
    kw = {"tenant_slug": tenant_slug, "job_id": job_id}
    queue = os.environ.get(API_SCAN_QUEUE_ENV, "").strip()
    return run_api_scan_task.apply_async(kwargs=kw, queue=queue) if queue else run_api_scan_task.delay(**kw)


@celery_app.task(bind=True, name="grc.tasks.api_security.run_api_scan_task", queue="parsing", max_retries=0)
def run_api_scan_task(self, tenant_slug: str, job_id: int) -> dict:
    from ..db import get_tenant_session_factory
    from ..modules.api_security.runner import run_api_scan
    db = get_tenant_session_factory(tenant_slug)()
    try:
        engine = db.get_bind()
    finally:
        db.close()
    run_api_scan(engine, job_id,
                 start_next=lambda nxt: start_scan_task(tenant_slug, nxt))
    return {"status": "ok", "job_id": job_id}


@celery_app.task(bind=True, name="grc.tasks.api_security.api_scan_fan_out", queue="parsing", max_retries=0)
def api_scan_fan_out(self) -> dict:
    """Beat tick: every active tenant, queue due API scans and start what fits."""
    from ..db import MasterSession, get_tenant_session_factory
    from ..models import Tenant

    now = datetime.utcnow()
    master = MasterSession()
    try:
        slugs = [t.slug for t in master.query(Tenant.slug).filter(Tenant.is_active.is_(True)).all() if t.slug]
    finally:
        master.close()
    total = 0
    for slug in slugs:
        try:
            db = get_tenant_session_factory(slug)()
        except Exception:
            logger.exception("api scan fan-out: tenant session failed slug=%s", slug)
            continue
        try:
            total += fan_out_one_tenant(db, slug, now)
        except Exception:
            db.rollback()
            logger.exception("api scan fan-out: per-tenant failed slug=%s", slug)
        finally:
            db.close()
    return {"status": "ok", "started": total}
