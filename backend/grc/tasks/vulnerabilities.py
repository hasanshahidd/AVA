"""Vulnerability enrichment Celery tasks.

Two tasks, both run on the existing `parsing` queue so no new worker
service is needed:

  * `enrich_vuln_async(tenant_slug, vuln_id)` — single-row enrichment.
    Fired by ingestion adapters (Nessus / Nexpose / NCA bridge) after a new
    vuln row is created, so the API request returns immediately while
    NVD/EPSS/KEV happens in the background.

  * `bulk_enrich_open_vulns(tenant_slug, only_with_cve=True)` — walks every
    open vuln in the tenant and re-runs enrichment on each. Used by:
    - the manual `POST /vulnerabilities/enrich-all` backfill endpoint
    - the daily Celery-beat refresh (so EPSS scores stay current)

Both tasks are best-effort. A failure on one vuln logs + continues; we
never poison-pill the queue.
"""

from __future__ import annotations

import logging
import time
from typing import Optional

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import inspect as sa_inspect

from sqlalchemy.orm import Session

from ..celery_app import celery_app
from .base import TenantTask

logger = logging.getLogger(__name__)


@celery_app.task(
    base=TenantTask,
    bind=True,
    name="grc.tasks.vulnerabilities.enrich_vuln",
    queue="parsing",
    max_retries=2,
    default_retry_delay=60,
)
def enrich_vuln(self, tenant_slug: str, vuln_id: int, db: Session = None) -> dict:
    """Async enrichment for a single Vulnerability row.

    Idempotent — calling repeatedly just refreshes the enrichment fields.
    Used by ingestion hooks (`integrations/adapters/*`) and the NCA vuln
    bridge so the user's upload returns immediately.
    """
    from ..models import Vulnerability
    from ..modules.vuln_management.enrichment import enrich_vulnerability

    vuln = db.query(Vulnerability).filter(Vulnerability.id == vuln_id).first()
    if not vuln:
        logger.info("enrich_vuln tenant=%s id=%s — vuln not found, skipping", tenant_slug, vuln_id)
        return {"status": "not_found", "vuln_id": vuln_id}
    try:
        summary = enrich_vulnerability(vuln, db)
    except Exception:
        logger.exception(
            "enrich_vuln failed tenant=%s vuln=%s", tenant_slug, vuln_id
        )
        return {"status": "error", "vuln_id": vuln_id}
    logger.info(
        "enrich_vuln OK tenant=%s vuln=%s kev=%s epss=%s priority=%s",
        tenant_slug, vuln_id, summary.get("kev_flag"),
        summary.get("epss_score"), summary.get("composite_priority"),
    )
    return {"status": "ok", "vuln_id": vuln_id, "summary": summary}


# The daily bulk tasks work in short passes: the worker may run one job at a time (help desk mail, discovery, backups),
# so a pass stops after a minute and queues the next one at the back; at most MAX_PASSES more (~10 min a tenant a day).
# Never-synced/oldest first means each pass, and the next day, continues where the last one stopped.
PASS_SECONDS = 60
MAX_PASSES = 10


def rows_oldest_sync_first(db: Session, query, stamp, chunk: int = 200):
    """(how many, the rows): never-synced first, then the longest ago, `chunk` at a time by id. yield_per held a
    server-side cursor that the per-row commit of the enrich/sync step closed ("named cursor isn't valid anymore"),
    and walking by id from the lowest every day would never reach the last rows of a large register."""
    model = query.column_descriptions[0]["entity"]
    ids = [i for (i,) in query.with_entities(model.id).order_by(stamp.asc().nullsfirst(), model.id)]

    def walk():
        for k in range(0, len(ids), chunk):
            part = ids[k:k + chunk]
            got = {r.id: r for r in db.query(model).filter(model.id.in_(part))}
            yield from (got[i] for i in part if i in got)
    return len(ids), walk()


