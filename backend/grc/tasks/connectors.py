"""Celery tasks for external-connector sync.

`run_connector_sync` is dispatched from the on-demand sync endpoint
(`POST /connectors/{id}/sync`) and from the beat schedule. Both paths
share the same underlying `run_inline_sync` so the runtime behaviour
is identical regardless of how the sync was triggered.

Following the `TenantTask` convention: the first positional arg is
`tenant_slug: str` and the session is injected as `db=`.
"""
from __future__ import annotations

import logging
from typing import Optional

from celery import shared_task
from sqlalchemy.orm import Session

from .base import TenantTask

logger = logging.getLogger(__name__)


@shared_task(
    base=TenantTask,
    name="connectors.run_connector_sync",
    bind=True,
)
def run_connector_sync(self, tenant_slug: str, connector_id: int, db: Optional[Session] = None) -> dict:
    """Run one connector's sync. `db` is injected by TenantTask."""
    from ..models import IntegrationConnection
    from ..modules.connectors.sync_runner import run_inline_sync

    assert db is not None  # TenantTask contract
    conn = db.query(IntegrationConnection).filter(
        IntegrationConnection.id == connector_id,
    ).first()
    if not conn:
        return {"success": False, "error": "connector_not_found"}
    return run_inline_sync(conn, db)


@shared_task(
    name="connectors.sync_all_active",
    bind=True,
)
def sync_all_active(self) -> dict:
    """Beat-scheduled fan-out — iterate every tenant slug, find every
    active non-vuln-scanner connector, and dispatch
    `run_connector_sync` per row on the connectors queue.

    Not a TenantTask itself because it operates across all tenants;
    individual dispatches are TenantTasks scoped per tenant.
    """
    from ..db import MasterSession, open_tenant_session
    from ..models import IntegrationConnection
    from ..models import Tenant as MasterTenant

    dispatched = 0
    master = MasterSession()
    try:
        tenants = master.query(MasterTenant.slug).filter(
            MasterTenant.is_active.is_(True)
        ).all()
    finally:
        master.close()

    for (slug,) in tenants:
        try:
            db = open_tenant_session(slug)
            try:
                rows = (
                    db.query(IntegrationConnection.id)
                    .filter(
                        IntegrationConnection.is_active.is_(True),
                        # the native help desk anchor is in-process, not a pollable provider
                        IntegrationConnection.integration_type.is_distinct_from("native_helpdesk"),  # keeps NULL types
                        IntegrationConnection.category.in_([
                            "ticketing", "siem", "pentest", "collab", "transcribe",
                            "cmdb",  # CI import was manual-only; schedule it like the rest
                            # identity/edr are SIEM-shaped feeds; directory is the cloud-IdP user import
                            "edr", "identity", "directory",
                        ]),
                    )
                    .all()
                )
            finally:
                db.close()
            for (connector_id,) in rows:
                run_connector_sync.delay(slug, connector_id)
                dispatched += 1
        except Exception:
            logger.exception("Failed to enumerate connectors for tenant %s", slug)
    return {"dispatched": dispatched}


@shared_task(name="db_health.run_due")
def db_health_run_due() -> dict:
    """Every 5 min: run health checks on saved database logins whose cron is due (see db_health.service)."""
    from ..db import MasterSession, open_tenant_session
    from ..models import Tenant as MasterTenant
    from ..modules.db_health.service import run_due

    # One tick at a time: a slow tick (many unreachable targets) must not overlap the next one, or the
    # same logins run twice (duplicate alerts, racing findings). The lock expires on its own if a worker dies.
    lock = _health_lock()
    if lock is not None:
        try:
            got = lock.acquire(blocking=False)
        except Exception:  # noqa: BLE001 - Redis down: run unguarded rather than not at all
            lock, got = None, True
        if not got:
            return {"skipped": "previous health tick still running"}
    try:
        master = MasterSession()
        try:
            slugs = [s for (s,) in master.query(MasterTenant.slug).filter(MasterTenant.is_active.is_(True)).all()]
        finally:
            master.close()
        out = {}
        for slug in slugs:
            db = open_tenant_session(slug)
            try:
                from ..models import Tenant
                for (tid,) in db.query(Tenant.id).all():
                    out[f"{slug}:{tid}"] = run_due(db, tid)
            except Exception:
                db.rollback()
                logger.exception("db health run failed for tenant %s", slug)
            finally:
                db.close()
        return out
    finally:
        if lock is not None:
            try:
                lock.release()
            except Exception:  # noqa: BLE001 - expired or lost: nothing to release
                pass


def _health_lock():
    """Redis lock shared by every worker (None when Redis is not reachable: run unguarded)."""
    try:
        import redis
        from ..config import REDIS_URL
        return redis.Redis.from_url(REDIS_URL, socket_timeout=3).lock("db_health:run_due", timeout=30 * 60)
    except Exception:  # noqa: BLE001
        logger.warning("db health: no Redis lock available, running without overlap guard")
        return None


def _tenant_loop(job, label: str) -> dict:
    """Run job(db, tenant_id) for every tenant of every active tenant database; one failure never stops the rest."""
    from ..db import MasterSession, open_tenant_session
    from ..models import Tenant as MasterTenant
    master = MasterSession()
    try:
        slugs = [s for (s,) in master.query(MasterTenant.slug).filter(MasterTenant.is_active.is_(True)).all()]
    finally:
        master.close()
    out = {}
    for slug in slugs:
        db = open_tenant_session(slug)
        try:
            from ..models import Tenant
            for (tid,) in db.query(Tenant.id).all():
                out[f"{slug}:{tid}"] = job(db, tid)
        except Exception:
            db.rollback()
            logger.exception("%s failed for tenant %s", label, slug)
        finally:
            db.close()
    return out


@shared_task(name="netmon.poll_all")
def netmon_poll_all() -> dict:
    """Every 5 min: poll every SNMP device's interfaces, raise / clear network alarms (grc/modules/netmon)."""
    from ..modules.netmon.poller import poll_tenant
    lock = None
    try:
        import redis
        from ..config import REDIS_URL
        lock = redis.Redis.from_url(REDIS_URL, socket_timeout=3).lock("netmon:poll_all", timeout=15 * 60)
        if not lock.acquire(blocking=False):
            return {"skipped": "previous network poll still running"}
    except Exception:  # noqa: BLE001 - Redis down: run unguarded rather than not at all
        lock = None
    try:
        return _tenant_loop(poll_tenant, "network poll")
    finally:
        if lock is not None:
            try:
                lock.release()
            except Exception:  # noqa: BLE001 - expired: nothing to release
                pass


@shared_task(name="netmon.purge_all")
def netmon_purge_all() -> dict:
    """Daily: drop old interface samples, trap / syslog events and long-resolved alarms."""
    from ..modules.netmon.alarms import purge
    return _tenant_loop(purge, "network purge")
