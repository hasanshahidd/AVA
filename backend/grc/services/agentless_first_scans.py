"""Agentless parity with the agent's enrolment: the FIRST time an asset is connected agentless (a login tested and
saved), its first CIS sweep and its first vulnerability scan start by themselves, exactly as the agent's first report
starts them (agents_router._auto_cis_first_scan / _auto_vuln_first_scan). The user can still rescan by hand.

Same code as the buttons, so each asset type is scanned the way it is scanned today:
  CIS  -> agents_router._first_cis_scan -> compliance_plugins._do_scan_all (benchmark from os_normalized, the
          connection pick_for_asset chooses: WinRM / SSH / SQL / LDAP / cloud); fire-once on "no CIS run yet".
  vuln -> vuln_management.routers.scan._launch_find_scan (assess() routes the lane from the asset type, credentialed
          with the asset's saved login, FIND-ONLY: run_id=None, nothing is exploited).

Safety:
  * each scan fires only while the asset has none of its kind (no CIS run / no vulnerability scan job yet): durable,
    and a step that was skipped (no benchmark yet, login refused, server restarted) is retried on the next connect;
  * the outcome is kept in platform_properties["agentless_first_scan"];
  * never for an agent-managed asset (the agent path owns it) or a tracked-software child (its setup flow scans it);
  * network devices and databases get CIS only; their vulnerability scan stays manual (see MANUAL_ONLY_LANES);
  * a small shared worker pool (AGENTLESS_FIRST_SCAN_WORKERS, default 2) so a bulk connect of many devices queues
    instead of starting dozens of scans at once on one backend process; each worker waits for its vuln job;
  * runs in the background and never raises into the connect request.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Dict, Optional

log = logging.getLogger(__name__)

KEY = "agentless_first_scan"
_VULN_WAIT_S = int(os.environ.get("AGENTLESS_FIRST_SCAN_VULN_WAIT_S", "5400"))   # >= the scan wall-clock ceiling
_POLL_S = 10
_TERMINAL = ("done", "failed", "cancelled", "canceled")
# Network devices and databases are NOT vulnerability-scanned automatically: those lanes try SNMP community strings,
# default DB logins and Oracle SID guesses at full speed (no throttle yet) - on a bank's production router or DB that
# can lock accounts or trip alarms. Their CIS check still runs; their vuln scan stays on the Rescan button.
# shortcut: lane-level opt-out, until those lanes get a gentle profile; then empty this.
MANUAL_ONLY_LANES = ("network", "database", "databases")
MANUAL_ONLY = "manual only (network device / database lane)"

_pool_lock = threading.Lock()
_pool: Optional[ThreadPoolExecutor] = None
_pending: set = set()          # (tenant_id, asset_id) queued or running in this process


def _workers() -> int:
    try:
        return max(1, min(8, int(os.environ.get("AGENTLESS_FIRST_SCAN_WORKERS", "2"))))
    except ValueError:
        return 2


def _get_pool() -> ThreadPoolExecutor:
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = ThreadPoolExecutor(max_workers=_workers(), thread_name_prefix="agentless-first-scan")
        return _pool


def fire_first_scans(engine, tenant_id: int, asset_id: Optional[int], reason: str,
                     tenant_slug: Optional[str] = None) -> bool:
    """Queue the first CIS + vulnerability scan of an agentlessly connected asset. Call it AFTER the caller's commit
    (the worker opens its own session and must see the new connection). Returns True when queued. Never raises."""
    try:
        if not engine or not tenant_id or not asset_id:
            return False
        if os.environ.get("AGENTLESS_FIRST_SCAN_DISABLED", "").strip().lower() in ("1", "true", "yes"):
            return False
        k = (int(tenant_id), int(asset_id))
        with _pool_lock:
            if k in _pending:
                return False
            _pending.add(k)
        _get_pool().submit(_run, engine, int(tenant_id), int(asset_id), reason, tenant_slug)
        return True
    except Exception:  # noqa: BLE001 — a connect must never fail because of this
        log.exception("agentless first scans: could not queue asset %s", asset_id)
        return False


def fire_first_scans_for(db, asset_id: Optional[int], reason: str) -> bool:
    """fire_first_scans from a request/worker session (takes its engine, tenant and slug)."""
    try:
        from grc.models import ITAsset
        a = db.get(ITAsset, asset_id) if asset_id else None
        if a is None:
            return False
        return fire_first_scans(db.get_bind(), a.tenant_id, a.id, reason, (db.info or {}).get("tenant_slug"))
    except Exception:  # noqa: BLE001
        log.exception("agentless first scans: could not queue asset %s", asset_id)
        return False


def skip_reason(db, asset) -> Optional[str]:
    """Why this asset gets no automatic first scan (None = it does)."""
    if asset is None:
        return "no_asset"
    if asset.parent_asset_id and (asset.asset_type or "").lower() == "application":
        return "tracked_software"       # its setup flow starts its own CIS + vuln scan
    if (getattr(asset, "lifecycle_state", None) or "").lower() in ("decommissioned", "retired"):
        return "decommissioned"
    try:
        from grc.modules.pentest import service as pt
        if pt._is_agent_managed(db, asset.id, [asset.tenant_id]):
            return "agent_managed"      # the agent's enrolment fires its own first scans
    except Exception:  # noqa: BLE001 — unknown = do not guess; treat as agentless
        pass
    need = _needed(db, asset)
    started_here = isinstance((asset.platform_properties or {}).get(KEY) if isinstance(asset.platform_properties, dict)
                              else None, dict)
    if not any(need.values()) or (not started_here and not all(need.values())):
        return "scanned_before"     # done, or an asset scanned before this existed: left to its owner's rescans
    return None


def _needed(db, asset) -> Dict[str, bool]:
    """FIRST means first: a scan kind the asset ever had is left to its owner's rescans, so a deploy never starts
    surprise scans on assets that were connected and scanned before this existed."""
    from grc.models import PentestScanJob
    from grc.models._37_artifact_catalog_tenant_artifacts import CompliancePluginRun
    pp = asset.platform_properties if isinstance(asset.platform_properties, dict) else {}
    manual = isinstance(pp.get(KEY), dict) and pp[KEY].get("vuln") == MANUAL_ONLY   # settled: never auto
    return {
        "cis": db.query(CompliancePluginRun.id).filter(CompliancePluginRun.tenant_id == asset.tenant_id,
                                                       CompliancePluginRun.asset_id == asset.id).first() is None,
        "vuln": not manual and db.query(PentestScanJob.id).filter(PentestScanJob.tenant_id == asset.tenant_id,
                                                   PentestScanJob.asset_id == asset.id).first() is None,
    }


def _session(engine, tenant_slug: Optional[str]):
    from sqlalchemy.orm import sessionmaker
    s = sessionmaker(bind=engine, expire_on_commit=False)()
    if tenant_slug:
        s.info["tenant_slug"] = tenant_slug
    return s


def _record(db, asset_id: int, **fields) -> None:
    from grc.models import ITAsset
    a = db.get(ITAsset, asset_id)
    if a is None:
        return
    pp = dict(a.platform_properties) if isinstance(a.platform_properties, dict) else {}
    cur = dict(pp.get(KEY) or {})
    cur.update(fields)
    pp[KEY] = cur
    a.platform_properties = pp
    db.commit()


def _claim(db, asset_id: int, reason: str):
    """(skip reason, steps to run). Records the attempt; the row lock serialises two connects of the same asset."""
    from grc.models import ITAsset
    a = db.query(ITAsset).filter(ITAsset.id == asset_id).with_for_update().first()
    why = skip_reason(db, a)
    if why:
        db.rollback()
        return why, {}
    need = _needed(db, a)
    pp = dict(a.platform_properties) if isinstance(a.platform_properties, dict) else {}
    prev = pp.get(KEY) if isinstance(pp.get(KEY), dict) else {}
    pp[KEY] = {**prev, "at": datetime.utcnow().isoformat(), "reason": reason,
               **{k: "queued" for k, v in need.items() if v}}
    a.platform_properties = pp
    db.commit()
    return None, need


def _run(engine, tenant_id: int, asset_id: int, reason: str, tenant_slug: Optional[str]) -> None:
    db = None
    try:
        db = _session(engine, tenant_slug)
        why, need = _claim(db, asset_id, reason)
        if why:
            log.info("agentless first scans: asset %s skipped (%s)", asset_id, why)
            return
        log.warning("agentless first scans: asset %s (%s) - %s", asset_id, reason,
                    " + ".join(k for k, v in need.items() if v))
        if need.get("cis"):
            _record(db, asset_id, cis=_cis(db, tenant_id, asset_id))
        if need.get("vuln"):
            _record(db, asset_id, **_vuln(db, tenant_id, asset_id))
    except Exception:  # noqa: BLE001
        log.exception("agentless first scans of asset %s failed (non-fatal)", asset_id)
        try:
            if db is not None:
                db.rollback()
                _record(db, asset_id, error="unexpected error; see the server log")
        except Exception:  # noqa: BLE001
            pass
    finally:
        with _pool_lock:
            _pending.discard((tenant_id, asset_id))
        if db is not None:
            db.close()


def _cis(db, tenant_id: int, asset_id: int) -> str:
    """The agent's own fire-once CIS sweep, without an agent id (durable guard: no CIS run yet for the asset)."""
    from grc.routers.agents_router import _first_cis_scan
    return _first_cis_scan(db, tenant_id, asset_id, None)


