"""Help Desk two-way ITSM sync poll (itsm_integrations.sync_engine.poll).

Beat-scheduled every 5 minutes. Walks every active tenant that has the sync tables and
reconciles each enabled connection's open (or recently resolved) linked tickets: pulls
status, priority, assignee, group, resolution and comments from the external tool and
pushes anything the after-commit hook missed. Best-effort per tenant.
"""
from __future__ import annotations

import logging

from sqlalchemy import inspect as sa_inspect

from ..celery_app import celery_app

logger = logging.getLogger(__name__)

_REQUIRED_TABLES = ("grc_hd_itsm_sync_config", "grc_hd_itsm_ticket_link", "grc_hd_ticket")


@celery_app.task(bind=True, name="grc.tasks.helpdesk_itsm_sync.poll_all", queue="parsing", max_retries=0)
def poll_all(self) -> dict:
    from ..db import MasterSession, get_tenant_session_factory
    from ..models import Tenant
    from ..modules.itsm_integrations.sync_engine import poll

    master = MasterSession()
    try:
        slugs = [t.slug for t in master.query(Tenant.slug).filter(Tenant.is_active.is_(True)).all() if t.slug]
    finally:
        master.close()

    links = 0
    for slug in slugs:
        try:
            db = get_tenant_session_factory(slug)()
        except Exception:  # noqa: BLE001
            logger.exception("itsm_sync poll: tenant session failed slug=%s", slug)
            continue
        try:
            names = set(sa_inspect(db.get_bind()).get_table_names())
            if all(t in names for t in _REQUIRED_TABLES):
                res = poll(db)
                links += res["links"]
                if res["links"]:
                    logger.info("itsm_sync poll tenant=%s %s", slug, res)
        except Exception:  # noqa: BLE001
            logger.exception("itsm_sync poll: per-tenant failure slug=%s", slug)
        finally:
            db.close()
    return {"status": "ok", "links": links, "tenants": len(slugs)}
