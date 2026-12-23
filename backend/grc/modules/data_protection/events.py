"""Browser events (store, list, summary, retention) and the page's 7-day counts. Every query is scoped to the tenant
and bounded by time; the counts never fail the page (a failing count is None)."""
from __future__ import annotations

import logging
import time
from collections import Counter
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy import String, cast, func, or_
from sqlalchemy.orm import Session

from .models import DpBrowserEvent

logger = logging.getLogger(__name__)
ACTIONS = ("blocked", "warned", "masked", "sent_anyway", "cancelled")
RETENTION_DAYS = 180
PURGE_EVERY_SECONDS = 3600
MAX_SCAN = 20_000                  # newest events whose kinds the summary adds up (the rest is SQL GROUP BY)
MAX_ROWS_PER_TENANT = 2_000_000    # beyond it the hourly purge drops the oldest
TOP = 10
_last_purge: Dict[str, float] = {}


def iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() + "Z" if dt else None


# ─── the page's counts ───────────────────────────────────────────────────────

def _safe(db: Session, fn: Callable[[], Any]) -> Any:
    try:
        return fn()
    except Exception:  # noqa: BLE001 - a count must never break the page
        logger.warning("data protection: a 7-day count failed", exc_info=True)
        db.rollback()
        return None


def _gateway(db: Session, tid: int, since: datetime) -> Dict[str, int]:
    from grc.ai_gateway.customer.models import AiGatewayPayload, AiGatewayRequest
    q = db.query(AiGatewayRequest).filter(AiGatewayRequest.tenant_id == tid, AiGatewayRequest.created_at >= since)
    blocked = q.filter(AiGatewayRequest.guardrail_decision == "blocked").count()
    masked = (q.outerjoin(AiGatewayPayload, AiGatewayPayload.request_pk == AiGatewayRequest.id)
              .filter(or_(AiGatewayRequest.guardrail_decision == "redacted", AiGatewayPayload.secrets_masked > 0))
              .with_entities(func.count(func.distinct(AiGatewayRequest.id))).scalar() or 0)
    return {"masked": masked, "blocked": blocked}


def _observability(db: Session, tid: int, since: datetime) -> Dict[str, int]:
    from grc.modules.ai_observability.models import AiObsRuleHit
    n = db.query(AiObsRuleHit).filter(AiObsRuleHit.tenant_id == tid, AiObsRuleHit.created_at >= since,
                                      AiObsRuleHit.rule == "data_leak", AiObsRuleHit.superseded.is_(False)).count()
    return {"rule_hits": n}


def _browser(db: Session, tid: int, since: datetime) -> Dict[str, int]:
    rows = (db.query(DpBrowserEvent.action, func.count(DpBrowserEvent.id))
            .filter(DpBrowserEvent.tenant_id == tid, DpBrowserEvent.at >= since).group_by(DpBrowserEvent.action).all())
    got = dict(rows)
    return {"warned": got.get("warned", 0), "blocked": got.get("blocked", 0), "masked": got.get("masked", 0),
            "sent_anyway": got.get("sent_anyway", 0)}


def counts_7d(db: Session, tid: int) -> Dict[str, Optional[Dict[str, int]]]:
    since = datetime.utcnow() - timedelta(days=7)
    return {"gateway": _safe(db, lambda: _gateway(db, tid, since)),
            "observability": _safe(db, lambda: _observability(db, tid, since)),
            "browser": _safe(db, lambda: _browser(db, tid, since))}


# ─── store and purge ─────────────────────────────────────────────────────────

def store(db: Session, tid: int, key_id: int, events: List[Dict[str, Any]]) -> int:
    """Add the batch (already validated: no text) and commit. Events older than the retention are dropped, and so
    are zero counts: a stored kind is always one that was found (the kind filter relies on it)."""
    now = datetime.utcnow()
    oldest = now - timedelta(days=RETENTION_DAYS)
    kept = 0
    for e in events:
        at = min(e["at"], now)
        if at < oldest:
            continue
        db.add(DpBrowserEvent(tenant_id=tid, at=at, site=e["site"], kinds={k: n for k, n in e["kinds"].items() if n},
                              action=e["action"], trigger=e["trigger"], too_large=bool(e.get("too_large")),
                              device=e.get("device"), user_email=e.get("user"),
                              browser=e.get("browser"), ext_version=e.get("ext_version"), key_id=key_id))
        kept += 1
    db.commit()
    return kept


