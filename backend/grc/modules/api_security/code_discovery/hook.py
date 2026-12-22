"""Read a repository's APIs again after each repo scan finishes, without touching the pen-test engine.

The engine marks a finished scan with PentestScanJob.stage = "done" (single-asset scans) or
PentestRunAsset.scan_status = "scanned" on lane "repo" (batch runs). These ORM listeners note the asset on the
session; after that session commits, reader.start_read reads the repo in its own thread (a non-repo asset is
skipped there). The engine's own checkout is gone by then, so the read clones the repo again (shallow)."""
from __future__ import annotations

import logging

from sqlalchemy import event
from sqlalchemy.orm import Session, object_session

from grc.models._pentest_run_assets import PentestRunAsset
from grc.models._pentest_scan_jobs import PentestScanJob

logger = logging.getLogger(__name__)
_DUE = "api_code_reads_due"


def _note(target, asset_id) -> None:
    s = object_session(target)
    if s is not None and asset_id and target.tenant_id:
        s.info.setdefault(_DUE, set()).add((target.tenant_id, asset_id))


@event.listens_for(PentestScanJob.stage, "set", active_history=True)   # old value even when expired
def _scan_job_done(target, value, old, _initiator):
    if value == "done" and old != "done" and (target.lane or "").lower() != "api":
        _note(target, target.asset_id)


@event.listens_for(PentestRunAsset.scan_status, "set", active_history=True)
def _run_asset_scanned(target, value, old, _initiator):
    if value == "scanned" and old != "scanned" and (target.lane or "").lower() == "repo":
        _note(target, target.asset_id)


@event.listens_for(Session, "after_commit")
def _start_due_reads(session) -> None:
    due = session.info.pop(_DUE, None)
    if not due:
        return
    try:
        from .reader import start_read
        for tid, aid in due:
            start_read(session.get_bind(), tid, aid, trigger="after-scan")
    except Exception as e:  # noqa: BLE001 - never break the scan's commit
        logger.warning("api-code-read: after-scan start failed: %s", str(e)[:200])


@event.listens_for(Session, "after_rollback")
def _drop_due(session) -> None:
    session.info.pop(_DUE, None)
