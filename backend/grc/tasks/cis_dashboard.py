"""Nightly rebuild of the CIS dashboard tables (beat-driven), one task per tenant.

Scans rebuild their own asset within seconds (_finalize_run → schedule_refresh). The nightly pass catches what a
scan does not touch: a benchmark mapping or OS change, a new asset, and the stale-pending cut-off."""
from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from ..celery_app import celery_app
from .base import TenantTask

logger = logging.getLogger(__name__)


@celery_app.task(base=TenantTask, bind=True, name="grc.tasks.cis_dashboard.refresh_tenant", queue="parsing", max_retries=0)
def refresh_tenant(self, tenant_slug: str, db: Session = None) -> dict:
    from ..modules.cis_dashboard.refresh import refresh_all
    n = refresh_all(db)
    logger.info("cis dashboard nightly refresh tenant=%s assets=%d", tenant_slug, n)
    return {"status": "ok", "tenant_slug": tenant_slug, "assets": n}


@celery_app.task(bind=True, name="grc.tasks.cis_dashboard.refresh_sweep", queue="parsing", max_retries=0)
def refresh_sweep(self) -> dict:
    from ..db import MasterSession
    from ..models import Tenant
    master = MasterSession()
    try:
        slugs = [t.slug for t in master.query(Tenant.slug).filter(Tenant.is_active.is_(True)).all() if t.slug]
    finally:
        master.close()
    sent = 0
    for slug in slugs:
        try:
            refresh_tenant.delay(tenant_slug=slug)
            sent += 1
        except Exception:  # noqa: BLE001 - one tenant's dispatch must not stop the others
            logger.exception("cis dashboard sweep: dispatch failed for tenant=%s", slug)
    return {"status": "ok", "tenants_dispatched": sent}
