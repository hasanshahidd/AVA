"""
Celery application for the GRC platform.

Production-grade job runtime configured for the multi-tenant
per-database-per-tenant architecture:

  * Redis as broker AND result backend (different DB indices to keep keys
    namespaced cleanly).
  * Late acknowledgements + reject_on_worker_lost so a worker crash mid-task
    doesn't lose the work — the message is requeued.
  * Per-task time limits (soft + hard) so a runaway LLM call can't hang a
    worker forever.
  * Visibility timeout sized for our longest task (framework parse can take
    ~10 minutes), so tasks aren't redelivered while still running.
  * Worker prefetch=1 so a slow tenant doesn't reserve a queue of fast jobs
    behind a long one (fair queueing).
  * Task autodiscovery from `grc.tasks` modules.

Workers should always be started against the same code tree so import paths
match (no remote-only handlers).
"""

from __future__ import annotations

import logging
import os
from typing import Any

from celery import Celery
from celery.signals import (
    setup_logging,
    task_failure,
    task_prerun,
    task_postrun,
    worker_process_init,
)
from dotenv import load_dotenv

# Load the same .env the FastAPI app uses so workers see DB URLs, secrets, etc.
load_dotenv()

logger = logging.getLogger(__name__)

from .config import (
    REDIS_URL,
    CELERY_BROKER_URL as BROKER_URL,
    CELERY_RESULT_BACKEND as RESULT_BACKEND,
)


celery_app = Celery(
    "grc",
    broker=BROKER_URL,
    backend=RESULT_BACKEND,
    include=[
        "grc.tasks.base",
        # Vulnerability enrichment — dispatched by ingestion adapters and the
        # daily beat refresh. Runs on the existing `parsing` queue so no new
        # worker service is required.
        "grc.tasks.vulnerabilities",
        # Phase 6 — Vendor patch intelligence (MSRC). Shares the parsing
        # queue with vuln enrichment until the dedicated `enrichment` queue
        # spins up (Track C).
        "grc.tasks.patch_intel",
        # Phase 8 — Exception workflow expiry sweep. Light per-tenant
        # task that fans out daily; lives on `parsing` until the dedicated
        # `notification` queue spins up.
        "grc.tasks.exceptions",
        # Phase 7 — Cloud connector sync. Lives on `parsing` until the
        # dedicated `sync` queue spins up.
        "grc.tasks.cloud_sync",
        # External connector framework — Ticketing/SIEM/Pen-test/Collab/Transcribe.
        "grc.tasks.connectors",
        "grc.tasks.netcfg",  # network config backup (grc/modules/netcfg)
        # Traffic analysis retention + business-service SLA checks (grc/modules/netflow, netsvc).
        "grc.tasks.netflow",
        # Scheduled asset discovery — beat-driven campaign fan-out.
        "grc.tasks.discovery",
        # Scheduled API scans (API catalogue) — beat-driven, same pattern as discovery.
        "grc.tasks.api_security",
        # Help Desk CMDB ← inventory auto-sync (beat-driven, every 6h).
        "grc.tasks.helpdesk_cmdb",
        # Pen-test scan-job zombie reconciler — beat-driven server-side sweep so a
        # runaway/hung scan is bounded even when nobody opens the Scan sessions page.
        "grc.tasks.pentest_reconcile",
        # CIS dashboard tables: nightly rebuild per tenant (scans rebuild their own asset as results land).
        "grc.tasks.cis_dashboard",
        # Scheduled report e-mails — beat-driven fan-out of due schedules.
        "grc.modules.report_scheduler.tasks",
        "grc.modules.advisories.tasks",
        # Help Desk SLA-breach auto-escalation (L1 -> L2 -> L3), beat-driven.
        "grc.tasks.helpdesk_escalation",
        # Help Desk email -> ticket inbox poll, beat-driven.
        "grc.tasks.helpdesk_mail",
        "grc.tasks.contracts_renewal",
        # Help Desk preventive maintenance (recurring scheduled tickets), beat-driven.
        "grc.tasks.helpdesk_maintenance",
        "grc.tasks.helpdesk_digest",  # Help Desk per-agent daily digest email (night-b)
        "grc.tasks.helpdesk_itsm_sync",  # Help Desk two-way ITSM sync poll (itsm-sync)
        "grc.tasks.helpdesk_directory_sync",  # Help Desk scheduled directory sync: Entra or AD/LDAP (mail-ldap, r5)
        "grc.modules.ai_evaluations.tasks",  # LLM evaluation experiments (long AI work, per-prompt commits)
        "grc.tasks.ai_gateway",  # customer AI gateway request-log retention purge
        "grc.modules.ai_observability.tasks",  # AI observability: retention purge, online eval jobs, findings sweep
        "grc.modules.ai_keys.tasks",  # AI keys on PCs: hourly provider usage pull for watched accounts
        "grc.modules.platform_backup.tasks",  # Administration > Backups: daily whole-platform backup + "Back up now"
    ],
)

