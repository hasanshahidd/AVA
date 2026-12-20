"""Phase 6 patch-intelligence Celery tasks.

Three tasks, currently routed to the existing `parsing` queue (same worker
that handles vuln enrichment). When the dedicated `enrichment` queue spins
up (Track C / Phase 6+), these are the first tasks to migrate — that's a
one-line change in `celery_app.py`.

  * `sync_msrc_vuln(tenant_slug, vuln_id)` — single-row MSRC sync. Wired up
    so future ingestion hooks can dispatch it after a new vuln lands; for
    now used by the bulk task below.

  * `bulk_sync_msrc(tenant_slug)` — walks every open vuln in the tenant
    with a CVE ID and asks MSRC for each. Skips rows already synced within
    `MIN_RESYNC_DAYS` to keep the work bounded.

  * `daily_patch_intel_refresh()` — beat-scheduled fan-out, one
    `bulk_sync_msrc` per tenant. Pairs with the existing daily enrichment
    refresh so KEV / EPSS / patch info all stay current.

All tasks are best-effort. A failure on one vuln logs + continues; we
never poison-pill the queue.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from ..celery_app import celery_app
from .base import TenantTask

logger = logging.getLogger(__name__)

# Skip re-syncing a vuln whose `psirt_synced_at` is fresher than this.
# Microsoft's KB → CVE map is essentially immutable post-disclosure, so a
# 7-day window keeps the work bounded without sacrificing freshness.
MIN_RESYNC_DAYS = 7


@celery_app.task(
    base=TenantTask,
    bind=True,
    name="grc.tasks.patch_intel.sync_msrc_vuln",
    queue="parsing",
    max_retries=2,
    default_retry_delay=60,
)
def sync_msrc_vuln(self, tenant_slug: str, vuln_id: int, db: Session = None) -> dict:
    """Async MSRC sync for a single Vulnerability row.

    Idempotent — re-syncing replaces this row's MSRC entries with fresh ones
    while preserving entries from other PSIRTs (once those land).
    """
    from ..models import Vulnerability
    from ..modules.vuln_management.patch_intel import sync_patch_intel

    vuln = db.query(Vulnerability).filter(Vulnerability.id == vuln_id).first()
    if not vuln:
        logger.info("sync_msrc_vuln tenant=%s id=%s — vuln not found, skipping", tenant_slug, vuln_id)
        return {"status": "not_found", "vuln_id": vuln_id}
    try:
        summary = sync_patch_intel(vuln, db)
    except Exception:
        logger.exception(
            "sync_msrc_vuln failed tenant=%s vuln=%s", tenant_slug, vuln_id
        )
        return {"status": "error", "vuln_id": vuln_id}
    logger.info(
        "sync_msrc_vuln OK tenant=%s vuln=%s source=%s kb=%d advisories=%d",
        tenant_slug, vuln_id, summary.get("psirt_source"),
        summary.get("kb_count", 0), summary.get("advisory_count", 0),
    )
    return {"status": "ok", "vuln_id": vuln_id, "summary": summary}


@celery_app.task(
    base=TenantTask,
    bind=True,
    name="grc.tasks.patch_intel.bulk_sync_msrc",
    queue="parsing",
    max_retries=0,
)
def bulk_sync_msrc(self, tenant_slug: str, force: bool = False, db: Session = None,
                   budget_seconds: Optional[float] = None, passes_left: Optional[int] = None) -> dict:
    """Walk every open CVE-bearing vuln in the tenant and sync MSRC patch info.

    `force=False` (default) skips rows synced within MIN_RESYNC_DAYS so the
    daily beat job stays bounded. `force=True` is for the manual
    "Sync All Patch Info" backfill endpoint.
    """
    from ..models import Vulnerability
    from ..modules.vuln_management.patch_intel import sync_patch_intel

    terminal = (
        "resolved", "remediated", "verified", "closed",
        "accepted", "false_positive", "auto_closed_decommissioned",
        "auto_closed_fixed",
    )
    query = (
        db.query(Vulnerability)
        .filter(~Vulnerability.status.in_(terminal))
        .filter(Vulnerability.cve_id.isnot(None))
    )
    if not force:
        cutoff = datetime.utcnow() - timedelta(days=MIN_RESYNC_DAYS)
        # Refresh rows that have never been synced (NULL) or are stale.
        query = query.filter(
            (Vulnerability.psirt_synced_at.is_(None))
            | (Vulnerability.psirt_synced_at < cutoff)
        )

    from grc.tasks.vulnerabilities import (MAX_PASSES, PASS_SECONDS, queue_next_pass, rows_oldest_sync_first,
                                           walk_within_budget)
    counts = {"synced": 0, "non_microsoft": 0, "msrc_unavailable": 0, "failed": 0}
    failed_ids = []

    def step(vuln):
        summary = sync_patch_intel(vuln, db)
        errors = summary.get("errors") or []   # msrc_unavailable = network error: not stamped, retried tomorrow
        counts["non_microsoft" if "not_a_microsoft_cve" in errors else "msrc_unavailable" if "msrc_unavailable" in errors
               else "synced"] += 1

    def on_error(vuln_id):
        counts["failed"] += 1
        failed_ids.append(vuln_id)
        logger.exception("bulk_sync_msrc: row failed tenant=%s vuln=%s", tenant_slug, vuln_id)

    total, rows = rows_oldest_sync_first(db, query, Vulnerability.psirt_synced_at)
    done, stopped = walk_within_budget(db, rows, PASS_SECONDS if budget_seconds is None else budget_seconds,
                                       step, on_error)
    next_pass = queue_next_pass(self, stopped, MAX_PASSES if passes_left is None else passes_left,
                                tenant_slug=tenant_slug, force=force)
    # a failed row isn't stamped, so it stays at the front tomorrow: name the first few so it gets noticed
    logger.info("bulk_sync_msrc tenant=%s: %d of %d done (synced %d, non-Microsoft %d, MSRC unreachable %d, failed %d%s)%s",
                tenant_slug, done, total, counts["synced"], counts["non_microsoft"], counts["msrc_unavailable"],
                counts["failed"],
                f", first ids {failed_ids[:5]}" if failed_ids else "",
                "; pass budget spent, next pass queued" if next_pass else "; stopped, tomorrow continues" if stopped else "")
    return {"status": "ok", "total": total, "done": done, **counts, "stopped_early": stopped,
            "next_pass_queued": next_pass}


@celery_app.task(
    bind=True,
    name="grc.tasks.patch_intel.daily_patch_intel_refresh",
    queue="parsing",
    max_retries=0,
)
def daily_patch_intel_refresh(self) -> dict:
    """Daily fan-out: dispatch `bulk_sync_msrc` for every active tenant.

    Runs on the Celery beat schedule alongside the daily enrichment refresh
    so KEV / EPSS / MSRC patch info all stay current on the same cadence.
    """
    from ..db import MasterSession
    from ..models import Tenant

    master = MasterSession()
    try:
        tenants = master.query(Tenant.slug).filter(Tenant.is_active.is_(True)).all()
        slugs = [t.slug for t in tenants if t.slug]
    finally:
        master.close()

    dispatched = 0
    for slug in slugs:
        try:
            bulk_sync_msrc.delay(tenant_slug=slug, force=False)
            dispatched += 1
        except Exception:
            logger.exception("daily_patch_intel_refresh: dispatch failed for tenant=%s", slug)

    logger.info(
        "daily_patch_intel_refresh DONE: dispatched=%d/%d", dispatched, len(slugs)
    )
    return {"status": "ok", "tenants_dispatched": dispatched}