def _vuln(db, tenant_id: int, asset_id: int) -> Dict[str, Any]:
    """The register's find-scan (as the Rescan button), credentialed when a login is on file; waits for the job so the
    worker pool really bounds how many scans run at once."""
    from fastapi import HTTPException
    from grc.models import PentestScanJob
    from grc.modules.vuln_management.routers.scan import _launch_find_scan
    busy = (db.query(PentestScanJob.id)
            .filter(PentestScanJob.tenant_id == tenant_id, PentestScanJob.asset_id == asset_id,
                    PentestScanJob.status.in_(("queued", "running"))).first())
    if busy:
        return {"vuln": f"already running (job {busy[0]})"}
    db.rollback()   # no read transaction held across assess()'s slow AI routing (it blocks DDL on a backend start)
    try:
        job = _launch_find_scan(db, asset_id, [tenant_id], allow_uncredentialed=False, coverage="auto",
                                refuse_lanes=MANUAL_ONLY_LANES)
    except HTTPException as e:   # 409 agent-managed / login required, 422 no scanner or address: honest skip
        if "scanned on request only" in str(e.detail):
            return {"vuln": MANUAL_ONLY}
        return {"vuln": f"skipped: {e.detail}"[:300]}
    job_id = (job or {}).get("job_id") or (job or {}).get("id")
    if not job_id:
        return {"vuln": "not started"}
    deadline = time.monotonic() + _VULN_WAIT_S
    status = "queued"
    while time.monotonic() < deadline:
        time.sleep(_POLL_S)
        db.expire_all()
        row = db.get(PentestScanJob, job_id)
        status = (row.status or "") if row is not None else "gone"
        db.rollback()   # end the read transaction: never sit idle-in-transaction for the whole scan
        if status in _TERMINAL or row is None:
            break
    return {"vuln": status, "vuln_job_id": job_id}