celery_app.conf.update(
    # ── Serialization ────────────────────────────────────────────────────────
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,

    # ── Reliability ──────────────────────────────────────────────────────────
    # Don't ack a task until the handler returns. If a worker dies mid-task,
    # the broker redelivers the message to another worker.
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,

    # Result lifetime: 24h. Keep just long enough for a UI to poll status.
    result_expires=24 * 60 * 60,
    result_extended=True,

    # ── Time limits ──────────────────────────────────────────────────────────
    # Soft limit raises an exception inside the task (clean cleanup possible).
    # Hard limit kills the worker process (protection against true hangs).
    task_soft_time_limit=15 * 60,   # 15 min
    task_time_limit=20 * 60,        # 20 min
    # Visibility timeout must be >= longest expected task so Redis doesn't
    # redeliver a still-running message to another worker.
    broker_transport_options={
        "visibility_timeout": 30 * 60,  # 30 min
    },

    # ── Routing ──────────────────────────────────────────────────────────────
    # Queue inventory (worker -Q flag should subscribe to the relevant set):
    #   default       — short interactive tasks (<5s)
    #   parsing       — long AI-heavy tasks (framework parse, gap analysis)
    #   maintenance   — periodic / housekeeping
    #   enrichment    — Track C (Phase 5+): NVD/EPSS/KEV/MSRC + future cloud
    #                   enrichment HTTP work. Currently empty; vuln enrichment
    #                   shares `parsing` for backward compat. Future phases
    #                   (6 MSRC patch sync, 9 reporting aggregations) will
    #                   route their tasks here so they don't compete with
    #                   AI parse runs for worker slots.
    #   sync          — Track C (Phase 7): cloud asset/vulnerability sync
    #                   (AWS Inspector, Azure Defender, GCP SCC). Long-poll
    #                   work that benefits from a dedicated worker pool.
    #   notification  — Track C (Phase 8): exception-expiry notifications,
    #                   stale-asset reminders, scheduled report emails. Short
    #                   bursts of fan-out, isolated so a stuck email send
    #                   can't block enrichment or sync work.
    # No existing routes are changed below — `parsing` keeps owning vuln
    # enrichment until a future PR explicitly opts it into `enrichment`.
    task_default_queue="default",
    task_routes={
        # Vuln enrichment shares the parsing queue — same worker can handle
        # it; the work is light (HTTP calls + a small DB write per row).
        "grc.tasks.vulnerabilities.*": {"queue": "parsing"},
        # Phase 6 — patch intelligence shares `parsing` for now. When the
        # `enrichment` queue + worker land we'll flip this to {"queue":
        # "enrichment"} without touching task code.
        "grc.tasks.patch_intel.*": {"queue": "parsing"},
        # Phase 8 — exception workflow sweep. Same story: shares `parsing`
        # until the dedicated `notification` queue lands.
        "grc.tasks.exceptions.*": {"queue": "parsing"},
        # Phase 7 — cloud connector sync. Shares `parsing` for now.
        "grc.tasks.cloud_sync.*": {"queue": "parsing"},
        # External-connector framework (ticketing / SIEM / pentest / collab /
        # transcribe). Reuses the `parsing` queue until a dedicated worker pool
        # is justified by traffic.
        "grc.tasks.connectors.*": {"queue": "parsing"},
        "connectors.*": {"queue": "parsing"},
        # Scheduled asset discovery fan-out + per-campaign runs.
        "grc.tasks.discovery.*": {"queue": "parsing"},
        # Help Desk CMDB inventory auto-sync. Light per-tenant DB work; shares
        # `parsing` until a dedicated queue is justified.
        "grc.tasks.helpdesk_cmdb.*": {"queue": "parsing"},
        # Pen-test scan-job zombie reconciler. Light per-tenant DB sweep; shares `parsing`.
        "grc.tasks.pentest_reconcile.*": {"queue": "parsing"},
        "grc.tasks.cis_dashboard.*": {"queue": "parsing"},
        "grc.modules.report_scheduler.tasks.*": {"queue": "parsing"},
        "grc.tasks.helpdesk_escalation.*": {"queue": "parsing"},
        "grc.tasks.helpdesk_mail.*": {"queue": "parsing"},
        "grc.tasks.contracts_renewal.*": {"queue": "parsing"},
        "grc.tasks.helpdesk_maintenance.*": {"queue": "parsing"},
        "grc.tasks.helpdesk_digest.*": {"queue": "parsing"},
        "grc.tasks.helpdesk_itsm_sync.*": {"queue": "parsing"},
        "grc.tasks.helpdesk_directory_sync.*": {"queue": "parsing"},
        "grc.modules.ai_evaluations.tasks.*": {"queue": "parsing"},
    },

    # ── Beat schedule ────────────────────────────────────────────────────────
    # Daily 02:30 UTC: re-download CISA KEV, then dispatch per-tenant bulk
    # enrichment to refresh EPSS scores (which change daily) and recompute
    # composite priority. Runs in a dedicated `celery-beat` container so a
    # restart of the worker doesn't lose the schedule.
    beat_schedule={
        "vuln-enrichment-daily-refresh": {
            "task": "grc.tasks.vulnerabilities.daily_refresh",
            "schedule": 24 * 60 * 60,   # 24h cadence (Python int seconds)
            "options": {"queue": "parsing"},
        },
        # Weekly Exploit-DB mirror refresh. The CSV is ~10 MB / 47k rows — too
        # heavy for the daily KEV path — so it runs on a 7-day cadence and the
        # UI surfaces the mirror's generated_at as the as-of date.
        "exploitdb-weekly-refresh": {
            "task": "grc.tasks.vulnerabilities.refresh_exploitdb",
            "schedule": 7 * 24 * 60 * 60,
            "options": {"queue": "parsing"},
        },
        # Phase 6 — Daily PSIRT (MSRC) refresh. Stagger from the enrichment
        # refresh so the two don't compete for the same MSRC/redis pool
        # bandwidth at the same minute (the actual offset is whatever beat
        # gives them after startup; the schedules are independent counters).
        "patch-intel-daily-refresh": {
            "task": "grc.tasks.patch_intel.daily_patch_intel_refresh",
            "schedule": 24 * 60 * 60,
            "options": {"queue": "parsing"},
        },
        # Phase 8 — Daily exception-expiry sweep. Transitions approved
        # exceptions past their `exception_expires_at` to `expired` and
        # syncs the legacy `is_exception` flag so existing reports update
        # without further code changes.
        "exception-expiry-daily-sweep": {
            "task": "grc.tasks.exceptions.daily_exception_expiry_sweep",
            "schedule": 24 * 60 * 60,
            "options": {"queue": "parsing"},
        },
        # Phase 7 — Cloud connector sync fan-out. Every 6 hours; per-row
        # `sync_schedule_seconds` further filters out fresh connectors,
        # so an admin can opt a connector into hourly sync without us
        # changing beat config.
        "cloud-connector-sync-fan-out": {
            "task": "grc.tasks.cloud_sync.daily_cloud_connector_fan_out",
            "schedule": 6 * 60 * 60,
            "options": {"queue": "parsing"},
        },
        # External-connector auto-sync (ticketing / SIEM / EDR / identity / directory / pen-test /
        # collab / transcribe / CMDB). Ticks every minute; each connection syncs when its own timer
        # (connection > category > tenant default, 1 h unless an Administrator chose otherwise) is
        # due and it is not already syncing (connectors/auto_sync.py). expires: a tick still queued
        # when the next is due is dropped.
        "connectors-auto-sync": {
            "task": "connectors.sync_all_active",
            "schedule": 60,
            "options": {"queue": "parsing", "expires": 55},
        },
        # Database health checks: ticks every 5 min; each login's own cron (default hourly) decides.
        "db-health-run-due": {
            "task": "db_health.run_due",
            "schedule": 5 * 60,
            "options": {"queue": "parsing"},
        },
        # Network monitoring: poll every SNMP device's interfaces, raise / clear alarms (grc/modules/netmon).
        "netmon-poll": {
            "task": "netmon.poll_all",
            "schedule": 5 * 60,
            "options": {"queue": "parsing"},
        },
        # Network config backup + compliance, daily (grc/modules/netcfg).
        "netcfg-backup-daily": {
            "task": "netcfg.backup_all",
            "schedule": 24 * 60 * 60,
            "options": {"queue": "parsing"},
        },
        "netmon-purge-daily": {
            "task": "netmon.purge_all",
            "schedule": 24 * 60 * 60,
            "options": {"queue": "parsing"},
        },
        "ai-gateway-purge-daily": {
            "task": "ai_gateway.purge_all",
            "schedule": 24 * 60 * 60,
            "options": {"queue": "parsing"},
        },
        "ai-observability-purge-daily": {
            "task": "ai_observability.purge_all",
            "schedule": 24 * 60 * 60,
            "options": {"queue": "parsing"},
        },
        "ai-observability-evals-hourly": {
            "task": "ai_observability.evals_all",
            "schedule": 60 * 60,
            "options": {"queue": "parsing"},
        },
        "ai-keys-usage-pull-hourly": {
            "task": "ai_keys.pull_usage_all",
            "schedule": 60 * 60,
            "options": {"queue": "parsing"},
        },
        "ai-observability-findings-sweep-hourly": {
            "task": "ai_observability.sweep_findings",
            "schedule": 60 * 60,
            "options": {"queue": "parsing"},
        },
        "netflow-purge-daily": {
            "task": "netflow.purge_all",
            "schedule": 24 * 60 * 60,
            "options": {"queue": "parsing"},
        },
        "netmon-rollup": {
            "task": "netmon.rollup_all",
            "schedule": 15 * 60,
            "options": {"queue": "parsing"},
        },
        "netsvc-sla": {
            "task": "netsvc.sla_all",
            "schedule": 15 * 60,
            "options": {"queue": "parsing"},
        },
        # Scheduled asset discovery. Ticks every 5 minutes; the per-campaign
        # `schedule_seconds` + `next_run_at` decide what actually runs, so a
        # tight tick just keeps the resolution fine without over-scanning.
        "discovery-scheduled-fan-out": {
            "task": "grc.tasks.discovery.discovery_scheduled_fan_out",
            "schedule": 5 * 60,
            "options": {"queue": "parsing"},
        },
        # Scheduled API scans: every 5 minutes; per-API and catalogue schedule_seconds + next_run_at
        # decide what is queued, the tenant's parallel limit decides what starts.
        "api-scan-scheduled-fan-out": {
            "task": "grc.tasks.api_security.api_scan_fan_out",
            "schedule": 5 * 60,
            "options": {"queue": "parsing"},
        },
        # Agentless PCs' new AI chat lines between scans (the agent sends its own every minute).
        "agentless-ai-usage-refresh": {
            "task": "grc.tasks.discovery.agentless_ai_usage_refresh",
            "schedule": 10 * 60,
            "options": {"queue": "parsing"},
        },
        # Help Desk CMDB ← inventory auto-sync. Every 6h; per-tenant, non-fatal,
        # skips tenants without the CMDB tables (spec §7).
        "helpdesk-cmdb-inventory-sync": {
            "task": "grc.tasks.helpdesk_cmdb.cmdb_inventory_sync_fan_out",
            "schedule": 6 * 60 * 60,
            "options": {"queue": "parsing"},
        },
        # Pen-test scan-job zombie reconciler. Every 5 minutes — a scan runs in an
        # in-process backend thread that can die or hang; this server-side sweep
        # fails any job stuck past the wall-clock ceiling without waiting for a human
        # to open the Scan sessions page. Pure DB flip, per tenant, non-fatal.
        "cis-dashboard-nightly-refresh": {
            "task": "grc.tasks.cis_dashboard.refresh_sweep",
            "schedule": 24 * 60 * 60,
            "options": {"queue": "parsing"},
        },
        "pentest-zombie-scan-sweep": {
            "task": "grc.tasks.pentest_reconcile.reconcile_zombie_scans_sweep",
            "schedule": 5 * 60,
            "options": {"queue": "parsing"},
        },
        # Scheduled reports. Every 5 minutes; claim_due() advances next_run with a
        # compare-and-set UPDATE, so a due schedule is sent exactly once per slot.
        "scheduled-reports-fan-out": {
            "task": "grc.modules.report_scheduler.tasks.scheduled_reports_fan_out",
            "schedule": 5 * 60,
            "options": {"queue": "parsing"},
        },
        # Help Desk SLA-breach auto-escalation. Every 5 minutes; one escalation per
        # level per ticket (see helpdesk_native/escalation.py).
        "helpdesk-sla-escalation-sweep": {
            "task": "grc.tasks.helpdesk_escalation.sla_escalation_sweep",
            "schedule": 5 * 60,
            "options": {"queue": "parsing"},
        },
        # Help Desk email -> ticket. Every 2 minutes; a no-op for tenants with no
        # inbound account. expires: a run still queued when the next is due is dropped.
        "helpdesk-mail-poll": {
            "task": "grc.tasks.helpdesk_mail.poll_inboxes",
            "schedule": 2 * 60,
            "options": {"queue": "parsing", "expires": 110},
        },
        # Help Desk preventive maintenance. Every 5 minutes; the run ledger's unique
        # (schedule, occurrence) key makes each occurrence create exactly one ticket.
        "helpdesk-maintenance-run": {
            "task": "grc.tasks.helpdesk_maintenance.run_schedules",
            "schedule": 5 * 60,
            "options": {"queue": "parsing", "expires": 280},
        },
        # Help Desk daily digest: every 15 minutes; each agent's digest goes out in their chosen
        # hour (tenant time zone), once a day (digest_last_sent_on). No-op without a mailbox.
        "helpdesk-daily-digest": {
            "task": "grc.tasks.helpdesk_digest.send_digests",
            "schedule": 15 * 60,
            "options": {"queue": "parsing", "expires": 840},
        },
        # Help Desk two-way ITSM sync: every 5 minutes pull changes from external ticketing tools
        # (and push any the after-commit hook missed). Webhooks make it faster where supported.
        "helpdesk-itsm-sync-poll": {
            "task": "grc.tasks.helpdesk_itsm_sync.poll_all",
            "schedule": 5 * 60,
            "options": {"queue": "parsing", "expires": 280},
        },
        # Directory sync (Entra ID or on-prem AD/LDAP -> Help Desk contacts and CAIVA accounts): ticks
        # every minute; tenants run when their timer (5 min .. 24 h, same choices as connectors) is due.
        "helpdesk-directory-sync": {
            "task": "grc.tasks.helpdesk_directory_sync.run_due",
            "schedule": 60,
            "options": {"queue": "parsing", "expires": 55},
        },
        # Advisory automation: every minute, fetch each feed that is due (per-tenant intervals,
        # default 10 min RSS / 1 h KEV) and re-check advisories against the estate when something
        # changed. expires: a tick still queued when the next is due is dropped.
        "advisory-automation-tick": {
            "task": "grc.modules.advisories.tasks.advisory_automation_tick",
            "schedule": 60,
            "options": {"queue": "parsing", "expires": 55},
        },
        # Advisory PDF scrape (pkcert): every 5 minutes, scrape each PDF source that is due (per-tenant
        # interval, default 60 min). Up to 3 new PDFs per run, each read once for every tenant; filed
        # as pending for a person to confirm. Apart from the minute tick: a vision pass takes minutes.
        "advisory-pdf-scrape": {
            "task": "grc.modules.advisories.tasks.advisory_pdf_scrape",
            "schedule": 5 * 60,
            "options": {"queue": "parsing", "expires": 4 * 60},
        },
        # Daily whole-platform backup (every DB + uploaded file) at CAIVA_BACKUP_HOUR_UTC; the tick only
        # checks whether today's backup is due, so a restart or a missed day never skips it for long.
        "platform-backup-daily-tick": {
            "task": "grc.modules.platform_backup.tasks.platform_backup_daily_tick",
            "schedule": 15 * 60,
            "options": {"queue": "parsing", "expires": 14 * 60},
        },
        # Contract renewal alerts (bell + email via helpdesk notify, to the owner, once per term). Daily.
        "contracts-renewal-alerts": {
            "task": "grc.tasks.contracts_renewal.renewal_alerts",
            "schedule": 24 * 60 * 60,
            "options": {"queue": "parsing"},
        },
    },

    # ── Retry policy ─────────────────────────────────────────────────────────
    # Default retry behaviour for tasks that opt in via `autoretry_for`.
    task_default_retry_delay=10,
    task_default_max_retries=3,

    # ── Worker hygiene ───────────────────────────────────────────────────────
    # Recycle worker child every 200 tasks to free memory leaked by AI libs.
    worker_max_tasks_per_child=200,
    # Send-events lets `celery events` and Flower see what's running.
    worker_send_task_events=True,
    task_send_sent_event=True,
)


