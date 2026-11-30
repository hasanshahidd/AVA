"""Celery beat tick for advisory automation (see automation.py).

Wired in grc/celery_app.py (`include=[...]` + beat entry "advisory-automation-tick",
every minute, `parsing` queue), so it runs inside ava-scheduler. One task walks every
active tenant in turn and shares one download per feed across them (``_SharedFetch``),
so five tenants never mean five hits on CISA in the same minute. A per-tenant
Postgres advisory lock keeps two overlapping ticks from working the same tenant.

``advisory_pdf_scrape`` (beat "advisory-pdf-scrape", every 5 min) scrapes the PDF sources
that are due (default hourly) with one ``SharedPdfReader`` for all tenants, so each PDF is
downloaded and extracted (AI) once per run, then filed PENDING for every tenant.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Tuple

from sqlalchemy import text

from grc.celery_app import celery_app

from .automation import run_cycle, run_pdf_scrapes
from .ingest import SharedPdfReader
from .sources import get_fetcher

logger = logging.getLogger(__name__)

_LOCK_KEY = "caiva-advisory-automation"
_PDF_LOCK_KEY = "caiva-advisory-pdf-scrape"
# The scheduler worker runs one task at a time (run-scheduler.sh, -c 1): stop starting new
# feeds after this, so mail polls, SLA sweeps etc. are not held up.
TICK_BUDGET = timedelta(seconds=50)


class _SharedFetch:
    """key -> drafts (or the error) for the length of one tick."""

    def __init__(self) -> None:
        self.cache: Dict[Tuple[str, int], Any] = {}

    def __call__(self, key: str, limit: int) -> List[Any]:
        if (key, limit) not in self.cache:
            try:
                self.cache[(key, limit)] = get_fetcher(key)(limit)
            except Exception as exc:  # noqa: BLE001 — re-raised per tenant so each run logs it
                self.cache[(key, limit)] = exc
        got = self.cache[(key, limit)]
        if isinstance(got, Exception):
            raise got
        return got


def _with_tenant_lock(db, fn, key: str = _LOCK_KEY):
    """Run fn() only if no other tick holds this tenant's lock. A dedicated connection
    holds the session-level lock, since the ORM session may change connection per commit."""
    bind = db.get_bind()
    if bind.dialect.name != "postgresql":
        return fn()
    with bind.connect() as conn:
        if not conn.execute(text("SELECT pg_try_advisory_lock(hashtext(:k))"), {"k": key}).scalar():
            return {"skipped": "another tick is running"}
        try:
            return fn()
        finally:
            conn.execute(text("SELECT pg_advisory_unlock(hashtext(:k))"), {"k": key})


def _active_slugs() -> List[str]:
    from grc.db import MasterSession
    from grc.models import Tenant

    master = MasterSession()
    try:
        return [t.slug for t in master.query(Tenant.slug).filter(Tenant.is_active.is_(True)).all() if t.slug]
    finally:
        master.close()


def _each_tenant(slugs: List[str], cycle, lock_key: str, deadline=None) -> Dict[str, Any]:
    """cycle(db, tenant_id) per tenant under the lock; past ``deadline`` no tenant is started."""
    from grc.db import open_tenant_session
    from grc.models import Tenant

    out: Dict[str, Any] = {}
    for slug in slugs:
        if deadline is not None and datetime.utcnow() > deadline:
            break
        try:
            db = open_tenant_session(slug)
        except Exception:  # noqa: BLE001
            logger.exception("advisory automation: tenant session failed slug=%s", slug)
            continue
        try:
            row = db.query(Tenant.id).first()  # this tenant DB's own id (rows carry it), not master's
            if row is None:
                continue
            tid = row[0]
            out[slug] = _with_tenant_lock(db, lambda: cycle(db, tid), lock_key)
        except Exception:  # noqa: BLE001 — one tenant's failure never stops the rest
            db.rollback()
            logger.exception("advisory automation: cycle failed slug=%s", slug)
        finally:
            db.close()
    return out


@celery_app.task(
    bind=True,
    name="grc.modules.advisories.tasks.advisory_automation_tick",
    queue="parsing",
    max_retries=0,
)
def advisory_automation_tick(self) -> dict:
    slugs = _active_slugs()
    fetch = _SharedFetch()
    deadline = datetime.utcnow() + TICK_BUDGET
    if slugs:  # rotate the start each minute so a slow tenant never starves the ones after it
        k = datetime.utcnow().minute % len(slugs)
        slugs = slugs[k:] + slugs[:k]
    return _each_tenant(slugs, lambda db, tid: run_cycle(db, tid, fetch=fetch, deadline=deadline),
                        _LOCK_KEY, deadline)


@celery_app.task(
    bind=True,
    name="grc.modules.advisories.tasks.advisory_pdf_scrape",
    queue="parsing",
    max_retries=0,
)
def advisory_pdf_scrape(self) -> dict:
    reader = SharedPdfReader()  # one listing + one extraction per PDF for all tenants
    return _each_tenant(_active_slugs(), lambda db, tid: run_pdf_scrapes(db, tid, reader=reader), _PDF_LOCK_KEY)
