"""Advisory automation: fetch every feed on its interval and re-check every advisory
against the estate, with no button press.

Driven by the Celery beat tick in ``tasks.py`` (ava-scheduler, every minute). Per
tenant, one cycle:
  1. fetch each enabled source that is due (its interval passed, or "Fetch now");
  2. re-check every confirmed advisory when new advisories arrived, the estate
     changed (new or closed findings, asset/software edits), "Fetch now" was
     pressed, or the re-check interval passed.
Every fetch and re-check writes an ``AdvisoryRun`` row: the run log the UI shows.
Pending (PDF) advisories are never matched here; a person confirms them first
(guardrail #10), and confirming matches at once (router.confirm_advisory).

PDF sources with a scraper (pkcert) run apart, in their own beat task (``run_pdf_scrapes``,
kind "scrape"): a scrape plus a vision pass can take minutes, too long for the minute tick.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...models import ITAsset, Vulnerability, VulnerabilityAssetLink
from .applicability import recheck_all
from .events import record_event
from .ingest import SharedPdfReader, scrape_source
from .models import AdvisoryAutomation, AdvisoryRun
from .scrapers import PDF_SOURCE_REGISTRY
from .sources import DEFAULT_FETCH_MINUTES, DEFAULT_RSS_MINUTES, SOURCE_REGISTRY
from .sync import sync_source

logger = logging.getLogger(__name__)

DEFAULT_RECHECK_MINUTES = 30
MIN_MINUTES = 5                 # floor for any interval a tenant sets (be polite to feeds)
ESTATE_DEBOUNCE = timedelta(minutes=5)   # estate changes re-check at most this often
STALE_RUN = timedelta(minutes=30)        # an unfinished run older than this is treated as dead
KEEP_RUNS = timedelta(days=30)
FETCH_LIMIT = 50
PDF_DEFAULT_MINUTES = 60
PDF_LIST_LIMIT = 25
PDF_MAX_NEW = 3   # new PDFs read per source per run: each may run a paid AI/vision pass
PDF_AUTO_SOURCES = {k: v for k, v in PDF_SOURCE_REGISTRY.items() if v["scrape"] is not None}

Fetch = Callable[[str, int], List[Any]]


def default_minutes(key: str) -> int:
    if key in PDF_SOURCE_REGISTRY:
        return PDF_DEFAULT_MINUTES
    return DEFAULT_FETCH_MINUTES.get(key, DEFAULT_RSS_MINUTES)


def get_settings(db: Session, tenant_id: int) -> AdvisoryAutomation:
    """The tenant's row, created with the defaults (automation on) the first time."""
    row = db.query(AdvisoryAutomation).filter(AdvisoryAutomation.tenant_id == tenant_id).first()
    if row is None:
        row = AdvisoryAutomation(tenant_id=tenant_id, enabled=True, recheck_minutes=DEFAULT_RECHECK_MINUTES,
                                 source_minutes={}, disabled_sources=[])
        db.add(row)
        try:
            db.flush()
        except IntegrityError:  # the tick and a page view created it at the same moment
            db.rollback()
            row = db.query(AdvisoryAutomation).filter(AdvisoryAutomation.tenant_id == tenant_id).one()
    return row


def source_minutes(cfg: AdvisoryAutomation, key: str) -> int:
    v = (cfg.source_minutes or {}).get(key)
    return max(int(v), MIN_MINUTES) if v else default_minutes(key)


def last_runs(db: Session, tenant_id: int, kind: str = "fetch") -> Dict[str, AdvisoryRun]:
    """Latest run of this kind (fetch | scrape) per source key."""
    sub = (db.query(AdvisoryRun.source_key, func.max(AdvisoryRun.id).label("mid"))
           .filter(AdvisoryRun.tenant_id == tenant_id, AdvisoryRun.kind == kind)
           .group_by(AdvisoryRun.source_key).subquery())
    rows = db.query(AdvisoryRun).join(sub, AdvisoryRun.id == sub.c.mid).all()
    return {r.source_key: r for r in rows}


def last_recheck(db: Session, tenant_id: int) -> Optional[AdvisoryRun]:
    return (db.query(AdvisoryRun).filter(AdvisoryRun.tenant_id == tenant_id, AdvisoryRun.kind == "recheck")
            .order_by(AdvisoryRun.id.desc()).first())


def next_fetch_at(cfg: AdvisoryAutomation, key: str, last: Optional[AdvisoryRun]) -> Optional[datetime]:
    if not cfg.enabled or key in (cfg.disabled_sources or []):
        return None
    if last is None:
        return datetime.utcnow()
    return last.started_at + timedelta(minutes=source_minutes(cfg, key))


