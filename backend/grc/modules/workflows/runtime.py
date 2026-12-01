"""Background runtime: one daemon thread per API process.

Every tick (WORKFLOWS_TICK_SECONDS, default 5) for each active tenant:
  1. claim pending wf_events and start the subscribed workflows
  2. advance queued runs (for_each children, step-budget overflow)
  3. resume waiting runs whose timer / approval deadline passed
  4. fire due scheduled workflows
and every 60 s, the periodic checks that are not model events (vulnerability due dates).

Every claim is a compare-and-set UPDATE, so several API processes can run the loop
without double-starting anything. Disable with DISABLE_WORKFLOWS_RUNTIME=1.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from typing import Dict
from datetime import datetime, timedelta

from sqlalchemy import and_, update
from sqlalchemy.orm import Session

from . import engine
from . import formulas as F
from .hooks import emit
from .models import WfApproval, WfEvent, WfRun, WfStep, WfWorkflow

logger = logging.getLogger(__name__)

_thread: threading.Thread | None = None
_stop = threading.Event()
_last_periodic = 0.0


def _claim(db: Session, model, row_id: int, where, values: dict) -> bool:
    res = db.execute(update(model).where(and_(model.id == row_id, *where)).values(**values))
    db.commit()
    return res.rowcount == 1


def process_events(db: Session, limit: int = 100) -> int:
    ids = [r.id for r in db.query(WfEvent.id).filter(WfEvent.status == "pending").order_by(WfEvent.id).limit(limit)]
    n = 0
    for eid in ids:
        if not _claim(db, WfEvent, eid, [WfEvent.status == "pending"], {"status": "claimed"}):
            continue
        ev = db.query(WfEvent).filter(WfEvent.id == eid).first()
        try:
            started = engine.dispatch_event(db, ev)
            ev.status, ev.runs_started = "done", started
        except Exception as e:  # noqa: BLE001
            db.rollback()
            ev = db.query(WfEvent).filter(WfEvent.id == eid).first()
            ev.status, ev.error = "failed", f"{type(e).__name__}: {e}"[:2000]
            logger.exception("workflows: event %s (%s) failed", eid, ev.name)
        ev.processed_at = datetime.utcnow()
        db.commit()
        n += 1
    return n


def process_queued(db: Session, limit: int = 50) -> int:
    rows = (db.query(WfRun.id, WfRun.workflow_id, WfRun.parent_run_id, WfRun.started_at)
            .filter(WfRun.status == "queued").order_by(WfRun.id).limit(limit).all())
    n = 0
    full: set = set()
    for rid, wf_id, parent_id, started_at in rows:
        if parent_id is None and started_at is None:  # a new top-level run: respect max_concurrent_runs
            wf = db.get(WfWorkflow, wf_id)
            if wf_id in full or (wf and engine.at_capacity(db, wf)):
                full.add(wf_id)  # oldest first: later runs of a full workflow keep waiting their turn
                continue
        if _claim(db, WfRun, rid, [WfRun.status == "queued"], {"status": "running"}):
            engine.advance(db, db.query(WfRun).filter(WfRun.id == rid).first())
            n += 1
    return n


def process_due_waits(db: Session, limit: int = 50) -> int:
    now = datetime.utcnow()
    rows = (db.query(WfRun.id, WfRun.resume_at, WfRun.current_node_id)
            .filter(WfRun.status == "waiting", WfRun.resume_at.isnot(None), WfRun.resume_at <= now)
            .limit(limit).all())
    n = 0
    for rid, resume_at, node_id in rows:
        if not _claim(db, WfRun, rid, [WfRun.status == "waiting", WfRun.resume_at == resume_at], {"resume_at": None}):
            continue
        run = db.query(WfRun).filter(WfRun.id == rid).first()
        node = engine._node(run.graph or {}, node_id) or {}
        if node.get("type") == "approval":  # approval deadline passed
            appr = (db.query(WfApproval).filter(WfApproval.run_id == rid, WfApproval.node_id == node_id,
                                                WfApproval.status == "pending").first())
            # same compare-and-set as decide_approval: if a person decided first, their decision resumes the run
            if not appr or not _claim(db, WfApproval, appr.id, [WfApproval.status == "pending"],
                                      {"status": "expired", "decided_at": now}):
                continue
            edge = "approved" if appr.on_timeout == "approve" else "rejected"
            run.vars = {**(run.vars or {}), node_id: {"decision": edge, "timed_out": True}}
            db.commit()
            engine.resume(db, run, edge)
        else:
            engine.resume(db, run, "")
        n += 1
    return n


def process_joins(db: Session, limit: int = 200) -> int:
    """Resume parallel / sub-workflow steps whose child runs have all finished."""
    # ponytail: scans waiting runs in Python; add an indexed 'joining' flag if thousands wait at once
    n = 0
    for run in db.query(WfRun).filter(WfRun.status == "waiting", WfRun.resume_at.is_(None)).order_by(WfRun.id).limit(limit):
        if (run.vars or {}).get("_join") and engine.finish_join(db, run):
            n += 1
    return n


def process_schedules(db: Session) -> int:
    now = datetime.utcnow()
    due = (db.query(WfWorkflow).filter(WfWorkflow.enabled.is_(True), WfWorkflow.trigger_type == "schedule",
                                       WfWorkflow.next_run_at.isnot(None), WfWorkflow.next_run_at <= now).all())
    n = 0
    for wf in due:
        try:
            nxt = engine.next_fire(wf.schedule_cron or "", now, wf.timezone)
        except Exception:  # noqa: BLE001
            nxt = None
        if not _claim(db, WfWorkflow, wf.id, [WfWorkflow.next_run_at == wf.next_run_at], {"next_run_at": nxt}):
            continue
        db.refresh(wf)
        bh = wf.business_hours or {}
        if bh.get("schedule_only") and not F.in_business_hours(now, bh, wf.timezone):
            continue  # outside business hours: skip this fire (next one is already set)
        engine.start_run(db, wf, trigger_type="schedule", payload={"fired_at": now.isoformat()})
        n += 1
    return n


PERIODIC_EVENTS = ["vulnerability.sla_breached", "vulnerability.sla_warning", "agent.offline", "asset.stale"]


def periodic_checks(db: Session, tenant_id: int) -> int:
    """Vulnerability due-date events, only when some enabled workflow listens for them."""
    from grc.models import Vulnerability

    wanted = {r.trigger_event for r in db.query(WfWorkflow.trigger_event).filter(
        WfWorkflow.enabled.is_(True), WfWorkflow.trigger_type == "event",
        WfWorkflow.trigger_event.in_(PERIODIC_EVENTS))}
    if not wanted:
        return 0
    from .hooks import _agent_payload, _asset_payload, _vuln_payload
    now = datetime.utcnow()
    n = 0
    if "agent.offline" in wanted:
        from grc.models import ComplianceAgent
        for a in db.query(ComplianceAgent).filter(ComplianceAgent.status == "active",
                                                  ComplianceAgent.last_heartbeat_at.isnot(None),
                                                  ComplianceAgent.last_heartbeat_at < now - timedelta(minutes=10)).limit(500):
            n += emit(db, tenant_id, "agent.offline", _agent_payload(a), f"{a.id}:{a.last_heartbeat_at.isoformat()}")
    if "asset.stale" in wanted:
        from grc.models import ITAsset
        for a in db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id, ITAsset.last_seen_at.isnot(None),
                                          ITAsset.last_seen_at < now - timedelta(days=30)).limit(500):
            n += emit(db, tenant_id, "asset.stale", _asset_payload(a), f"{a.id}:{a.last_seen_at.date().isoformat()}")
    open_q = db.query(Vulnerability).filter(Vulnerability.tenant_id == tenant_id,
                                            Vulnerability.status.in_(["open", "in_progress"]),
                                            Vulnerability.due_date.isnot(None))
    if "vulnerability.sla_breached" in wanted:
        for v in open_q.filter(Vulnerability.due_date < now).limit(500):
            n += emit(db, tenant_id, "vulnerability.sla_breached", _vuln_payload(v), f"{v.id}:{v.due_date.isoformat()}")
    if "vulnerability.sla_warning" in wanted:
        for v in open_q.filter(Vulnerability.due_date >= now, Vulnerability.due_date < now + timedelta(days=3)).limit(500):
            n += emit(db, tenant_id, "vulnerability.sla_warning", _vuln_payload(v), f"{v.id}:{v.due_date.isoformat()}")
    db.commit()
    return n


REMATCH_SECONDS = 300
_last_rematch: Dict[int, float] = {}


def tick_tenant(db: Session, tenant_id: int, periodic: bool) -> None:
    if periodic:
        periodic_checks(db, tenant_id)
        if time.monotonic() - _last_rematch.get(tenant_id, 0.0) >= REMATCH_SECONDS:
            _last_rematch[tenant_id] = time.monotonic()
            try:
                from .advisory_watch import rematch
                rematch(db, tenant_id)
            except Exception:  # noqa: BLE001 — advisories must never stop the workflow runtime
                db.rollback()
                logger.warning("workflows: advisory re-match failed for tenant %s", tenant_id, exc_info=True)
    process_schedules(db)
    process_events(db)
    process_queued(db)
    process_due_waits(db)
    process_joins(db)


def _loop() -> None:
    global _last_periodic
    from grc.db import iter_tenant_sessions

    tick = float(os.getenv("WORKFLOWS_TICK_SECONDS", "5") or 5)
    logger.info("workflows runtime started (tick=%ss)", tick)
    while not _stop.is_set():
        periodic = time.monotonic() - _last_periodic >= 60
        if periodic:
            _last_periodic = time.monotonic()
        try:
            for tid, slug, sess in iter_tenant_sessions():
                try:
                    tick_tenant(sess, tid, periodic)
                except Exception:  # noqa: BLE001 — one tenant never stops the others
                    sess.rollback()
                    logger.exception("workflows runtime: tenant %s tick failed", slug)
        except Exception:  # noqa: BLE001
            logger.exception("workflows runtime: tick failed")
        _stop.wait(tick)
    logger.info("workflows runtime stopped")


def start_runtime() -> None:
    global _thread
    if os.getenv("DISABLE_WORKFLOWS_RUNTIME", "").strip().lower() in ("1", "true", "yes", "on"):
        logger.info("workflows runtime disabled by DISABLE_WORKFLOWS_RUNTIME")
        return
    if _thread and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="workflows-runtime", daemon=True)
    _thread.start()


def stop_runtime() -> None:
    _stop.set()


def is_running() -> bool:
    return bool(_thread and _thread.is_alive())