# ─── Logging integration with the existing FastAPI logger ─────────────────────

@setup_logging.connect
def _configure_celery_logging(**_: Any) -> None:
    """Use a single logging config so worker logs match app logs."""
    import logging as _logging
    _logging.basicConfig(
        level=_logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%H:%M:%S",
    )


# ─── Per-process engine cache management ──────────────────────────────────────

@worker_process_init.connect
def _init_worker_process(**_: Any) -> None:
    """Each Celery worker child is a separate process: it gets its own per-tenant
    engine cache. We pre-import the heavy modules a task body would need so the
    first task isn't penalised by 20+ seconds of cold-import time.

    Trade-off: worker boot is slower (~5-10s), but first-task latency drops to
    near-zero. In production with long-running workers this is the right call.
    """
    import time as _time
    started = _time.monotonic()
    from . import db as _db  # noqa: F401
    from . import models as _models  # noqa: F401  ← 7000-line ORM models
    logger.info("Celery worker process initialised in %.2fs; db + models preloaded", _time.monotonic() - started)


# ─── Lifecycle hooks ──────────────────────────────────────────────────────────

@task_prerun.connect
def _task_prerun(sender=None, task_id=None, task=None, args=None, kwargs=None, **_: Any) -> None:
    tenant = (kwargs or {}).get("tenant_slug") or (args[0] if args else None)
    logger.info("task.prerun id=%s name=%s tenant=%s", task_id, task.name if task else "?", tenant)


