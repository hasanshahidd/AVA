"""Captured prompts and replies of CAIVA's own AI calls (plan §8.25), the same way the customer gateway keeps its
calls (customer/content.py: masking and the 64 KB cap are reused from there, not copied).

- ``submit`` is called by ``gateway._record`` after the event row is committed. Masking (regex rules + the secret
  detector, and personal data when the tenant asks for it) runs on a small background thread, so it never adds
  time to the AI feature; a failure is logged and only the capture is lost.
- Secrets are always masked; personal data per tenant setting (default on for bank tenants); capture can be
  turned off per tenant; payload retention default 30 days (1-365), purged by the ``ai_gateway.purge_all`` task.
- Not captured: the customer gateway's calls (it keeps its own, with a per-key switch), guardrail tests, and
  pentest calls (passed through before the gateway sees them).
"""
from __future__ import annotations

import json
import logging
import queue
import threading
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .customer import content, keys as K
from .models import AICallPayload, AIGuardrailEvent

logger = logging.getLogger(__name__)

SETTINGS_KEY = "ai_usage_capture"
NOT_CAPTURED = ("customer_gateway", "guardrail_test")
MAX_PENDING = 200          # captures waiting for the background thread; past this a capture is dropped (logged)
_CHUNK = 500               # ids per delete statement (bounded bind parameters)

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
_pending = 0
_lock = threading.Lock()


# ─── settings ────────────────────────────────────────────────────────────────

def settings_of(tenant: Any) -> Dict[str, Any]:
    """{capture, pii_mask, payload_retention_days} for CAIVA's own calls (the customer gateway's are separate)."""
    s = K.settings_of(tenant, SETTINGS_KEY)
    return {"capture": s["capture"], "pii_mask": s["pii_mask"], "payload_retention_days": s["payload_retention_days"]}


def save_settings(tenant: Any, capture: bool, pii_mask: bool, payload_retention_days: int) -> Dict[str, Any]:
    K.save_settings(tenant, capture, pii_mask, K.RETENTION_DEFAULT, payload_retention_days, key=SETTINGS_KEY)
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


def submit(slug: str, event_id: Optional[int], request: Any, reply: Any) -> None:
    """Queue the capture of one call; never raises."""
    global _pool, _pending
    if not event_id:
        return
    with _lock:
        if _pending >= MAX_PENDING:
            logger.warning("AI call capture: %d captures pending; event %s not captured", _pending, event_id)
            return
        _pending += 1
        if _pool is None:
            _pool = _DaemonPool()
        pool = _pool
    try:
        pool.submit(_run, slug, event_id, request, reply)
    except Exception:  # noqa: BLE001 - e.g. interpreter shutting down
        _done()
        logger.exception("AI call capture: could not queue event %s", event_id)


def _done() -> None:
    global _pending
    with _lock:
        _pending -= 1


def _run(slug: str, event_id: int, request: Any, reply: Any) -> None:
    try:
        from grc.db import open_tenant_session
        db = open_tenant_session(slug)
        try:
            if store(db, event_id, request, reply) is not None:
                db.commit()
        finally:
            db.close()
    except Exception:  # noqa: BLE001 - capture must never break anything; only this capture is lost
        logger.exception("AI call capture: could not store the prompt and reply of event %s", event_id)
    finally:
        _done()


def store(db: Session, event_id: int, request: Any, reply: Any) -> Optional[AICallPayload]:
    """Mask, cap and add the payload of an event row (the caller commits). None when capture is off. If masking
    fails the text is never stored unmasked: both sides say content.MASKING_FAILED (as the customer gateway does)."""
    cfg = settings_of(K.tenant_row(db))
    if not cfg["capture"]:
        return None
    try:
        req_raw, req_cut, n1 = content.prepare(_plain(request), cfg["pii_mask"])
        rep_raw, rep_cut, n2 = content.prepare(_plain(reply), cfg["pii_mask"])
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


def search_filter(text: str):
    """An event filter: calls whose captured prompt or reply contains text (case-insensitive)."""
    P = AICallPayload
    like = "%" + text.strip()[:200].lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    hits = select(P.event_id).where(or_(func.lower(P.request_json).like(like, escape="\\"),
                                        func.lower(P.reply_json).like(like, escape="\\")))
    return AIGuardrailEvent.id.in_(hits)


def delete(db: Session, ids: List[int], level: str, who: str, scope: list) -> int:
    """Hard delete for call ids inside scope (the call log's own rows). level "content": the payload goes, the
    event row stays and says who deleted it; level "request": both go. Returns how many calls were affected.
    The caller commits."""
    return sum(_delete(db, ids[i:i + _CHUNK], level, who, scope) for i in range(0, len(ids), _CHUNK))


def _delete(db: Session, ids: List[int], level: str, who: str, scope: list) -> int:
    E, P = AIGuardrailEvent, AICallPayload
    mine = [i for (i,) in db.query(E.id).filter(*scope, E.id.in_(ids)).all()] if ids else []
    if not mine:
        return 0
    had = [i for (i,) in db.query(P.event_id).filter(P.event_id.in_(mine)).all()]
    db.query(P).filter(P.event_id.in_(mine)).delete(synchronize_session=False)
    if level == "request":
        db.query(E).filter(E.id.in_(mine)).delete(synchronize_session=False)
        return len(mine)
    if had:
        db.query(E).filter(E.id.in_(had)).update(
            {"content_deleted_by": who[:200], "content_deleted_at": datetime.utcnow()}, synchronize_session=False)
    return len(had)


# ─── retention and schema ────────────────────────────────────────────────────

def purge(db: Session, tenant_id: int, now: Optional[datetime] = None) -> Dict[str, int]:
    """Delete captured prompts and replies past the tenant's payload retention, in batches (short locks); their
    calls stay and say "deleted by the retention policy". Commits each batch."""
    from grc.models import Tenant
    from .customer.stats import PURGE_BATCH
    P, E = AICallPayload, AIGuardrailEvent
    now = now or datetime.utcnow()
    days = settings_of(db.query(Tenant).filter(Tenant.id == tenant_id).first())["payload_retention_days"]
    n = 0
    while True:
        ids = [i for (i,) in db.query(P.event_id).filter(P.created_at < now - timedelta(days=days)).limit(PURGE_BATCH)]
        if not ids:
            break
        n += db.query(P).filter(P.event_id.in_(ids)).delete(synchronize_session=False)
        db.query(E).filter(E.id.in_(ids)).update({"content_deleted_by": "retention policy", "content_deleted_at": now},
                                                synchronize_session=False)
        db.commit()
    return {"payloads_deleted": n}


_COLUMNS = {"module_key": "VARCHAR(100)", "trace": "JSON", "content_deleted_by": "VARCHAR(200)",
            "content_deleted_at": "TIMESTAMP"}


def ensure_columns(engine) -> None:
    """Add the call-log columns to an existing grc_ai_guardrail_events (create_all only makes new tables)."""
    if engine.dialect.name != "postgresql":
        return
    from sqlalchemy import inspect as sa_inspect, text
    inspector = sa_inspect(engine)
    if not inspector.has_table(AIGuardrailEvent.__tablename__):
        return
    have = {c["name"] for c in inspector.get_columns(AIGuardrailEvent.__tablename__)}
    missing = [f"{c} {t}" for c, t in _COLUMNS.items() if c not in have]
    if missing:   # skip the ALTER when present: even a no-op ADD COLUMN takes an exclusive lock
        with engine.begin() as conn:
            for d in missing:
                conn.execute(text(f"ALTER TABLE {AIGuardrailEvent.__tablename__} ADD COLUMN IF NOT EXISTS {d}"))
