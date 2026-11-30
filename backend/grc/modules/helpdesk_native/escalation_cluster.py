"""Cluster escalation (night-e): "N or more similar incidents within M minutes".

An escalation rule with condition_type "similar_incidents" (condition_value = N,
cluster_window_minutes = M) is evaluated by the same 5-minute sweep as the other
rules (escalation_rules.run). Similar = the same incident category AND the same CI,
business service or location; no AI. Only open, standalone incidents count (not a
major incident, not already a child of one), and an incident counts towards a rule
once (the grc_hd_escalation_firing ledger, key "rule:<id>"), so each fresh batch of
N similar incidents fires the rule once.

cluster_action:
  suggest  a banner on the newest incident ("declare a major incident and link
           them?") + a bell to its team lead (and the rule's notify list);
  declare  the oldest incident is declared major (major_incident.declare) and the
           rest are linked to it (major_incident.link_children).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Iterable, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...models import HDClusterSuggestion, HDEscalationFiring, HDEscalationRule, HDTicket, HDTicketActivity, get_db
from . import notify
from .audit import hd_audit
from .common import current_user_email, iso, require_edit, require_processes_manage, tenant_id

logger = logging.getLogger(__name__)

CONDITION = "similar_incidents"
ANCHORS = ("ci_id", "business_service_id", "location_id")
ACTOR = "escalation-rule"


# ─── pure grouping (unit-tested) ─────────────────────────────────────────────
def find_clusters(rows: Iterable, n: int) -> List[list]:
    """Groups of >= n tickets sharing incident_category_id and one anchor (CI,
    service or location). Largest group first; a ticket joins one group only.
    Each group is returned oldest (lowest id) first."""
    groups: dict = {}
    for t in rows:
        if not t.incident_category_id:
            continue
        for f in ANCHORS:
            v = getattr(t, f, None)
            if v:
                groups.setdefault((t.incident_category_id, f, v), []).append(t)
    used: set = set()
    out: List[list] = []
    for g in sorted(groups.values(), key=len, reverse=True):
        g = [t for t in g if t.id not in used]
        if len(g) >= n:
            out.append(sorted(g, key=lambda t: t.id))
            used |= {t.id for t in g}
    return out


# ─── sweep ───────────────────────────────────────────────────────────────────
def _candidates(db: Session, tid: int, rule: HDEscalationRule, now: datetime) -> List[HDTicket]:
    key = f"rule:{rule.id}"
    counted = db.query(HDEscalationFiring.ticket_id).filter(HDEscalationFiring.tenant_id == tid,
                                                             HDEscalationFiring.key == key)
    q = (db.query(HDTicket)
         .filter(HDTicket.tenant_id == tid, HDTicket.process == "incident",
                 HDTicket.created_at >= now - timedelta(minutes=rule.cluster_window_minutes or 0),
                 or_(HDTicket.status_category.is_(None), HDTicket.status_category != "Resolved"),
                 or_(HDTicket.is_merged.is_(None), HDTicket.is_merged.is_(False)),
                 or_(HDTicket.is_major.is_(None), HDTicket.is_major.is_(False)),
                 HDTicket.major_parent_id.is_(None),
                 HDTicket.incident_category_id.isnot(None),
                 ~HDTicket.id.in_(counted)))
    if rule.priority_id:
        q = q.filter(HDTicket.priority_id == rule.priority_id)
    return q.all()


def _claim(db: Session, tid: int, rule: HDEscalationRule, members: List[HDTicket]) -> bool:
    try:
        with db.begin_nested():
            db.add_all(HDEscalationFiring(tenant_id=tid, ticket_id=t.id, key=f"rule:{rule.id}", rule_id=rule.id)
                       for t in members)
        return True
    except IntegrityError:
        return False


def _ids(members: List[HDTicket]) -> List[int]:
    return [t.id for t in members]


def _fire(db: Session, tid: int, rule: HDEscalationRule, members: List[HDTicket]) -> None:
    from . import escalation_rules, major_incident  # lazy: both import this module's neighbours
    if not _claim(db, tid, rule, members):
        db.rollback()
        return
    oldest, newest = members[0], members[-1]
    window = rule.cluster_window_minutes
    what = f"{len(members)} similar incidents in {window} min"
    if rule.cluster_action == "declare":
        major_incident.declare(db, tid, str(oldest.id), actor=ACTOR)  # commits (with the ledger rows)
        major_incident.link_children(db, tid, str(oldest.id), _ids(members[1:]), actor=ACTOR)
        focus, done = oldest, f"declared #{oldest.id} a major incident and linked {len(members) - 1}"
    else:
        db.add(HDClusterSuggestion(tenant_id=tid, rule_id=rule.id, ticket_id=newest.id, member_ids=_ids(members)))
        focus, done = newest, "suggested a major incident"
    db.add(HDTicketActivity(tenant_id=tid, ticket_id=focus.id,
                            action=f"{escalation_rules.RULE_ACTIVITY}'{rule.name}': {what}; {done}"))
    hd_audit(db, tenant_id=tid, actor_email=None, action=f"ticket.cluster_{rule.cluster_action}", entity="ticket",
             entity_id=focus.id, after={"rule_id": rule.id, "members": _ids(members)})
    db.commit()
    emails, ids = escalation_rules._recipients(db, tid, rule, focus)
    ids.append(notify._team_lead(db, focus.agent_group_id))
    notify.notify_users(db, tid, subject=f"Possible major incident: {what} ({rule.name})"[:200],
                        message=f"Incidents #{', #'.join(map(str, _ids(members)))} look related: {done}.",
                        emails=emails, user_ids=[i for i in ids if i], kind="warning", ticket_id=focus.id)
    db.commit()


def run_rule(db: Session, tid: int, rule: HDEscalationRule, now: datetime) -> int:
    n = 0
    for members in find_clusters(_candidates(db, tid, rule, now), max(int(rule.condition_value or 0), 2)):
        try:
            _fire(db, tid, rule, members)
            n += 1
        except Exception:  # noqa: BLE001
            db.rollback()
            logger.exception("helpdesk cluster rule %s failed members=%s", rule.id, _ids(members))
    return n


# ─── banner on the newest incident ───────────────────────────────────────────
def _open_suggestion(db: Session, tid: int, t: HDTicket) -> Optional[HDClusterSuggestion]:
    if t.is_major or t.major_parent_id:
        return None
    return (db.query(HDClusterSuggestion)
            .filter(HDClusterSuggestion.tenant_id == tid, HDClusterSuggestion.ticket_id == t.id,
                    HDClusterSuggestion.status == "open")
            .order_by(HDClusterSuggestion.id.desc()).first())


def _eligible(db: Session, tid: int, ids: List[int]) -> List[HDTicket]:
    """Members that can still join a major incident, oldest first."""
    rows = db.query(HDTicket).filter(HDTicket.tenant_id == tid, HDTicket.id.in_(ids or [0])).all()
    return sorted((t for t in rows if not t.is_major and not t.major_parent_id and not t.is_merged
                   and t.status_category != "Resolved"), key=lambda t: t.id)


def block(db: Session, tid: int, t: HDTicket) -> Optional[dict]:
    s = _open_suggestion(db, tid, t)
    if not s:
        return None
    rule = db.query(HDEscalationRule).filter(HDEscalationRule.id == s.rule_id, HDEscalationRule.tenant_id == tid).first()
    return {"id": s.id, "rule": rule.name if rule else None,
            "window_minutes": rule.cluster_window_minutes if rule else None, "created": iso(s.created_at),
            "members": [{"name": str(m.id), "subject": m.subject, "created": iso(m.created_at)}
                        for m in _eligible(db, tid, s.member_ids)]}


def _get(db: Session, tid: int, name: str) -> HDClusterSuggestion:
    from . import tickets
    t = tickets._get_ticket(db, tid, name)
    s = _open_suggestion(db, tid, t) if t else None
    if not s:
        raise HTTPException(status_code=404, detail="No open major-incident suggestion on this ticket")
    return s


def accept(db: Session, tid: int, name: str, actor: Optional[str]) -> dict:
    from . import major_incident
    s = _get(db, tid, name)
    members = _eligible(db, tid, s.member_ids)
    if len(members) < 2:
        raise HTTPException(status_code=400, detail="Fewer than two of these incidents are still open and unlinked.")
    s.status, s.decided_by, s.decided_at = "accepted", actor, datetime.utcnow()
    major_incident.declare(db, tid, str(members[0].id), actor)  # commits the decision too
    res = major_incident.link_children(db, tid, str(members[0].id), _ids(members[1:]), actor)
    hd_audit(db, tenant_id=tid, actor_email=actor, action="cluster_suggestion.accept", entity="ticket",
             entity_id=s.ticket_id, after={"suggestion_id": s.id, "major": members[0].id, "linked": res["linked"]})
    db.commit()
    return {"ok": True, "major": str(members[0].id), "linked": res["linked"], "skipped": res["skipped"]}


def dismiss(db: Session, tid: int, name: str, actor: Optional[str]) -> dict:
    s = _get(db, tid, name)
    s.status, s.decided_by, s.decided_at = "dismissed", actor, datetime.utcnow()
    hd_audit(db, tenant_id=tid, actor_email=actor, action="cluster_suggestion.dismiss", entity="ticket",
             entity_id=s.ticket_id, after={"suggestion_id": s.id})
    db.commit()
    return {"ok": True}


router = APIRouter(prefix="/helpdesk/tickets", tags=["Help Desk cluster escalation (native)"])


@router.post("/{name}/cluster/accept", dependencies=[Depends(require_edit), Depends(require_processes_manage)])
def http_accept(name: str, db: Session = Depends(get_db), actor: str = Depends(current_user_email)):
    return accept(db, tenant_id(db), name, actor)


@router.post("/{name}/cluster/dismiss", dependencies=[Depends(require_edit)])
def http_dismiss(name: str, db: Session = Depends(get_db), actor: str = Depends(current_user_email)):
    return dismiss(db, tenant_id(db), name, actor)
