"""Captured prompts and replies of CAIVA's own AI calls (plan §8.25), the same way the customer gateway keeps its
calls (customer/content.py: masking and the 64 KB cap are reused from there, not copied).

- ``submit`` is called by ``gateway._record`` after the event row is committed. It takes a capped copy of the
  request at once (a caller changing its messages afterwards cannot touch it); masking (regex rules + the secret
  detector, and personal data when the tenant asks for it) runs on a small background thread, so it never adds
  time to the AI feature; a failure is logged and only the capture is lost. The queue is bounded by count and bytes.
- Secrets are always masked; personal data per tenant setting (default on for bank tenants); capture can be
  turned off per tenant; payload retention default 30 days (1-365) and call-log retention default 90 days
  (31-365), both purged by the ``ai_gateway.purge_all`` task.
- Not captured: the customer gateway's calls (it keeps its own, with a per-key switch), guardrail tests, and
  pentest calls (passed through before the gateway sees them).
"""
from __future__ import annotations

import json
import logging
import os
import queue
import threading
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .customer import content, keys as K
from .models import AICallPayload, AIGuardrailEvent

logger = logging.getLogger(__name__)

SETTINGS_KEY = "ai_usage_capture"
NOT_CAPTURED = ("customer_gateway", "guardrail_test")
MAX_PENDING = 200                    # captures waiting for the background thread; past this one is dropped (logged)
MAX_PENDING_BYTES = 16 * 1024 * 1024  # and at most this much captured text waiting (each side is capped at 64 KB first)
LOG_RETENTION_MIN = 31               # the call log (metadata) is kept at least a month
_CHUNK = 500                         # ids per delete statement (bounded bind parameters)

_WORKERS = 2


class _DaemonPool:
    """Two daemon worker threads: unlike ThreadPoolExecutor they never hold up interpreter / worker shutdown
    (a capture still queued then is lost, the AI call never is)."""

    def __init__(self) -> None:
        self._q: "queue.SimpleQueue" = queue.SimpleQueue()
        for i in range(_WORKERS):
            threading.Thread(target=self._loop, name=f"ai-capture-{i}", daemon=True).start()

    def submit(self, fn, *args) -> None:
        self._q.put((fn, args))

    def _loop(self) -> None:
        while True:
            fn, args = self._q.get()
            fn(*args)     # _run never raises


_pool: Optional[_DaemonPool] = None
_pool_pid = 0                  # the process that started _pool: a forked worker (Celery prefork) starts its own
_pending = 0
_pending_bytes = 0
_lock = threading.Lock()


# ─── settings ────────────────────────────────────────────────────────────────

def settings_of(tenant: Any) -> Dict[str, Any]:
    """{capture, pii_mask, payload_retention_days, retention_days} for CAIVA's own calls (the customer gateway's
    are separate)."""
    s = K.settings_of(tenant, SETTINGS_KEY)
    return {"capture": s["capture"], "pii_mask": s["pii_mask"], "payload_retention_days": s["payload_retention_days"],
            "retention_days": max(LOG_RETENTION_MIN, s["retention_days"])}


def save_settings(tenant: Any, capture: bool, pii_mask: bool, payload_retention_days: int,
                  retention_days: int = K.RETENTION_DEFAULT) -> Dict[str, Any]:
    if retention_days < LOG_RETENTION_MIN:
        raise ValueError(f"Keep the call log for at least {LOG_RETENTION_MIN} days.")
    K.save_settings(tenant, capture, pii_mask, retention_days, payload_retention_days, key=SETTINGS_KEY)
    return settings_of(tenant)


# ─── capture ─────────────────────────────────────────────────────────────────

def wanted(call: Any, stage: str) -> bool:
    return stage == "call" and call.feature not in NOT_CAPTURED and call.request is not None


def reply_of(call: Any, status: str, response: Any) -> Optional[Dict[str, Any]]:
    """The reply the feature got ({"blocked": true} when an output guardrail stopped it), or None."""
    if response is None:
        return None
    if status == "blocked":
        return {"blocked": True}
    if call.stream:
        return None    # shortcut: streams are not assembled - no CAIVA feature streams through the shim; add it here when one does
    choice = (getattr(response, "choices", None) or [None])[0]
    msg = getattr(choice, "message", None)
    if msg is None:
        return None
    text = getattr(msg, "content", None)
    return {"content": text if isinstance(text, str) else None,
            "tool_calls": [{"id": getattr(tc, "id", None), "name": getattr(getattr(tc, "function", None), "name", None),
                            "arguments": getattr(getattr(tc, "function", None), "arguments", None)}
                           for tc in getattr(msg, "tool_calls", None) or []]}