def purge(db: Session, slug: str, tid: int) -> None:
    """At most once an hour per tenant per process: delete events past the retention, then the oldest beyond the
    tenant's row cap (both on the time index)."""
    if time.time() - _last_purge.get(slug, 0) < PURGE_EVERY_SECONDS:
        return
    _last_purge[slug] = time.time()
    mine = db.query(DpBrowserEvent).filter(DpBrowserEvent.tenant_id == tid)
    mine.filter(DpBrowserEvent.at < datetime.utcnow() - timedelta(days=RETENTION_DAYS)).delete(synchronize_session=False)
    if mine.count() > MAX_ROWS_PER_TENANT:
        cut = (mine.order_by(DpBrowserEvent.at.desc()).offset(MAX_ROWS_PER_TENANT).limit(1)
               .with_entities(DpBrowserEvent.at).scalar())
        mine.filter(DpBrowserEvent.at <= cut).delete(synchronize_session=False)
    db.commit()


# ─── list and summary ────────────────────────────────────────────────────────

def event_view(e: DpBrowserEvent) -> Dict[str, Any]:
    return {"id": e.id, "at": iso(e.at), "site": e.site, "kinds": e.kinds or {}, "action": e.action,
            "trigger": e.trigger, "too_large": bool(e.too_large), "device": e.device, "user": e.user_email, "browser": e.browser,
            "ext_version": e.ext_version}


def _top(query, col) -> List[tuple]:
    n = func.count(DpBrowserEvent.id)
    return query.filter(col.isnot(None)).with_entities(col, n).group_by(col).order_by(n.desc(), col).limit(TOP).all()


def _per_day(query, since: datetime, days: int) -> List[Dict[str, Any]]:
    out = {(since + timedelta(days=i)).date().isoformat(): {a: 0 for a in ACTIONS} for i in range(days + 1)}
    day = func.date(DpBrowserEvent.at)
    rows = query.with_entities(day, DpBrowserEvent.action, func.count(DpBrowserEvent.id)).group_by(day, DpBrowserEvent.action)
    for d, action, n in rows:
        slot = out.get(str(d)[:10])        # SQLite answers a string, Postgres a date
        if slot is not None and action in slot:
            slot[action] += n
    return [{"day": d, **v} for d, v in out.items()]


def _summary(query, since: datetime, days: int) -> Dict[str, Any]:
    """Counts by action, site, person and day in SQL; kinds (JSON) added up over the newest MAX_SCAN events only."""
    by_action = dict(query.with_entities(DpBrowserEvent.action, func.count(DpBrowserEvent.id))
                     .group_by(DpBrowserEvent.action).all())
    by_kind: Counter = Counter()
    for (kinds,) in query.with_entities(DpBrowserEvent.kinds).order_by(DpBrowserEvent.at.desc()).limit(MAX_SCAN):
        by_kind.update({k: int(n) for k, n in (kinds or {}).items()})
    return {"by_action": {a: by_action.get(a, 0) for a in ACTIONS}, "by_kind": dict(by_kind),
            "by_site": [{"site": s, "n": n} for s, n in _top(query, DpBrowserEvent.site)],
            "by_person": [{"user": u, "n": n} for u, n in _top(query, DpBrowserEvent.user_email)],
            "per_day": _per_day(query, since, days)}


def listing(db: Session, tid: int, days: int, kind: Optional[str], site: Optional[str], action: Optional[str],
            q: Optional[str], page: int, size: int) -> Dict[str, Any]:
    """One page of events, newest first, and the summary of everything the filters match. capped: by_kind counts
    only the newest MAX_SCAN of them."""
    since = datetime.utcnow() - timedelta(days=days)
    query = db.query(DpBrowserEvent).filter(DpBrowserEvent.tenant_id == tid, DpBrowserEvent.at >= since)
    if kind:     # kind is one of the fixed kind names and stored counts are never 0, so the JSON text match is exact
        query = query.filter(cast(DpBrowserEvent.kinds, String).like(f'%"{kind}"%'))
    if site:
        query = query.filter(DpBrowserEvent.site == site.lower())
    if action:
        query = query.filter(DpBrowserEvent.action == action)
    if q:
        like = f"%{q.lower()}%"
        query = query.filter(or_(func.lower(DpBrowserEvent.site).like(like), func.lower(DpBrowserEvent.user_email).like(like),
                                 func.lower(DpBrowserEvent.device).like(like)))
    total = query.count()
    rows = query.order_by(DpBrowserEvent.at.desc(), DpBrowserEvent.id.desc()).offset((page - 1) * size).limit(size).all()
    return {"rows": [event_view(r) for r in rows], "total": total, "page": page, "size": size,
            "capped": total > MAX_SCAN, "days": days, "summary": _summary(query, since, days)}
