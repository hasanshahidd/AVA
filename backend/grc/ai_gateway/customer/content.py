"""Captured prompts and replies of gateway calls (plan §8.24): masking, the 64 KB cap, storing, reading,
searching and deleting. Secrets are always masked (masking.mask_secrets); personal data per tenant setting.
Only ``admin:settings:edit`` users read or search this text (enforced in router.py); every read is audited.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..masking import mask_secrets
from .models import AiGatewayPayload, AiGatewayRequest

logger = logging.getLogger(__name__)

PAYLOAD_CAP = 64 * 1024            # bytes per side (request, reply)
MASKING_FAILED = "[masking failed]"
_PARTIAL = 40                      # a cut run shorter than this is dropped (masking.py masks opaque runs of 40+)
_NOT_MASKED = {"role", "type"}     # structural keys whose values are never secret text
_CUT = " …[truncated]"


def _pii(text: str) -> str:
    from .. import detectors, rails
    hits = detectors.find(text, list(rails.PII_INPUT))
    return detectors.redact(text, hits) if hits else text


def mask(obj: Any, pii: bool) -> Tuple[Any, int]:
    """A copy of obj with every text value masked; (copy, secrets masked)."""
    count = 0

    def walk(v: Any, key: Optional[str] = None) -> Any:
        nonlocal count
        if isinstance(v, str):
            if key in _NOT_MASKED or not v:
                return v
            out, n = mask_secrets(v)
            count += n
            return _pii(out) if pii else out
        if isinstance(v, dict):
            return {k: walk(x, k) for k, x in v.items()}
        if isinstance(v, list):
            return [walk(x, key) for x in v]
        return v
    return walk(obj), count


def _cut_text(v: str, limit: int) -> str:
    head = v[:limit]
    if not v[limit].isspace():     # the cut split a run: a short leftover could be half a secret the masks miss
        tail = head[-_PARTIAL:]
        sp = next((i for i in range(len(tail) - 1, -1, -1) if tail[i].isspace()), None)
        if sp is not None:
            head = head[:len(head) - len(tail) + sp + 1]
        elif len(head) < _PARTIAL:
            head = ""
    return head + _CUT


def _cut_strings(v: Any, limit: int) -> Any:
    if isinstance(v, str):
        return v if len(v) <= limit else _cut_text(v, limit)
    if isinstance(v, dict):
        return {k: _cut_strings(x, limit) for k, x in v.items()}
    if isinstance(v, list):
        return [_cut_strings(x, limit) for x in v]
    return v


def _size(raw: str) -> int:
    return len(raw.encode("utf-8"))


def shrink(obj: Any, cap: int = PAYLOAD_CAP) -> Tuple[Any, bool]:
    """(a copy of obj whose JSON is at most cap bytes, truncated?). Long texts are shortened first (the JSON stays
    valid); if that is not enough, the oldest messages are dropped."""
    if obj is None or _size(json.dumps(obj, ensure_ascii=False)) <= cap:
        return obj, False
    limit = cap
    while limit > 256:
        limit //= 2
        cut = _cut_strings(obj, limit)
        if _size(json.dumps(cut, ensure_ascii=False)) <= cap:
            return cut, True
    cut = _cut_strings(obj, 256)
    msgs = cut.get("messages") if isinstance(cut, dict) else None
    while isinstance(msgs, list) and len(msgs) > 1 and _size(json.dumps(cut, ensure_ascii=False)) > cap:
        msgs.pop(0)
    return (cut if _size(json.dumps(cut, ensure_ascii=False)) <= cap else {"truncated": True}), True


def fit(obj: Any, cap: int = PAYLOAD_CAP) -> Tuple[Optional[str], bool]:
    """(JSON text of at most cap bytes, truncated?), see shrink."""
    out, cut = shrink(obj, cap)
    return (None if out is None else json.dumps(out, ensure_ascii=False)), cut


def prepare(obj: Any, pii: bool) -> Tuple[Optional[str], bool, int]:
    """(stored JSON, truncated?, secrets masked) for one side. Cut to the cap first so masking works on at most
    PAYLOAD_CAP of text whatever the app sent (the body may be 8 MB), then mask, then fit again (masks may lengthen)."""
    small, cut1 = shrink(obj)
    masked, n = mask(small, pii)
    raw, cut2 = fit(masked)
    return raw, cut1 or cut2, n


def store(db: Session, row: AiGatewayRequest, request: Any, reply: Any, *, pii: bool) -> AiGatewayPayload:
    """Mask, cap and add the payload of a flushed request row (the caller commits). If masking fails, the text is
    not stored (never unmasked): both sides say MASKING_FAILED and the request row keeps its metadata."""
    try:
        req_raw, req_cut, n1 = prepare(request, pii)
        rep_raw, rep_cut, n2 = prepare(reply, pii)
    except Exception:  # noqa: BLE001 - e.g. a detector error or a deeply nested body: drop the text, keep the row
        logger.exception("AI gateway: masking failed for request %s; its text is not stored", row.request_id)
        req_raw = rep_raw = json.dumps(MASKING_FAILED)
        req_cut = rep_cut = False
        n1 = n2 = 0
    p = AiGatewayPayload(tenant_id=row.tenant_id, request_pk=row.id, created_at=row.created_at or datetime.utcnow(),
                         request_json=req_raw, reply_json=rep_raw, request_truncated=req_cut, reply_truncated=rep_cut,
                         pii_masked=pii, secrets_masked=n1 + n2)
    db.add(p)
    return p


def view(p: Optional[AiGatewayPayload]) -> Optional[Dict[str, Any]]:
    if p is None:
        return None
    return {"request": json.loads(p.request_json) if p.request_json else None,
            "reply": json.loads(p.reply_json) if p.reply_json else None,
            "request_truncated": bool(p.request_truncated), "reply_truncated": bool(p.reply_truncated),
            "pii_masked": bool(p.pii_masked), "secrets_masked": int(p.secrets_masked or 0)}


def get(db: Session, tenant_id: int, request_pk: int) -> Optional[AiGatewayPayload]:
    return db.query(AiGatewayPayload).filter(AiGatewayPayload.tenant_id == tenant_id,
                                             AiGatewayPayload.request_pk == request_pk).first()


def search_filter(tenant_id: int, text: str):
    """A request filter: rows whose captured prompt or reply contains text (case-insensitive)."""
    P = AiGatewayPayload
    like = "%" + text.strip()[:200].lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    hits = select(P.request_pk).where(P.tenant_id == tenant_id, or_(func.lower(P.request_json).like(like, escape="\\"),
                                                                     func.lower(P.reply_json).like(like, escape="\\")))
    return AiGatewayRequest.id.in_(hits)


_CHUNK = 500        # ids per statement (bounded bind parameters)


def delete(db: Session, tenant_id: int, ids: List[int], level: str, who: str) -> List[int]:
    """Hard delete for request ids of this tenant. level "content": the payload goes, the metrics row stays and
    says who deleted it; level "request": both go. Returns the ids actually affected (content: only those that had
    a stored payload). The caller commits."""
    return [i for c in range(0, len(ids), _CHUNK) for i in _delete(db, tenant_id, ids[c:c + _CHUNK], level, who)]


def _delete(db: Session, tenant_id: int, ids: List[int], level: str, who: str) -> List[int]:
    R, P = AiGatewayRequest, AiGatewayPayload
    if not ids:
        return []
    mine = [i for (i,) in db.query(R.id).filter(R.tenant_id == tenant_id, R.id.in_(ids)).all()]
    if not mine:
        return []
    had = [i for (i,) in db.query(P.request_pk).filter(P.tenant_id == tenant_id, P.request_pk.in_(mine)).all()]
    db.query(P).filter(P.tenant_id == tenant_id, P.request_pk.in_(mine)).delete(synchronize_session=False)
    if level == "request":
        db.query(R).filter(R.tenant_id == tenant_id, R.id.in_(mine)).delete(synchronize_session=False)
        return sorted(mine)
    if had:
        db.query(R).filter(R.tenant_id == tenant_id, R.id.in_(had)).update(
            {"content_deleted_by": who[:200], "content_deleted_at": datetime.utcnow()}, synchronize_session=False)
    return sorted(had)
