"""Help Desk daily digest emails (per-agent opt-in, helpdesk_native.notify_prefs).

Beat-scheduled every 15 minutes. Walks every active tenant and runs
``notify_prefs.run_digests`` on its DB, which sends each agent's digest during their
chosen hour (tenant time zone) at most once a day. Best-effort per tenant, like
helpdesk_maintenance: a tenant without the tables, or whose session fails, is skipped.
"""
from __future__ import annotations

import logging

from sqlalchemy import inspect as sa_inspect

from ..celery_app import celery_app

logger = logging.getLogger(__name__)

_REQUIRED_TABLES = ("grc_hd_notify_pref", "grc_hd_ticket", "grc_hd_email_account", "grc_hd_escalation_firing")


@celery_app.task(
    bind=True,
    name="grc.tasks.helpdesk_digest.send_digests",
    queue="parsing",
    max_retries=0,
)
def send_digests(self) -> dict:
    from ..db import MasterSession, get_tenant_session_factory
    from ..models import Tenant
    from ..modules.helpdesk_native.notify_prefs import run_digests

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
            logger.exception("helpdesk digest: tenant session failed slug=%s", slug)
            continue
        try:
            names = set(sa_inspect(db.get_bind()).get_table_names())
            if all(t in names for t in _REQUIRED_TABLES):
                n = run_digests(db)
                sent += n
                if n:
                    logger.info("helpdesk digest tenant=%s sent=%d", slug, n)
        except Exception:  # noqa: BLE001
            db.rollback()
            logger.exception("helpdesk digest: per-tenant failure slug=%s", slug)
        finally:
            db.close()
    return {"status": "ok", "sent": sent, "tenants": len(slugs)}
