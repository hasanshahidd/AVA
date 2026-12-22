"""API scans: depth, the queue (scan all / selected), the parallel limit, and schedules.

Queue: a waiting scan is a mark on the API asset (scan_queued_at, scan_queued_depth), not a job row, so the
pen-test zombie reaper (fails queued jobs after 45 min) and the restart re-drive (would run a waiting job
through the web lane's scanner) never see it. dispatch() turns marks into jobs while fewer than
max_parallel API scans run in this tenant; it runs after a queue change, after every API scan, and on the
schedule tick (Celery beat, like discovery campaigns: schedule_seconds + next_run_at).
"""
from __future__ import annotations

import threading
from datetime import datetime, timedelta

from sqlalchemy import func
from sqlalchemy.orm import Session, sessionmaker

from grc.models import ITAsset, PentestScanJob

from .models import ApiCatalogueSettings
from .service import CatalogueError, check_base_url, get_api

DEPTHS = ("basic", "medium", "deep", "super")
DEFAULT_DEPTH = "medium"
DEFAULT_PARALLEL, MAX_PARALLEL = 2, 5
MIN_SCHEDULE_S = 3600
LANE_MCP = "api-lane"
_RUNNING_FOR = timedelta(minutes=45)      # same ceiling as the engine's reaper: older "running" holds no slot
_LOCK = threading.Lock()                  # shortcut: one process; two processes may briefly exceed the limit


def depth_refusal(asset, depth: str) -> str | None:
    """Why this API may not be scanned at this depth (None = it may)."""
    if depth not in DEPTHS:
        return f"unknown depth {depth!r}"
    p = asset.platform_properties or {}
    if depth == "super" and not p.get("test_environment"):
        return "super deep sends write calls (POST/PUT/PATCH/DELETE): mark the API as test environment first"
    try:
        check_base_url(p.get("base_url") or "")
    except CatalogueError as e:
        return str(e)
    return None


def get_settings(db: Session, tid: int) -> ApiCatalogueSettings:
    s = db.query(ApiCatalogueSettings).filter(ApiCatalogueSettings.tenant_id == tid).first()
    return s or ApiCatalogueSettings(tenant_id=tid, max_parallel=DEFAULT_PARALLEL)


def settings_view(db: Session, tid: int) -> dict:
    s = get_settings(db, tid)
    return {"max_parallel": s.max_parallel or DEFAULT_PARALLEL, "schedule_seconds": s.schedule_seconds,
            "schedule_depth": s.schedule_depth, "next_run_at": s.next_run_at.isoformat() if s.next_run_at else None}


def update_settings(db: Session, tid: int, data: dict) -> dict:
    """data: any of max_parallel, schedule_seconds (None = manual only), schedule_depth."""
    s = get_settings(db, tid)
    if "max_parallel" in data and data["max_parallel"] is not None:
        s.max_parallel = max(1, min(MAX_PARALLEL, int(data["max_parallel"])))
    if "schedule_depth" in data:
        if data["schedule_depth"] not in DEPTHS + (None,):
            raise CatalogueError("Unknown depth.")
        s.schedule_depth = data["schedule_depth"]
    if "schedule_seconds" in data:
        sec = data["schedule_seconds"]
        if sec is not None and sec < MIN_SCHEDULE_S:
            raise CatalogueError("A schedule runs at most once an hour.")
        s.schedule_seconds = sec
        s.next_run_at = datetime.utcnow() + timedelta(seconds=sec) if sec else None
    db.add(s)
    db.commit()
    return settings_view(db, tid)


def set_api_schedule(db: Session, tid: int, asset_id: int, seconds: int | None, depth: str | None) -> ITAsset:
    a, _ = get_api(db, tid, asset_id)
    if a is None:
        raise CatalogueError("API not found.")
    if seconds is not None and seconds < MIN_SCHEDULE_S:
        raise CatalogueError("A schedule runs at most once an hour.")
    depth = depth or DEFAULT_DEPTH
    if depth not in DEPTHS:
        raise CatalogueError("Unknown depth.")
    if seconds and depth == "super" and not (a.platform_properties or {}).get("test_environment"):
        raise CatalogueError(depth_refusal(a, depth))
    props = dict(a.platform_properties or {})
    props.update(scan_schedule_seconds=seconds, scan_schedule_depth=depth if seconds else None,
                 scan_next_run_at=(datetime.utcnow() + timedelta(seconds=seconds)).isoformat(timespec="seconds")
                 if seconds else None)
    a.platform_properties = props
    db.commit()
    return a


def _busy_ids(db: Session, tid: int) -> set:
    return {r[0] for r in db.query(PentestScanJob.asset_id).filter(
        PentestScanJob.tenant_id == tid, PentestScanJob.find_mcp == LANE_MCP,
        PentestScanJob.status.in_(("queued", "running")),
        func.coalesce(PentestScanJob.started_at, PentestScanJob.created_at) > datetime.utcnow() - _RUNNING_FOR)}