def walk_within_budget(db: Session, rows, budget_seconds: float, step, on_error) -> tuple:
    """Run step(row) for each row until the budget is spent: (done, stopped_early). Celery's soft limit is let
    through (an `except Exception` around a row would swallow it and the hard limit would then kill the worker).
    A failed row: roll back first, then hand on_error the row's id read from the identity map, never from the
    database (after a failed flush, or for a row deleted meanwhile, touching vuln.id raises again)."""
    deadline = time.monotonic() + budget_seconds
    done = 0
    for row in rows:
        if time.monotonic() >= deadline:
            return done, True
        try:
            step(row)
        except SoftTimeLimitExceeded:
            raise
        except Exception:
            db.rollback()
            on_error(sa_inspect(row).identity[0])
        done += 1
    return done, False


def queue_next_pass(task, stopped: bool, passes_left: int, **kwargs) -> bool:
    """A pass that stopped at its budget queues one more at the back of the queue, while passes are left."""
    if not stopped or passes_left <= 0:
        return False
    task.apply_async(kwargs={**kwargs, "passes_left": passes_left - 1})
    return True


@celery_app.task(
    base=TenantTask,
    bind=True,
    name="grc.tasks.vulnerabilities.bulk_enrich_open_vulns",
    queue="parsing",
    max_retries=0,
)
def bulk_enrich_open_vulns(self, tenant_slug: str, only_with_cve: bool = True, db: Session = None,
                           budget_seconds: float = PASS_SECONDS, passes_left: int = MAX_PASSES) -> dict:
    """Walk every open vuln in the tenant and re-run enrichment.

    The daily Celery-beat refresh calls this with `only_with_cve=True` so
    we only spend time on rows that actually have something to look up.
    EPSS scores change daily, so this refresh is the mechanism that keeps
    the data warm without anyone having to click anything.
    """
    from ..models import Vulnerability
    from ..modules.vuln_management.enrichment import enrich_vulnerability

    # Only re-enrich rows that aren't in a terminal state. SLA-driven
    # remediation isn't affected by enrichment changes, so closed vulns
    # don't need refreshing.
    terminal = (
        "resolved", "remediated", "verified", "closed",
        "accepted", "false_positive", "auto_closed_decommissioned",
        "auto_closed_fixed",
    )
    query = db.query(Vulnerability).filter(~Vulnerability.status.in_(terminal))
    if only_with_cve:
        query = query.filter(Vulnerability.cve_id.isnot(None))

    failed = []

    def on_error(vuln_id):
        failed.append(vuln_id)
        logger.exception("bulk_enrich_open_vulns: row failed tenant=%s vuln=%s", tenant_slug, vuln_id)

    total, rows = rows_oldest_sync_first(db, query, Vulnerability.nvd_last_synced_at)
    done, stopped = walk_within_budget(db, rows, budget_seconds, lambda v: enrich_vulnerability(v, db), on_error)
    next_pass = queue_next_pass(self, stopped, passes_left, tenant_slug=tenant_slug, only_with_cve=only_with_cve)
    # a failed row isn't stamped, so it stays at the front tomorrow: name the first few so it gets noticed
    logger.info("bulk_enrich_open_vulns tenant=%s: %d of %d done (failed %d%s)%s", tenant_slug, done, total,
                len(failed), f", first ids {failed[:5]}" if failed else "",
                "; pass budget spent, next pass queued" if next_pass else "; stopped, tomorrow continues" if stopped else "")
    return {"status": "ok", "total": total, "done": done, "enriched": done - len(failed),
            "failed": len(failed), "stopped_early": stopped, "next_pass_queued": next_pass}


