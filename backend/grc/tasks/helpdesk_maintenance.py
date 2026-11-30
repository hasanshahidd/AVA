"""Help Desk preventive maintenance: create the due recurring tickets.

Beat-scheduled every 5 minutes. Walks every active tenant and runs
``helpdesk_native.maintenance.run_due`` on its DB. Best-effort per tenant, like
helpdesk_escalation: a tenant without the tables, or whose session fails, is skipped.
"""
from __future__ import annotations

import logging

from sqlalchemy import inspect as sa_inspect

from ..celery_app import celery_app

logger = logging.getLogger(__name__)

_REQUIRED_TABLES = ("grc_hd_maintenance_schedule", "grc_hd_maintenance_run", "grc_hd_ticket")


@celery_app.task(
    bind=True,
    name="grc.tasks.helpdesk_maintenance.run_schedules",
    queue="parsing",
    max_retries=0,
)
def run_schedules(self) -> dict:
    from ..db import MasterSession, get_tenant_session_factory
    from ..models import Tenant
    from ..modules.helpdesk_native.maintenance import run_due

    master = MasterSession()
    try:
        slugs = [t.slug for t in master.query(Tenant.slug).filter(Tenant.is_active.is_(True)).all() if t.slug]
    finally:
        master.close()

    created = 0
    for slug in slugs:
        try:
            db = get_tenant_session_factory(slug)()
        except Exception:  # noqa: BLE001
            logger.exception("maintenance run_schedules: tenant session failed slug=%s", slug)
            continue
        try:
            names = set(sa_inspect(db.get_bind()).get_table_names())
            if all(t in names for t in _REQUIRED_TABLES):
                n = run_due(db)
                created += n
                if n:
                    logger.info("maintenance run_schedules tenant=%s created=%d", slug, n)
        except Exception:  # noqa: BLE001
            db.rollback()
            logger.exception("maintenance run_schedules: per-tenant failure slug=%s", slug)
        finally:
            db.close()
    return {"status": "ok", "created": created, "tenants": len(slugs)}
