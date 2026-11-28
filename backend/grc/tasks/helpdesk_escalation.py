"""Help Desk SLA-breach auto-escalation sweep (L1 -> L2 -> L3), then the SLA watch
(breach write + pre-breach warnings, helpdesk_native.sla_watch), the admin-defined
escalation rules (helpdesk_native.escalation_rules), auto-close of inactive resolved
tickets (tickets.close_tickets_after_n_days) and the due AI RCA re-analyses.

Beat-scheduled every 5 minutes. Walks every active tenant and runs
``helpdesk_native.escalation.run_sweep`` on its DB. Best-effort per tenant: a tenant
without the help desk tables, or whose session fails, is skipped and logged.
"""
from __future__ import annotations

import logging

from sqlalchemy import inspect as sa_inspect

from ..celery_app import celery_app

logger = logging.getLogger(__name__)

_REQUIRED_TABLES = ("grc_hd_ticket", "grc_hd_ticket_activity", "grc_workflow_notifications")


@celery_app.task(
    bind=True,
    name="grc.tasks.helpdesk_escalation.sla_escalation_sweep",
    queue="parsing",
    max_retries=0,
)
def sla_escalation_sweep(self) -> dict:
    from ..db import MasterSession, get_tenant_session_factory
    from ..models import Tenant
    from ..modules.helpdesk_native import escalation_rules, sla_watch
    from ..modules.helpdesk_native.common import tenant_id
    from ..modules.helpdesk_native.tickets import close_tickets_after_n_days
    from ..modules.helpdesk_native.escalation import run_sweep

    master = MasterSession()
    try:
        slugs = [t.slug for t in master.query(Tenant.slug).filter(Tenant.is_active.is_(True)).all() if t.slug]
    finally:
        master.close()

    escalated = 0
    for slug in slugs:
        try:
            db = get_tenant_session_factory(slug)()
        except Exception:  # noqa: BLE001
            logger.exception("sla_escalation_sweep: tenant session failed slug=%s", slug)
            continue
        try:
            names = set(sa_inspect(db.get_bind()).get_table_names())
            if all(t in names for t in _REQUIRED_TABLES):
                n = run_sweep(db)
                escalated += n
                if n:
                    logger.info("sla_escalation_sweep tenant=%s escalated=%d", slug, n)
                if "grc_hd_escalation_firing" in names:
                    watch = sla_watch.run(db)
                    fired = escalation_rules.run(db)
                    if fired or any(watch.values()):
                        logger.info("sla_escalation_sweep tenant=%s watch=%s rules_fired=%d", slug, watch, fired)
                # auto-close (Settings → General); a no-op unless the tenant turned it on
                if "grc_hd_settings" in names:
                    closed = close_tickets_after_n_days(db, tenant_id(db))["closed"]
                    if closed:
                        logger.info("sla_escalation_sweep tenant=%s auto_closed=%d", slug, closed)
                if "grc_hd_rca_pending_reanalysis" in names:  # due AI RCA re-analyses (rca.service)
                    from ..modules.helpdesk_native.rca.service import start_due_reanalyses
                    if start_due_reanalyses(db):
                        logger.info("sla_escalation_sweep tenant=%s rca re-analyses started", slug)
        except Exception:  # noqa: BLE001
            logger.exception("sla_escalation_sweep: per-tenant failure slug=%s", slug)
        finally:
            db.close()

    logger.info("sla_escalation_sweep DONE escalated=%d tenants=%d", escalated, len(slugs))
    return {"status": "ok", "escalated": escalated, "tenants": len(slugs)}