@celery_app.task(
    base=TenantTask,
    bind=True,
    name="grc.tasks.vulnerabilities.run_cpe_matcher_for_vuln",
    queue="parsing",
    max_retries=1,
    default_retry_delay=60,
)
def run_cpe_matcher_for_vuln(self, tenant_slug: str, vuln_id: int, db: Session = None) -> dict:
    """Standalone CPE matcher run for one vuln. Used by:
      * the manual "Re-run matcher" admin button on a vuln, and
      * the daily refresh below (so newly registered SoftwareIdentifier
        rows pick up existing open vulns).
    """
    from ..models import Vulnerability
    from ..modules.vuln_management.enrichment.nvd_client import fetch_nvd
    from ..services.cpe_matcher import match_cve_to_asset_ids, write_auto_links

    vuln = db.query(Vulnerability).filter(Vulnerability.id == vuln_id).first()
    if not vuln or not vuln.cve_id:
        return {"status": "skipped", "vuln_id": vuln_id}

    try:
        nvd = fetch_nvd(vuln.cve_id)
    except Exception:
        return {"status": "error", "reason": "nvd_unavailable", "vuln_id": vuln_id}
    if not nvd or not nvd.configurations:
        return {"status": "no_configurations", "vuln_id": vuln_id}

    try:
        asset_ids = match_cve_to_asset_ids(
            db,
            tenant_id=vuln.tenant_id,
            cve_id=vuln.cve_id,
            configurations=nvd.configurations,
        )
        added = write_auto_links(
            db, vuln_id=vuln.id, tenant_id=vuln.tenant_id, asset_ids=asset_ids,
        )
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("run_cpe_matcher_for_vuln failed tenant=%s vuln=%s", tenant_slug, vuln_id)
        return {"status": "error", "reason": "exception", "vuln_id": vuln_id}

    logger.info(
        "run_cpe_matcher_for_vuln tenant=%s vuln=%s added=%d",
        tenant_slug, vuln_id, added,
    )
    return {"status": "ok", "vuln_id": vuln_id, "matches_added": added}


@celery_app.task(
    bind=True,
    name="grc.tasks.vulnerabilities.daily_refresh",
    queue="parsing",
    max_retries=0,
)
def daily_refresh(self) -> dict:
    """Daily refresh: re-download CISA KEV, then dispatch bulk enrichment
    for every active tenant.

    Runs on the Celery beat schedule (typically 02:30 UTC). KEV is loaded
    once for the process — the worker that handles each tenant's bulk job
    re-uses the freshly refreshed in-memory KEV table.
    """
    from ..db import MasterSession
    from ..models import Tenant
    from ..modules.vuln_management.enrichment.kev_cache import refresh_kev_cache

    kev_ok = refresh_kev_cache()
    logger.info("daily_refresh: KEV refresh %s", "OK" if kev_ok else "FAILED")

    master = MasterSession()
    try:
        tenants = master.query(Tenant.slug).filter(Tenant.is_active.is_(True)).all()
        slugs = [t.slug for t in tenants if t.slug]
    finally:
        master.close()

    dispatched = 0
    for slug in slugs:
        try:
            bulk_enrich_open_vulns.delay(tenant_slug=slug, only_with_cve=True)
            dispatched += 1
        except Exception:
            logger.exception("daily_refresh: dispatch failed for tenant=%s", slug)

    logger.info("daily_refresh DONE: kev=%s dispatched=%d/%d", kev_ok, dispatched, len(slugs))
    return {"status": "ok", "kev_refreshed": kev_ok, "tenants_dispatched": dispatched}


@celery_app.task(
    bind=True,
    name="grc.tasks.vulnerabilities.refresh_exploitdb",
    queue="parsing",
    max_retries=0,
)
def refresh_exploitdb(self) -> dict:
    """Weekly refresh of the offline Exploit-DB CVE→exploits mirror.

    Re-downloads OffSec's files_exploits.csv, rewrites
    ``seed_data/exploit_db/cve_exploits.json``, and reloads the in-memory
    cache. Point-in-time by design — the UI surfaces ``generated_at`` so
    operators know how fresh the public-exploit signal is.
    """
    from ..modules.vuln_management.enrichment.exploitdb_cache import (
        cache_status,
        refresh_exploitdb_mirror,
    )

    ok = refresh_exploitdb_mirror()
    status = cache_status()
    logger.info(
        "refresh_exploitdb: %s generated_at=%s distinct=%s",
        "OK" if ok else "FAILED",
        status.get("generated_at"),
        (status.get("counts") or {}).get("distinct_cves"),
    )
    return {
        "status": "ok" if ok else "error",
        "generated_at": status.get("generated_at"),
        "counts": status.get("counts") or {},
    }
