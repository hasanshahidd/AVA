"""Help Desk scheduled directory sync (itsm_integrations.directory_sync.run_if_due).

Beat-scheduled every minute. Walks every active tenant that has the directory-sync
table and runs its directory sync when the tenant chose a timer (5 min .. 24 h) and the
interval has passed: Microsoft Entra ID, or AD/LDAP once its bind password is saved
(encrypted). Best-effort per tenant; each run records its own last-run status. One tick at
a time: a slow directory read never overlaps the next tick.
"""
from __future__ import annotations

import logging

from sqlalchemy import inspect as sa_inspect

from ..celery_app import celery_app

logger = logging.getLogger(__name__)

_REQUIRED_TABLES = ("grc_itsm_directory_sync", "grc_itsm_directory_people", "grc_hd_contact")


@celery_app.task(bind=True, name="grc.tasks.helpdesk_directory_sync.run_due", queue="parsing", max_retries=0)
def run_due(self) -> dict:
    from ..modules.itsm_integrations.directory_sync import run_if_due
    from .connectors import _beat_lock

    lock = _beat_lock("helpdesk_directory_sync:run_due", 30 * 60)
    if lock is not None:
        try:
            got = lock.acquire(blocking=False)
        except Exception:  # noqa: BLE001 - Redis down: run unguarded rather than not at all
            lock, got = None, True
        if not got:
            return {"skipped": "previous directory sync tick still running"}
    try:
        return _run_due_tenants(run_if_due)
    finally:
        if lock is not None:
            try:
                lock.release()
            except Exception:  # noqa: BLE001 - expired or lost: nothing to release
                pass


def _run_due_tenants(run_if_due) -> dict:
    from ..db import MasterSession, get_tenant_session_factory
    from ..models import Tenant

    master = MasterSession()
    try:
        tenants = [(t.id, t.slug) for t in master.query(Tenant.id, Tenant.slug).filter(Tenant.is_active.is_(True)).all()
                   if t.slug]
    finally:
        master.close()

    ran = 0
    for tid, slug in tenants:
        try:
            db = get_tenant_session_factory(slug)()
        except Exception:  # noqa: BLE001
            logger.exception("directory sync beat: tenant session failed slug=%s", slug)
            continue
        try:
            names = set(sa_inspect(db.get_bind()).get_table_names())
            if all(t in names for t in _REQUIRED_TABLES) and run_if_due(db, tid) is not None:
                ran += 1
        except Exception:  # noqa: BLE001
            logger.exception("directory sync beat: per-tenant failure slug=%s", slug)
        finally:
            db.close()
    return {"status": "ok", "ran": ran, "tenants": len(tenants)}
