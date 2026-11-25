"""Contract renewal alerts. Beat-scheduled daily.

Walks every active tenant and runs ``contracts.service.send_renewal_alerts`` on its
DB: one in-app alert to the contract owner per term once the contract enters its
notice window. Best-effort per tenant, like helpdesk_escalation.
"""
from __future__ import annotations

import logging

from sqlalchemy import inspect as sa_inspect

from ..celery_app import celery_app

logger = logging.getLogger(__name__)

_REQUIRED_TABLES = ("grc_contracts", "grc_workflow_notifications")


@celery_app.task(
    bind=True,
    name="grc.tasks.contracts_renewal.renewal_alerts",
    queue="parsing",
    max_retries=0,
)
def renewal_alerts(self) -> dict:
    from ..db import MasterSession, get_tenant_session_factory
    from ..models import Tenant
    from ..modules.contracts.service import send_renewal_alerts

    master = MasterSession()
    try:
        slugs = [t.slug for t in master.query(Tenant.slug).filter(Tenant.is_active.is_(True)).all() if t.slug]
    finally:
        master.close()

    sent = 0
    for slug in slugs:
        try:
            db = get_tenant_session_factory(slug)()
        except Exception:  # noqa: BLE001
            logger.exception("contracts renewal_alerts: tenant session failed slug=%s", slug)
            continue
        try:
            names = set(sa_inspect(db.get_bind()).get_table_names())
            if all(t in names for t in _REQUIRED_TABLES):
                n = send_renewal_alerts(db)
                sent += n
                if n:
                    logger.info("contracts renewal_alerts tenant=%s sent=%d", slug, n)
        except Exception:  # noqa: BLE001
            logger.exception("contracts renewal_alerts: per-tenant failure slug=%s", slug)
            db.rollback()
        finally:
            db.close()

    logger.info("contracts renewal_alerts DONE sent=%d tenants=%d", sent, len(slugs))
    return {"status": "ok", "sent": sent, "tenants": len(slugs)}
