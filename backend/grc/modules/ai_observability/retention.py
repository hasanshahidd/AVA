"""Delete and retention for AI Observability, the gateway's rules (plan §8.24): two levels, admin only (enforced in
router.py), hard delete, and the caller writes an audit row that never holds text.

  content  the captured prompt / reply / tool text of the sessions goes; the metrics rows stay, so counts, tokens and
           cost stay true, and the session says who deleted its content and when
  session  the session, its turns, steps and text go (totals drop); rule hits stay as evidence, unlinked
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import keys as K
from .models import AiObsMetricPoint, AiObsPayload, AiObsRuleHit, AiObsSession, AiObsSpan, AiObsTurn

_CHUNK = 500


def delete(db: Session, tid: int, ids: List[int], level: str, who: str) -> int:
    """Sessions of this tenant affected. The caller commits."""
    return sum(_delete(db, tid, ids[i:i + _CHUNK], level, who) for i in range(0, len(ids), _CHUNK))


def _delete(db: Session, tid: int, ids: List[int], level: str, who: str) -> int:
    S, T, P = AiObsSession, AiObsTurn, AiObsPayload
    mine = [i for (i,) in db.query(S.id).filter(S.tenant_id == tid, S.id.in_(ids or [-1])).all()]
    if not mine:
        return 0
    turns = select(T.id).where(T.tenant_id == tid, T.session_id.in_(mine))
    had = {i for (i,) in db.query(T.session_id).join(P, P.turn_id == T.id).filter(T.session_id.in_(mine)).distinct()}
    db.query(P).filter(P.tenant_id == tid, P.turn_id.in_(turns)).delete(synchronize_session=False)
    if level == "session":
        db.query(AiObsRuleHit).filter(AiObsRuleHit.tenant_id == tid, AiObsRuleHit.session_id.in_(mine)).update(
            {"session_id": None, "turn_id": None, "span_id": None}, synchronize_session=False)
        db.query(AiObsSpan).filter(AiObsSpan.turn_id.in_(turns)).delete(synchronize_session=False)
        db.query(T).filter(T.tenant_id == tid, T.session_id.in_(mine)).delete(synchronize_session=False)
        db.query(S).filter(S.tenant_id == tid, S.id.in_(mine)).delete(synchronize_session=False)
        return len(mine)
    if had:
        db.query(T).filter(T.tenant_id == tid, T.session_id.in_(list(had))).update({"has_content": False},
                                                                                     synchronize_session=False)
        db.query(S).filter(S.tenant_id == tid, S.id.in_(list(had))).update(
            {"content_deleted_by": who[:200], "content_deleted_at": datetime.utcnow()}, synchronize_session=False)
    return len(had)


def purge(db: Session, tid: int, now: Optional[datetime] = None) -> Dict[str, int]:
    """Captured text past the payload retention (default 30 d); sessions, metric points and rule hits past the
    telemetry retention (default 90 d). Commits."""
    from grc.models import Tenant
    now = now or datetime.utcnow()
    cfg = K.settings_of(db.query(Tenant).filter(Tenant.id == tid).first())
    p_cut, cut = now - timedelta(days=cfg["payload_retention_days"]), now - timedelta(days=cfg["retention_days"])
    texts = db.query(AiObsPayload).filter(AiObsPayload.tenant_id == tid, AiObsPayload.created_at < p_cut).delete(
        synchronize_session=False)
    old = [i for (i,) in db.query(AiObsSession.id).filter(AiObsSession.tenant_id == tid, AiObsSession.last_at < cut).all()]
    sessions = delete(db, tid, old, "session", "retention") if old else 0
    points = db.query(AiObsMetricPoint).filter(AiObsMetricPoint.tenant_id == tid, AiObsMetricPoint.ts < cut).delete(
        synchronize_session=False)
    hits = db.query(AiObsRuleHit).filter(AiObsRuleHit.tenant_id == tid, AiObsRuleHit.created_at < cut).delete(
        synchronize_session=False)
    db.commit()
    return {"payloads_deleted": texts, "sessions_deleted": sessions, "points_deleted": points, "hits_deleted": hits}