def _due_sources(cfg: AdvisoryAutomation, runs: Dict[str, AdvisoryRun], now: datetime) -> List[str]:
    req = cfg.run_requested_at
    forced = set(cfg.run_sources or SOURCE_REGISTRY) if req else set()
    out = []
    for key in SOURCE_REGISTRY:
        if key in (cfg.disabled_sources or []):
            continue
        last = runs.get(key)
        if last is not None and last.finished_at is None and now - last.started_at < STALE_RUN:
            continue  # still running from an earlier tick
        # "Fetch now" is satisfied once the feed has run since the press (a tick cut short by
        # its budget carries on with the rest next minute instead of starting over).
        asked = key in forced and not (last is not None and last.started_at >= req)
        nxt = next_fetch_at(cfg, key, last)
        if asked or (nxt is not None and (last is None or nxt <= now)):  # never run = due
            out.append(key)
    return out


def estate_changed_since(db: Session, tenant_id: int, since: Optional[datetime]) -> bool:
    """New/edited findings, new finding links, new assets, or assets seen again by a scan or
    agent (which is when their installed software is refreshed; ITAsset has no updated_at)."""
    if since is None:
        return True
    checks = (
        db.query(func.max(Vulnerability.updated_at)).filter(Vulnerability.tenant_id == tenant_id),
        db.query(func.max(VulnerabilityAssetLink.created_at)),
        db.query(func.max(ITAsset.created_at)).filter(ITAsset.tenant_id == tenant_id),
        db.query(func.max(ITAsset.last_seen_at)).filter(ITAsset.tenant_id == tenant_id),
    )
    return any((q.scalar() or datetime.min) > since for q in checks)


def _err(exc: Exception) -> str:
    return ((str(exc).splitlines() or [""])[0] or exc.__class__.__name__)[:300]  # no SQL in the UI


def _fetch_one(db: Session, tenant_id: int, key: str, trigger: str, fetch: Optional[Fetch],
               now: datetime) -> AdvisoryRun:
    # started_at = the tick's clock, so "due" compares like with like (and tests can set it)
    run = AdvisoryRun(tenant_id=tenant_id, kind="fetch", source_key=key, trigger=trigger,
                      source_name=SOURCE_REGISTRY[key]["name"], started_at=now)
    db.add(run)
    db.commit()  # visible as "running" and blocks a second tick from starting it again
    try:
        r = sync_source(db, tenant_id=tenant_id, key=key, limit=FETCH_LIMIT, fetch=fetch)
        run.ok, run.fetched, run.created, run.updated = r["ok"], r["fetched"], r["created"], r["updated"]
        run.advisory_ids, run.error = r.get("advisory_ids") or [], r.get("error")
    except Exception as exc:  # noqa: BLE001 — one bad feed must not stop the others
        db.rollback()
        logger.exception("advisory automation: fetch %s failed tenant=%s", key, tenant_id)
        run = db.merge(run)
        run.ok, run.error = False, _err(exc)
    run.finished_at = datetime.utcnow()
    db.commit()
    return run


def _recheck(db: Session, tenant_id: int, trigger: str, now: datetime) -> AdvisoryRun:
    run = AdvisoryRun(tenant_id=tenant_id, kind="recheck", trigger=trigger, started_at=now)
    db.add(run)
    db.commit()
    try:
        r = recheck_all(db, tenant_id)
        for c in r["changed"]:
            record_event(db, tenant_id=tenant_id, advisory_id=c["advisory_id"], event="rechecked",
                         detail={"affected": c["asset_affected_count"], "possible": c["asset_possible_count"],
                                 "total": c["asset_total_count"], "scope": "all", "auto": True,
                                 "trigger": trigger})
        from .notify import notify_newly_affected  # bell for every one, email for critical/high; never raises
        notify_newly_affected(db, tenant_id, r["newly_affected"])
        run.ok, run.fetched, run.updated = True, r["advisories"], len(r["changed"])
        run.affected, run.newly_affected = r["affected"], r["newly_affected"]
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        logger.exception("advisory automation: recheck failed tenant=%s", tenant_id)
        run = db.merge(run)
        run.ok, run.error = False, _err(exc)
    run.finished_at = datetime.utcnow()
    db.commit()
    return run