def enqueue(db: Session, tid: int, asset_ids: list | None, depth: str, *, note_refusals: bool = False) -> dict:
    """Queue these APIs (None = every API in the catalogue) at this depth. Each API is checked on its own;
    a refusal names the reason and never stops the others."""
    q = db.query(ITAsset).filter(ITAsset.tenant_id == tid, ITAsset.asset_type == "api")
    if asset_ids is not None:
        q = q.filter(ITAsset.id.in_(asset_ids or [-1]))
    busy, queued, refused = _busy_ids(db, tid), [], []
    now = datetime.utcnow().isoformat(timespec="seconds")
    for a in q.order_by(ITAsset.id).all():
        p = dict(a.platform_properties or {})
        _, spec = get_api(db, tid, a.id)
        reason = ("no spec uploaded" if spec is None else depth_refusal(a, depth)) or (
            "already queued or running" if a.id in busy or p.get("scan_queued_at") else None)
        if reason:
            refused.append({"id": a.id, "name": a.name, "reason": reason})
            if note_refusals:
                p["last_scan_note"] = f"{now}: scheduled scan not run: {reason}"
                a.platform_properties = p
            continue
        p.update(scan_queued_at=now, scan_queued_depth=depth)
        a.platform_properties = p
        queued.append(a.id)
    db.commit()
    return {"queued": queued, "refused": refused}


def dispatch(engine, tid: int, start) -> list:
    """Start queued API scans while fewer than max_parallel run. start(job_id) runs one (thread or task)."""
    started = []
    with _LOCK:
        db = sessionmaker(bind=engine, expire_on_commit=False)()
        try:
            free = (get_settings(db, tid).max_parallel or DEFAULT_PARALLEL) - len(_busy_ids(db, tid))
            waiting = [a for a in db.query(ITAsset).filter(ITAsset.tenant_id == tid, ITAsset.asset_type == "api")
                       if (a.platform_properties or {}).get("scan_queued_at")]
            waiting.sort(key=lambda a: a.platform_properties["scan_queued_at"])
            for a in waiting[:max(0, free)]:
                p = dict(a.platform_properties)
                depth = p.pop("scan_queued_depth", None) or DEFAULT_DEPTH
                p.pop("scan_queued_at", None)
                _, spec = get_api(db, tid, a.id)
                job = PentestScanJob(tenant_id=tid, asset_id=a.id, target=(p.get("base_url") or "")[:255],
                                     lane="api", find_mcp=LANE_MCP, find_tool=f"api-lane:{depth}",
                                     credentialed=bool(spec and spec.auth_secret_encrypted), status="queued",
                                     progress=0, stage="queued")
                db.add(job)
                db.flush()
                p.update(last_scan_job_id=job.id, last_scan_at=datetime.utcnow().isoformat(timespec="seconds"),
                         last_scan_depth=depth)
                a.platform_properties = p
                db.commit()
                started.append(job.id)
        finally:
            db.close()
    for job_id in started:
        start(job_id)
    return started


def release(engine, job_id: int) -> None:
    """After a scan ends, in its own session (the scan's may be broken): a job still queued/running is marked
    failed, and when the scan did not finish cleanly its API's queue mark is cleared, so the API can be
    queued again at once and no job is later started from a stale mark."""
    db = sessionmaker(bind=engine, expire_on_commit=False)()
    try:
        job = db.get(PentestScanJob, job_id)
        if job is None or job.find_mcp != LANE_MCP:
            return
        if job.status in ("queued", "running"):
            job.status, job.finished_at = "failed", datetime.utcnow()
            job.error = job.error or "API scan stopped before it finished."
        a = db.get(ITAsset, job.asset_id)
        p = dict((a.platform_properties if a is not None else None) or {})
        if job.status == "failed" and "scan_queued_at" in p:
            p.pop("scan_queued_at", None)
            p.pop("scan_queued_depth", None)
            a.platform_properties = p
        db.commit()
    finally:
        db.close()


def thread_start(engine):
    """start() for the web process: each scan in its own daemon thread; when it ends it starts the next."""
    from .runner import run_api_scan

    def start(job_id: int) -> None:
        threading.Thread(target=run_api_scan, args=(engine, job_id), kwargs={"start_next": start}, daemon=True,
                         name=f"api-scan-{job_id}").start()
    return start


def queue_due(db: Session, tid: int, now: datetime | None = None) -> int:
    """Schedule tick: queue every API whose own schedule is due, and the rest of the catalogue when the
    catalogue schedule is due. Advances next_run at queue time (like discovery), so a slow run never
    queues twice. Returns how many APIs were queued."""
    now = now or datetime.utcnow()
    apis = db.query(ITAsset).filter(ITAsset.tenant_id == tid, ITAsset.asset_type == "api").all()
    queued = 0
    for a in apis:
        p = a.platform_properties or {}
        sec, nxt = p.get("scan_schedule_seconds"), p.get("scan_next_run_at")
        if sec and nxt and datetime.fromisoformat(nxt) <= now:
            a.platform_properties = {**p, "scan_next_run_at": (now + timedelta(seconds=sec)).isoformat(
                timespec="seconds")}
            db.commit()
            queued += len(enqueue(db, tid, [a.id], p.get("scan_schedule_depth") or DEFAULT_DEPTH,
                                  note_refusals=True)["queued"])
    s = db.query(ApiCatalogueSettings).filter(ApiCatalogueSettings.tenant_id == tid).first()
    if s and s.schedule_seconds and s.next_run_at and s.next_run_at <= now:
        s.next_run_at = now + timedelta(seconds=s.schedule_seconds)
        db.commit()
        rest = [a.id for a in apis if not (a.platform_properties or {}).get("scan_schedule_seconds")]
        if rest:
            queued += len(enqueue(db, tid, rest, s.schedule_depth or DEFAULT_DEPTH, note_refusals=True)["queued"])
    return queued