@task_postrun.connect
def _task_postrun(sender=None, task_id=None, task=None, args=None, kwargs=None, retval=None, state=None, **_: Any) -> None:
    logger.info("task.postrun id=%s name=%s state=%s", task_id, task.name if task else "?", state)


@task_failure.connect
def _task_failure(sender=None, task_id=None, exception=None, args=None, kwargs=None, traceback=None, einfo=None, **_: Any) -> None:
    logger.error("task.failure id=%s exc=%r", task_id, exception)


__all__ = ["celery_app"]

# -- Beat schedule store ------------------------------------------------------
# This Python has no _gdbm, so shelve falls back to ndbm, which cannot store a value
# over ~1 KB. The beat schedule entry is larger, so after the first restart every sync
# failed (_dbm.error) and no periodic task was sent again. dbm.dumb has no size limit
# and needs no extra package.
from celery.beat import PersistentScheduler as _PersistentScheduler  # noqa: E402


class _DumbShelve:
    @staticmethod
    def open(filename, writeback=False):
        import dbm.dumb
        import shelve
        return shelve.Shelf(dbm.dumb.open(filename, "c"), writeback=writeback)


class DumbShelveScheduler(_PersistentScheduler):
    persistence = _DumbShelve


celery_app.conf.beat_scheduler = "grc.celery_app:DumbShelveScheduler"
celery_app.conf.beat_schedule_filename = "celerybeat-schedule-v2"

from .services import child_follows_host  # noqa: E402,F401  tracked software follows its host's IP in worker writes too
