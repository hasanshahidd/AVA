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
from datetime import datetime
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
def run_connector_sync(self, tenant_slug: str, connector_id: int, actor_user_id: Optional[int] = None,
                       sync_type: str = "manual", db: Optional[Session] = None) -> dict:
    """Run one connector's sync. `db` is injected by TenantTask. While it runs the connection is
    flagged "syncing" (Redis, with expiry) so the auto-sync tick never queues a second one."""
    from ..models import IntegrationConnection
    from ..modules.connectors import auto_sync
    from ..modules.connectors.sync_runner import run_inline_sync

    assert db is not None  # TenantTask contract
    r = auto_sync.redis_client()
    auto_sync.mark_running(r, tenant_slug, connector_id)
    try:
        conn = db.query(IntegrationConnection).filter(
            IntegrationConnection.id == connector_id,
        ).first()
        if not conn:
            return {"success": False, "error": "connector_not_found"}
        return run_inline_sync(conn, db, actor_user_id, sync_type=sync_type)
    finally:
        auto_sync.release(r, tenant_slug, connector_id)


@shared_task(
    name="connectors.sync_all_active",
    bind=True,
)
def sync_all_active(self) -> dict:
    """Auto-sync tick (beat, every minute): for every tenant, dispatch `run_connector_sync` for each
    connection whose timer is due and that is not already syncing (connectors/auto_sync.py).
    One tick at a time: a slow tick never overlaps the next (the lock expires if a worker dies).

    Not a TenantTask itself because it operates across all tenants;
    individual dispatches are TenantTasks scoped per tenant.
    """
    from ..db import MasterSession, open_tenant_session
    from ..models import Tenant as MasterTenant
    from ..modules.connectors import auto_sync

    lock = _beat_lock("connectors:auto_sync_tick", 10 * 60)
    if lock is not None:
        try:
            got = lock.acquire(blocking=False)
        except Exception:  # noqa: BLE001 - Redis down: run unguarded rather than not at all
            lock, got = None, True
        if not got:
            return {"skipped": "previous auto-sync tick still running"}
    try:
        master = MasterSession()
        try:
            slugs = [s for (s,) in master.query(MasterTenant.slug).filter(MasterTenant.is_active.is_(True)).all()]
        finally:
            master.close()
        r = auto_sync.redis_client()
        now = datetime.utcnow()
        dispatched = 0
        for slug in slugs:
            try:
                db = open_tenant_session(slug)
            except Exception:  # noqa: BLE001
                logger.exception("auto-sync: tenant session failed for %s", slug)
                continue
            try:
                from ..models import Tenant
                for (tid,) in db.query(Tenant.id).all():
                    dispatched += auto_sync.dispatch_due(db, slug, tid, now, r, _send_scheduled)
            except Exception:
                db.rollback()
                logger.exception("Failed to enumerate connectors for tenant %s", slug)
            finally:
                db.close()
        return {"dispatched": dispatched}
    finally:
        if lock is not None:
            try:
                lock.release()
            except Exception:  # noqa: BLE001 - expired or lost: nothing to release
                pass


def _send_scheduled(slug: str, connector_id: int):
    """Queue a timer-started sync: its history row says "scheduled", not "manual"."""
    return run_connector_sync.delay(slug, connector_id, sync_type="scheduled")


def _beat_lock(name: str, timeout: int):
    """Redis lock shared by every worker (None when Redis is not reachable: run unguarded)."""
    try:
        import redis
        from ..config import REDIS_URL
        return redis.Redis.from_url(REDIS_URL, socket_timeout=3).lock(name, timeout=timeout)
    except Exception:  # noqa: BLE001
        logger.warning("%s: no Redis lock available, running without overlap guard", name)
        return None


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
