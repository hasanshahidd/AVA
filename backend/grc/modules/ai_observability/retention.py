"""Delete and retention for AI Observability, the gateway's rules (plan §8.24): two levels, admin only (enforced in
router.py), hard delete, and the caller writes an audit row that never holds text.

  content  the captured prompt / reply / tool text of the sessions goes, with what was derived from it (online
           evaluation results, review notes); the metrics rows stay, so counts, tokens and cost stay true, and the
           session says who deleted its content and when
  session  the session, its turns, steps and text go (totals drop); rule hits stay as evidence, unlinked

Retention does the same on its own: text past the payload retention (content level, by "retention"); sessions,
metric points, rule hits past the telemetry retention; then sources left with nothing and not seen since.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Dict, List, Optional

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from . import keys as K
from .models import (AiObsEvalJob, AiObsMetricPoint, AiObsPayload, AiObsRuleHit, AiObsSession, AiObsSource, AiObsSpan,
                     AiObsTurn)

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
        _remember_deleted(db, tid, mine)
        db.query(AiObsRuleHit).filter(AiObsRuleHit.tenant_id == tid, AiObsRuleHit.session_id.in_(mine)).update(
            {"session_id": None, "turn_id": None, "span_id": None}, synchronize_session=False)
        db.query(AiObsSpan).filter(AiObsSpan.turn_id.in_(turns)).delete(synchronize_session=False)
        db.query(T).filter(T.tenant_id == tid, T.session_id.in_(mine)).delete(synchronize_session=False)
        db.query(S).filter(S.tenant_id == tid, S.id.in_(mine)).delete(synchronize_session=False)
        return len(mine)
    derived = {t.session_id for t in _clear_derived(db, tid, T.session_id.in_(mine))}
    touched = list(had | derived)
    if touched:
        db.query(T).filter(T.tenant_id == tid, T.session_id.in_(mine)).update({"has_content": False},
                                                                                synchronize_session=False)
        db.query(S).filter(S.tenant_id == tid, S.id.in_(touched)).update(
            {"content_deleted_by": who[:200], "content_deleted_at": datetime.utcnow()}, synchronize_session=False)
    return len(touched)


MAX_DELETED_KEYS = 5000


def _remember_deleted(db: Session, tid: int, ids: List[int]) -> None:
    """Each deleted session's key, kept on its source, so reading the PC's history again (another range, a re-read)
    does not record it again."""
    by_src: Dict[int, List[str]] = {}
    for src_id, key in db.query(AiObsSession.source_id, AiObsSession.session_key).filter(
            AiObsSession.tenant_id == tid, AiObsSession.id.in_(ids)):
        by_src.setdefault(src_id, []).append(key)
    for src in db.query(AiObsSource).filter(AiObsSource.tenant_id == tid, AiObsSource.id.in_(list(by_src))):
        keys = list(dict.fromkeys([*(src.deleted_keys or []), *by_src[src.id]]))
        src.deleted_keys = keys[-MAX_DELETED_KEYS:]     # a new list: JSON columns track reassignment


def _clear_derived(db: Session, tid: int, where) -> List[AiObsTurn]:
    """Online evaluation results (judge reasons may quote the text) and review notes of the matching turns."""
    T = AiObsTurn
    rows = db.query(T).filter(T.tenant_id == tid, where, (T.evaluation.isnot(None)) | (T.review.isnot(None))).all()
    out = []
    for t in rows:
        note = (t.review or {}).get("note")
        if t.evaluation is None and not note:
            continue
        t.evaluation = None
        if note:
            t.review = {**t.review, "note": None}              # a new dict: JSON columns track reassignment
        out.append(t)
    return out


def _purge_text(db: Session, tid: int, cut: datetime) -> int:
    """Captured text older than the cut, a chunk of turns at a time, as a content delete by "retention"."""
    P, T, S = AiObsPayload, AiObsTurn, AiObsSession
    deleted = 0
    while True:
        turn_ids = [i for (i,) in db.query(P.turn_id).filter(P.tenant_id == tid, P.created_at < cut).distinct()
                    .limit(_CHUNK).all()]
        if not turn_ids:
            return deleted
        deleted += db.query(P).filter(P.tenant_id == tid, P.turn_id.in_(turn_ids), P.created_at < cut).delete(
            synchronize_session=False)
        kept = {i for (i,) in db.query(P.turn_id).filter(P.turn_id.in_(turn_ids)).distinct()}
        gone = [i for i in turn_ids if i not in kept]
        if gone:
            db.query(T).filter(T.tenant_id == tid, T.id.in_(gone)).update({"has_content": False}, synchronize_session=False)
            _clear_derived(db, tid, T.id.in_(gone))
            sessions = select(T.session_id).where(T.id.in_(gone))
            db.query(S).filter(S.tenant_id == tid, S.id.in_(sessions)).update(
                {"content_deleted_by": "retention", "content_deleted_at": datetime.utcnow()}, synchronize_session=False)
        db.commit()


def _purge_sessions(db: Session, tid: int, cut: datetime) -> int:
    n = 0
    while True:
        old = [i for (i,) in db.query(AiObsSession.id).filter(AiObsSession.tenant_id == tid, AiObsSession.last_at < cut)
               .limit(_CHUNK).all()]
        if not old:
            return n
        n += _delete(db, tid, old, "session", "retention")
        db.commit()


def _purge_sources(db: Session, tid: int, cut: datetime) -> int:
    """Sources not seen since the cut that have nothing left (no session, point, hit or eval job)."""
    S = AiObsSource
    q = db.query(S.id).filter(
        S.tenant_id == tid, S.last_seen < cut,
        ~exists().where(AiObsSession.source_id == S.id), ~exists().where(AiObsMetricPoint.source_id == S.id),
        ~exists().where(AiObsRuleHit.source_id == S.id), ~exists().where(AiObsEvalJob.source_id == S.id))
    ids = [i for (i,) in q.limit(_CHUNK * 10).all()]
    if ids:
        db.query(S).filter(S.tenant_id == tid, S.id.in_(ids)).delete(synchronize_session=False)
    return len(ids)


def purge(db: Session, tid: int, now: Optional[datetime] = None) -> Dict[str, int]:
    """Captured text past the payload retention (default 30 d); sessions, metric points and rule hits past the
    telemetry retention (default 90 d); then sources left empty. Commits (per chunk)."""
    from grc.models import Tenant
    now = now or datetime.utcnow()
    cfg = K.settings_of(db.query(Tenant).filter(Tenant.id == tid).first())
    p_cut, cut = now - timedelta(days=cfg["payload_retention_days"]), now - timedelta(days=cfg["retention_days"])
    texts = _purge_text(db, tid, p_cut)
    sessions = _purge_sessions(db, tid, cut)
    points = db.query(AiObsMetricPoint).filter(AiObsMetricPoint.tenant_id == tid, AiObsMetricPoint.ts < cut).delete(
        synchronize_session=False)
    hits = db.query(AiObsRuleHit).filter(AiObsRuleHit.tenant_id == tid, AiObsRuleHit.created_at < cut).delete(
        synchronize_session=False)
    sources = _purge_sources(db, tid, cut)
    from .net_usage import purge as purge_net
    net = purge_net(db, tid, cut)
    db.commit()
    return {"payloads_deleted": texts, "sessions_deleted": sessions, "points_deleted": points, "hits_deleted": hits,
            "sources_deleted": sources, "net_rows_deleted": net}