def _plain(v: Any) -> Any:
    """JSON-safe copy: SDK message objects (assistant turns fed back in) become dicts."""
    if hasattr(v, "model_dump"):
        v = v.model_dump(exclude_none=True)
    if isinstance(v, dict):
        return {str(k): _plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    return v if v is None or isinstance(v, (str, int, float, bool)) else str(v)


def _snapshot(v: Any) -> Tuple[Any, bool, int]:
    """(an independent copy capped at content.PAYLOAD_CAP, truncated?, its size in bytes). _plain rebuilds every
    dict and list, so the caller's objects are never shared with the background thread."""
    small, cut = content.shrink(_plain(v))
    return small, cut, 0 if small is None else len(json.dumps(small, ensure_ascii=False).encode("utf-8"))


def _get_pool() -> _DaemonPool:
    global _pool, _pool_pid, _pending, _pending_bytes
    if _pool is None or _pool_pid != os.getpid():   # threads do not survive a fork: start them in this process
        _pool, _pool_pid, _pending, _pending_bytes = _DaemonPool(), os.getpid(), 0, 0
    return _pool


def submit(slug: str, event_id: Optional[int], request: Any, reply: Any) -> None:
    """Queue the capture of one call; never raises."""
    global _pending, _pending_bytes
    if not event_id:
        return
    try:
        req, req_cut, n1 = _snapshot(request)
        rep, rep_cut, n2 = _snapshot(reply)
    except Exception:  # noqa: BLE001 - an odd object in the request: only this capture is lost
        logger.exception("AI call capture: could not copy the request of event %s", event_id)
        return
    size = n1 + n2
    with _lock:
        pool = _get_pool()
        if _pending >= MAX_PENDING or _pending_bytes + size > MAX_PENDING_BYTES:
            logger.warning("AI call capture: %d captures (%d bytes) pending; event %s not captured",
                           _pending, _pending_bytes, event_id)
            return
        _pending += 1
        _pending_bytes += size
    try:
        pool.submit(_run, slug, event_id, req, rep, (req_cut, rep_cut), size)
    except Exception:  # noqa: BLE001 - e.g. interpreter shutting down
        _done(size)
        logger.exception("AI call capture: could not queue event %s", event_id)


def _done(size: int = 0) -> None:
    global _pending, _pending_bytes
    with _lock:
        _pending = max(0, _pending - 1)
        _pending_bytes = max(0, _pending_bytes - size)


def _run(slug: str, event_id: int, request: Any, reply: Any, cut: Tuple[bool, bool] = (False, False),
         size: int = 0) -> None:
    try:
        from grc.db import open_tenant_session
        db = open_tenant_session(slug)
        try:
            if store(db, event_id, request, reply, cut=cut) is not None:
                db.commit()
        finally:
            db.close()
    except Exception:  # noqa: BLE001 - capture must never break anything; only this capture is lost
        logger.exception("AI call capture: could not store the prompt and reply of event %s", event_id)
    finally:
        _done(size)


def store(db: Session, event_id: int, request: Any, reply: Any,
          cut: Tuple[bool, bool] = (False, False)) -> Optional[AICallPayload]:
    """Mask, cap and add the payload of an event row (the caller commits). None when capture is off. cut: the
    sides were already shortened when submitted. If masking fails the text is never stored unmasked: both sides
    say content.MASKING_FAILED (as the customer gateway does)."""
    cfg = settings_of(K.tenant_row(db))
    if not cfg["capture"]:
        return None
    try:
        req_raw, req_cut, n1 = content.prepare(_plain(request), cfg["pii_mask"])
        rep_raw, rep_cut, n2 = content.prepare(_plain(reply), cfg["pii_mask"])
        req_cut, rep_cut = req_cut or cut[0], rep_cut or cut[1]
    except Exception:  # noqa: BLE001 - e.g. a detector error: drop the text, keep the call
        logger.exception("AI call capture: masking failed for event %s; its text is not stored", event_id)
        req_raw = rep_raw = json.dumps(content.MASKING_FAILED)
        req_cut = rep_cut = False
        n1 = n2 = 0
    p = AICallPayload(event_id=event_id, created_at=datetime.utcnow(), request_json=req_raw, reply_json=rep_raw,
                      request_truncated=req_cut, reply_truncated=rep_cut, pii_masked=cfg["pii_mask"],
                      secrets_masked=n1 + n2)
    db.add(p)
    return p


# ─── read, search, delete ────────────────────────────────────────────────────

def get(db: Session, event_id: int) -> Optional[AICallPayload]:
    return db.query(AICallPayload).filter(AICallPayload.event_id == event_id).first()


def like_pattern(text: str, limit: int) -> str:
    """A case-insensitive LIKE pattern for text, with \\, % and _ escaped (use escape="\\\\")."""
    return "%" + text.strip()[:limit].lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def search_filter(text: str):
    """An event filter: calls whose captured prompt or reply contains text (case-insensitive)."""
    P = AICallPayload
    like = like_pattern(text, 200)
    hits = select(P.event_id).where(or_(func.lower(P.request_json).like(like, escape="\\"),
                                        func.lower(P.reply_json).like(like, escape="\\")))
    return AIGuardrailEvent.id.in_(hits)


def delete(db: Session, ids: List[int], level: str, who: str, scope: list) -> List[int]:
    """Hard delete for call ids inside scope (the call log's own rows). level "content": the payload goes, the
    event row stays and says who deleted it; level "request": both go. Returns the ids actually affected
    (content: only those that had a stored prompt and reply). The caller commits."""
    return [i for c in range(0, len(ids), _CHUNK) for i in _delete(db, ids[c:c + _CHUNK], level, who, scope)]


def _delete(db: Session, ids: List[int], level: str, who: str, scope: list) -> List[int]:
    E, P = AIGuardrailEvent, AICallPayload
    mine = [i for (i,) in db.query(E.id).filter(*scope, E.id.in_(ids)).all()] if ids else []
    if not mine:
        return []
    had = [i for (i,) in db.query(P.event_id).filter(P.event_id.in_(mine)).all()]
    db.query(P).filter(P.event_id.in_(mine)).delete(synchronize_session=False)
    if level == "request":
        db.query(E).filter(E.id.in_(mine)).delete(synchronize_session=False)
        return sorted(mine)
    if had:
        db.query(E).filter(E.id.in_(had)).update(
            {"content_deleted_by": who[:200], "content_deleted_at": datetime.utcnow()}, synchronize_session=False)
    return sorted(had)


# ─── retention and schema ────────────────────────────────────────────────────

def purge(db: Session, tenant_id: int, now: Optional[datetime] = None) -> Dict[str, int]:
    """Delete captured prompts and replies past the payload retention (their calls stay and say "deleted by the
    retention policy"), then the call log's rows past the log retention with whatever payload is left. In batches
    (short locks), committing each. Only the call log's own rows (calls.scope()); guardrail tests and the
    customer gateway's rows are left alone."""
    from grc.models import Tenant
    from .calls import scope
    from .customer.stats import PURGE_BATCH
    P, E = AICallPayload, AIGuardrailEvent
    now = now or datetime.utcnow()
    cfg = settings_of(db.query(Tenant).filter(Tenant.id == tenant_id).first())
    content_cut = now - timedelta(days=cfg["payload_retention_days"])
    log_cut = now - timedelta(days=cfg["retention_days"])
    payloads = deleted = 0
    while True:
        ids = [i for (i,) in db.query(P.event_id).filter(P.created_at < content_cut).limit(PURGE_BATCH)]
        if not ids:
            break
        payloads += db.query(P).filter(P.event_id.in_(ids)).delete(synchronize_session=False)
        db.query(E).filter(E.id.in_(ids)).update({"content_deleted_by": "retention policy", "content_deleted_at": now},
                                                synchronize_session=False)
        db.commit()
    while True:
        ids = [i for (i,) in db.query(E.id).filter(*scope(), E.occurred_at < log_cut).limit(PURGE_BATCH)]
        if not ids:
            break
        payloads += db.query(P).filter(P.event_id.in_(ids)).delete(synchronize_session=False)
        deleted += db.query(E).filter(E.id.in_(ids)).delete(synchronize_session=False)
        db.commit()
    return {"payloads_deleted": payloads, "calls_deleted": deleted}


NEW_COLUMNS = {"module_key": "VARCHAR(100)", "trace": "JSON", "content_deleted_by": "VARCHAR(200)",
               "content_deleted_at": "TIMESTAMP"}
LOCK_TIMEOUT = "5s"              # an ALTER waiting on a busy table gives up instead of queueing every query behind it


def ensure_columns(engine) -> None:
    """Add the call-log columns to an existing grc_ai_guardrail_events (create_all only makes new tables), on any
    dialect. Skipped when present: even a no-op ADD COLUMN takes an exclusive lock."""
    from sqlalchemy import inspect as sa_inspect, text
    from .customer.models import ensure_columns as ensure_gateway_columns
    try:      # the customer gateway's later columns ride on this per-tenant start-up hook
        ensure_gateway_columns(engine)
    except Exception:  # noqa: BLE001 - one table's ALTER failing must not skip the other's
        logger.exception("AI gateway: could not add the newer request-log / key columns")
    inspector = sa_inspect(engine)
    table = AIGuardrailEvent.__tablename__
    if not inspector.has_table(table):
        return
    have = {c["name"] for c in inspector.get_columns(table)}
    missing = [(c, t) for c, t in NEW_COLUMNS.items() if c not in have]
    if not missing:
        return
    pg = engine.dialect.name == "postgresql"
    with engine.begin() as conn:
        if pg:
            conn.execute(text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"))
        for c, t in missing:
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {'IF NOT EXISTS ' if pg else ''}{c} {t}"))


def insert_without_new_columns(db: Session, row: AIGuardrailEvent) -> None:
    """Store an event row on a table that still lacks NEW_COLUMNS (their ALTER failed): the event is never lost,
    only its call-log extras are. The caller commits."""
    t = AIGuardrailEvent.__table__
    values = {c.name: getattr(row, c.name) for c in t.columns
              if c.name not in NEW_COLUMNS and not c.primary_key and getattr(row, c.name, None) is not None}
    db.execute(t.insert().values(**values))     # Core fills the column defaults of what is left out
