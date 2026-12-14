"""Daily risk snapshot. Beat-scheduled once a day.

Runs compute_tenant_posture for every tenant so grc_asset_risk_snapshots gets a row per asset per day even when
nobody opens Risk Posture: the risk-level SLA (risk_posture/risk_sla.py) reads its clock from those rows.
Best-effort per tenant, like contracts_renewal.
"""
from __future__ import annotations

import logging

from sqlalchemy import inspect as sa_inspect

from ..celery_app import celery_app

logger = logging.getLogger(__name__)

_REQUIRED_TABLES = ("grc_asset_risk_snapshots", "grc_it_assets")


@celery_app.task(bind=True, name="grc.tasks.risk_snapshots.daily_risk_snapshots", queue="parsing", max_retries=0)
def daily_risk_snapshots(self) -> dict:
    from ..db import MasterSession, get_tenant_session_factory
    from ..models import Tenant
    from ..modules.risk_posture.service import compute_tenant_posture

    master = MasterSession()
    try:
        slugs = [t.slug for t in master.query(Tenant.slug).filter(Tenant.is_active.is_(True)).all() if t.slug]
    finally:
        master.close()

    done = 0
    for slug in slugs:
        try:
            db = get_tenant_session_factory(slug)()
        except Exception:  # noqa: BLE001
            logger.exception("risk_snapshots: tenant session failed slug=%s", slug)
            continue
        try:
            names = set(sa_inspect(db.get_bind()).get_table_names())
            if all(t in names for t in _REQUIRED_TABLES):
                for (tid,) in db.query(Tenant.id).filter(Tenant.is_active.is_(True)).all():
                    compute_tenant_posture(db, tid)   # side effect: today's snapshot per asset
                    done += 1
        except Exception:  # noqa: BLE001
            logger.exception("risk_snapshots: per-tenant failure slug=%s", slug)
            db.rollback()
        finally:
            db.close()

    logger.info("risk_snapshots DONE tenants=%d", done)
    return {"status": "ok", "tenants": done}
