"""Captured prompts and replies of gateway calls (plan §8.24): masking, the 64 KB cap, storing, reading,
searching and deleting. Secrets are always masked (masking.mask_secrets); personal data per tenant setting.
Only ``admin:settings:edit`` users read or search this text (enforced in router.py); every read is audited.
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..masking import mask_secrets
from .models import AiGatewayPayload, AiGatewayRequest

PAYLOAD_CAP = 64 * 1024            # bytes per side (request, reply)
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


def _cut_strings(v: Any, limit: int) -> Any:
    if isinstance(v, str):
        return v if len(v) <= limit else v[:limit] + _CUT
    if isinstance(v, dict):
        return {k: _cut_strings(x, limit) for k, x in v.items()}
    if isinstance(v, list):
        return [_cut_strings(x, limit) for x in v]
    return v


def _size(raw: str) -> int:
    return len(raw.encode("utf-8"))


def fit(obj: Any, cap: int = PAYLOAD_CAP) -> Tuple[Optional[str], bool]:
    """(JSON text of at most cap bytes, truncated?). Long texts are shortened first (the JSON stays valid);
    if that is not enough, the oldest messages are dropped."""
    if obj is None:
        return None, False
    raw = json.dumps(obj, ensure_ascii=False)
    if _size(raw) <= cap:
        return raw, False
    limit = cap
    while limit > 256:
        limit //= 2
        raw = json.dumps(_cut_strings(obj, limit), ensure_ascii=False)
        if _size(raw) <= cap:
            return raw, True
    cut = _cut_strings(obj, 256)
    msgs = cut.get("messages") if isinstance(cut, dict) else None
    while isinstance(msgs, list) and len(msgs) > 1 and _size(json.dumps(cut, ensure_ascii=False)) > cap:
        msgs.pop(0)
    raw = json.dumps(cut, ensure_ascii=False)
    return (raw if _size(raw) <= cap else json.dumps({"truncated": True})), True


def store(db: Session, row: AiGatewayRequest, request: Any, reply: Any, *, pii: bool) -> AiGatewayPayload:
    """Mask, cap and add the payload of a flushed request row (the caller commits)."""
    req, n1 = mask(request, pii)
    rep, n2 = mask(reply, pii)
    req_raw, req_cut = fit(req)
    rep_raw, rep_cut = fit(rep)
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


def delete(db: Session, tenant_id: int, ids: List[int], level: str, who: str) -> int:
    """Hard delete for request ids of this tenant. level "content": the payload goes, the metrics row stays and
    says who deleted it; level "request": both go. Returns how many requests were affected. The caller commits."""
    return sum(_delete(db, tenant_id, ids[i:i + _CHUNK], level, who) for i in range(0, len(ids), _CHUNK))


def _delete(db: Session, tenant_id: int, ids: List[int], level: str, who: str) -> int:
    R, P = AiGatewayRequest, AiGatewayPayload
    if not ids:
        return 0
    mine = [i for (i,) in db.query(R.id).filter(R.tenant_id == tenant_id, R.id.in_(ids)).all()]
    if not mine:
        return 0
    had = [i for (i,) in db.query(P.request_pk).filter(P.tenant_id == tenant_id, P.request_pk.in_(mine)).all()]
    db.query(P).filter(P.tenant_id == tenant_id, P.request_pk.in_(mine)).delete(synchronize_session=False)
    if level == "request":
        db.query(R).filter(R.tenant_id == tenant_id, R.id.in_(mine)).delete(synchronize_session=False)
        return len(mine)
    if had:
        db.query(R).filter(R.tenant_id == tenant_id, R.id.in_(had)).update(
            {"content_deleted_by": who[:200], "content_deleted_at": datetime.utcnow()}, synchronize_session=False)
    return len(had)
