"""Help Desk email → ticket: poll every tenant's inbound Help Desk mailbox.

Beat-scheduled every 2 minutes. Walks every active tenant and runs
``helpdesk_native.mail.poll`` on its DB — a guarded no-op for a tenant with no inbound
account configured (Help Desk Settings → Email). Best-effort per tenant: a tenant
without the help desk tables, or whose session/poll fails, is skipped and logged.
"""
from __future__ import annotations

import logging

from sqlalchemy import inspect as sa_inspect, text

from ..celery_app import celery_app

logger = logging.getLogger(__name__)

_REQUIRED_TABLES = ("grc_hd_email_account", "grc_hd_ticket")
# Postgres advisory-lock key ("HDMP"): one poll per tenant DB at a time, so an overrunning
# run and the next beat tick can't both ingest the same UNSEEN mail.
_LOCK_KEY = 0x48444D50


@celery_app.task(
    bind=True,
    name="grc.tasks.helpdesk_mail.poll_inboxes",
    queue="parsing",
    max_retries=0,
)
def poll_inboxes(self) -> dict:
    from ..db import MasterSession, get_tenant_session_factory
    from ..models import Tenant
    from ..modules.helpdesk_native.mail import poll

    master = MasterSession()
    try:
        tenants = [(t.id, t.slug) for t in master.query(Tenant.id, Tenant.slug)
                   .filter(Tenant.is_active.is_(True)).all() if t.slug]
    finally:
        master.close()

    created = 0
    for tid, slug in tenants:
        try:
            db = get_tenant_session_factory(slug)()
        except Exception:  # noqa: BLE001
            logger.exception("helpdesk poll_inboxes: tenant session failed slug=%s", slug)
            continue
        try:
            engine = db.get_bind()
            names = set(sa_inspect(engine).get_table_names())
            if all(t in names for t in _REQUIRED_TABLES):
                # the lock lives on ONE dedicated connection held for the whole poll (a session
                # may switch pooled connections between commits and strand the lock)
                with engine.connect() as lock_conn:
                    if not lock_conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": _LOCK_KEY}).scalar():
                        logger.info("helpdesk poll_inboxes tenant=%s skipped: previous poll still running", slug)
                        continue
                    try:
                        res = poll(db, tid)
                    finally:
                        lock_conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": _LOCK_KEY})
                        lock_conn.commit()
                created += int(res.get("created") or 0)
                if res.get("created"):
                    logger.info("helpdesk poll_inboxes tenant=%s ingested=%s", slug, res["created"])
        except Exception:  # noqa: BLE001
            db.rollback()
            logger.exception("helpdesk poll_inboxes: per-tenant failure slug=%s", slug)
        finally:
            db.close()
    return {"status": "ok", "ingested": created, "tenants": len(tenants)}