def run_cycle(db: Session, tenant_id: int, fetch: Optional[Fetch] = None,
              now: Optional[datetime] = None, deadline: Optional[datetime] = None) -> Dict[str, Any]:
    """One scheduler pass for one tenant. Commits as it goes. Past ``deadline`` (wall clock)
    no further feed is started; those stay due for the next tick, so one slow first sync
    never holds the single scheduler worker for long."""
    now = now or datetime.utcnow()
    cfg = get_settings(db, tenant_id)
    db.commit()
    if not cfg.enabled:
        return {"enabled": False}
    seen_request = cfg.run_requested_at
    forced = seen_request is not None
    trigger = "manual" if forced else "schedule"

    fetched: List[AdvisoryRun] = []
    cut = False
    for key in _due_sources(cfg, last_runs(db, tenant_id), now):
        if deadline is not None and datetime.utcnow() > deadline:
            cut = True
            break
        fetched.append(_fetch_one(db, tenant_id, key, trigger, fetch, now))
    new_items = sum(r.created or 0 for r in fetched)

    prev = last_recheck(db, tenant_id)
    since = prev.started_at if prev else None
    why = None
    if forced:
        why = "manual"
    elif new_items:
        why = "new_items"
    elif since is None or now - since >= timedelta(minutes=max(cfg.recheck_minutes or 0, MIN_MINUTES)):
        why = "schedule"
    elif now - since >= ESTATE_DEBOUNCE and estate_changed_since(db, tenant_id, since):
        why = "estate_change"
    rc = _recheck(db, tenant_id, why, now) if why else None

    cfg = get_settings(db, tenant_id)
    if forced and not cut:  # every asked-for feed ran; else the next tick carries on
        # only the request this cycle served: a press made meanwhile stays queued
        (db.query(AdvisoryAutomation)
         .filter(AdvisoryAutomation.id == cfg.id, AdvisoryAutomation.run_requested_at == seen_request)
         .update({AdvisoryAutomation.run_requested_at: None, AdvisoryAutomation.run_sources: None},
                 synchronize_session=False))
    if rc is not None:
        cfg.last_recheck_at = rc.started_at
    (db.query(AdvisoryRun).filter(AdvisoryRun.tenant_id == tenant_id, AdvisoryRun.started_at < now - KEEP_RUNS)
     .delete(synchronize_session=False))
    db.commit()
    return {"enabled": True, "fetched": [r.source_key for r in fetched], "new_items": new_items,
            "recheck": why, "newly_affected": (rc.newly_affected if rc else []) or []}


def _scrape_one(db: Session, tenant_id: int, key: str, reader: SharedPdfReader, now: datetime) -> AdvisoryRun:
    run = AdvisoryRun(tenant_id=tenant_id, kind="scrape", source_key=key, trigger="schedule",
                      source_name=PDF_SOURCE_REGISTRY[key]["name"], started_at=now)
    db.add(run)
    db.commit()
    try:
        r = scrape_source(db, tenant_id=tenant_id, key=key, limit=PDF_LIST_LIMIT, reader=reader,
                          max_new=PDF_MAX_NEW)
        run.fetched, run.created, run.advisory_ids = r["read"], r["created"], r["advisory_ids"]
        run.ok = bool(r["created"]) or not r["errors"]  # some PDFs filed = a run; the first error still shows
        run.error = r["errors"][0][:300] if r["errors"] else None
    except Exception as exc:  # noqa: BLE001 — listing down, etc.
        db.rollback()
        logger.exception("advisory automation: scrape %s failed tenant=%s", key, tenant_id)
        run = db.merge(run)
        run.ok, run.error = False, _err(exc)
    run.finished_at = datetime.utcnow()
    db.commit()
    return run


def run_pdf_scrapes(db: Session, tenant_id: int, reader: Optional[SharedPdfReader] = None,
                    now: Optional[datetime] = None) -> Dict[str, Any]:
    """Scrape each due PDF source (scraper wired, on for this tenant) and file new PDFs as
    PENDING advisories for a person to confirm. Pass one ``reader`` for all tenants of a run."""
    now = now or datetime.utcnow()
    cfg = get_settings(db, tenant_id)
    db.commit()
    if not cfg.enabled:
        return {"enabled": False}
    reader = reader or SharedPdfReader()
    runs = last_runs(db, tenant_id, kind="scrape")
    done: List[AdvisoryRun] = []
    for key in PDF_AUTO_SOURCES:
        last = runs.get(key)
        if last is not None and last.finished_at is None and now - last.started_at < STALE_RUN:
            continue
        nxt = next_fetch_at(cfg, key, last)  # None = source switched off
        if nxt is None or (last is not None and nxt > now):
            continue
        done.append(_scrape_one(db, tenant_id, key, reader, now))
    return {"enabled": True, "scraped": [r.source_key for r in done],
            "new_items": sum(r.created or 0 for r in done)}
