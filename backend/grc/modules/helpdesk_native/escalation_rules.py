"""Configurable escalation rules + the manual Escalate button.

Rules (grc_hd_escalation_rule, admin page /helpdesk/admin/escalations) are evaluated
by the 5-minute beat sweep after the built-in L1->L2->L3 SLA escalation (which stays
the default and is untouched). Each enabled rule, in `sort_order`, is checked against
every open, running ticket that passes its process/priority filters; a match applies
its actions ONCE per (rule, ticket), recorded in grc_hd_escalation_firing.

Conditions (one per rule):
  sla_elapsed_pct         % of the running SLA window (resolution, else response) >= X
  unassigned_for_minutes  no assignee and created >= X minutes ago
  no_update_for_hours     no agent reply / status or field change for >= X hours
                          (the sweep's own escalation rows don't count as activity)
  breached                agreement_status Failed or a deadline already missed
  similar_incidents       X or more similar incidents within cluster_window_minutes
                          (escalation_cluster: its own action, suggest or declare a
                          major incident, instead of the per-ticket actions below)
  requester_vip           the requester is a VIP customer or contact (vip.py); no value,
                          fires once per open ticket like every rule
Actions (any combination): notify (assignee / team lead / listed users / a Governance
role), reassign to a team, raise priority one step, mark escalated with a reason,
open a major incident (helpdesk_native.major_incident, called lazily: if that module
isn't installed the firing is recorded as skipped).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Dict, List, Literal, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from ...models import (
    GRCUser, HDEscalationRule, HDRoleMap, HDTicket, HDTicketActivity, HDTicketPriority, Team, get_db,
)
from ...routers.auth_router import require_auth
from . import assignment, escalation, escalation_cluster, notify, sla_watch, vip
from .audit import hd_audit
from .common import iso, require_edit, require_settings_manage, require_settings_view, tenant_id

logger = logging.getLogger(__name__)

CONDITIONS = ("sla_elapsed_pct", "unassigned_for_minutes", "no_update_for_hours", "breached", "similar_incidents",
              "requester_vip")
NO_VALUE = ("breached", "requester_vip")  # conditions without a number
PROCESS = Literal["incident", "problem", "change", "service_request", "question"]
RULE_ACTIVITY = "Escalation rule "
_SEVERITY = {"urgent": 1, "critical": 1, "high": 2, "medium": 3, "low": 4}
_FIELDS = ("name", "enabled", "sort_order", "process", "priority_id", "condition_type",
           "condition_value", "notify_assignee", "notify_team_lead", "notify_emails",
           "notify_role", "reassign_team_id", "raise_priority", "mark_escalated", "escalation_reason",
           "open_major_incident", "cluster_window_minutes", "cluster_action")
MI_SKIPPED = "skipped: major incident module unavailable"
# r14 (prod #82): a team move (tier escalation, another rule, a person) is not undone by a rule within this window
MOVE_COOLDOWN = timedelta(hours=4)
_MOVE_PATTERNS = ("%moved to %", "cleared team")


# ─── evaluation ──────────────────────────────────────────────────────────────
def _prio_key(p) -> int:
    return p.rank if p.rank is not None else _SEVERITY.get((p.level or p.name or "").lower(), 99)


def higher_priority(db: Session, tid: int, current) -> Optional[HDTicketPriority]:
    """The next more severe enabled priority (rank 1 = most severe; level as fallback)."""
    if current is None:
        return None
    rows = (db.query(HDTicketPriority)
            .filter(HDTicketPriority.tenant_id == tid,
                    or_(HDTicketPriority.disabled.is_(None), HDTicketPriority.disabled.is_(False)))
            .all())
    above = [p for p in rows if _prio_key(p) < _prio_key(current)]
    return max(above, key=_prio_key) if above else None


def last_touch(db: Session, tid: int, tickets: List[HDTicket]) -> Dict[int, datetime]:
    """Latest human activity per ticket: created, last agent reply, or an activity row
    that isn't one of the sweep's own escalation rows."""
    ids = [t.id for t in tickets]
    acts = dict(db.query(HDTicketActivity.ticket_id, func.max(HDTicketActivity.created_at))
                .filter(HDTicketActivity.tenant_id == tid, HDTicketActivity.ticket_id.in_(ids),
                        ~HDTicketActivity.action.like(escalation.ACTIVITY_PREFIX + "%"),
                        ~HDTicketActivity.action.like(RULE_ACTIVITY + "%"))
                .group_by(HDTicketActivity.ticket_id).all()) if ids else {}
    return {t.id: max(d for d in (t.created_at, t.last_agent_response, acts.get(t.id)) if d)
            for t in tickets if t.created_at or t.last_agent_response or acts.get(t.id)}


def matches(rule: HDEscalationRule, t: HDTicket, now: datetime, touched: Optional[datetime],
            vip_requester: bool = False) -> bool:
    if rule.process and (t.process or "incident") != rule.process:
        return False
    if rule.priority_id and t.priority_id != rule.priority_id:
        return False
    c, v = rule.condition_type, float(rule.condition_value or 0)
    if c == "breached":
        return t.agreement_status == "Failed" or escalation.breached_deadline(t, now) is not None
    if c == "requester_vip":
        return vip_requester
    if c == "unassigned_for_minutes":
        # shortcut: measured from creation, not from the last un-assign; add an
        # unassigned_since column if re-queued tickets need their own clock.
        return not t.assigned_agent and bool(t.created_at) and now - t.created_at >= timedelta(minutes=v)
    if c == "no_update_for_hours":
        return touched is not None and now - touched >= timedelta(hours=v)
    if c == "sla_elapsed_pct":
        deadline = (t.resolution_by if t.resolution_by and not t.resolution_date
                    else t.response_by if not t.first_responded_on else None)
        pct = sla_watch.elapsed_pct(t, deadline, now)
        return pct is not None and pct >= v
    return False


def last_team_move(db: Session, tid: int, ticket_id: int) -> Optional[datetime]:
    """When the ticket last changed team, by anyone (route, tier escalation, rule, a person), or None."""
    return (db.query(func.max(HDTicketActivity.created_at))
            .filter(HDTicketActivity.tenant_id == tid, HDTicketActivity.ticket_id == ticket_id,
                    or_(*[func.lower(HDTicketActivity.action).like(p) for p in _MOVE_PATTERNS]))
            .scalar())


def move_blocked(db: Session, tid: int, t: HDTicket, team: Team, now: datetime) -> Optional[str]:
    """Why a rule must not move this ticket to `team` now, or None. Stops rules fighting each other and the
    SLA tier escalation: no move within MOVE_COOLDOWN of the last one, and never back to a team a rule
    already routed it to (A -> B -> A)."""
    last = last_team_move(db, tid, t.id)
    if last is not None and now - last < MOVE_COOLDOWN:
        return "team kept: it was moved less than 4 hours ago"
    back = (db.query(HDTicketActivity.id)
            .filter(HDTicketActivity.tenant_id == tid, HDTicketActivity.ticket_id == t.id,
                    HDTicketActivity.action.like(RULE_ACTIVITY + "%"),
                    HDTicketActivity.action.like(f"%moved to team {team.name}%")).first())
    return f"team kept: a rule already routed it to {team.name} once" if back else None


def _apply_actions(db: Session, tid: int, rule: HDEscalationRule, t: HDTicket,
                   now: Optional[datetime] = None) -> List[str]:
    """Ticket-changing actions; returns what changed (caller commits)."""
    done: List[str] = []
    if rule.reassign_team_id:
        team = db.query(Team).filter(Team.id == rule.reassign_team_id, Team.tenant_id == tid).first()
        blocked = move_blocked(db, tid, t, team, now or datetime.utcnow())             if team and team.id != t.agent_group_id else None
        if blocked:
            done.append(blocked)
        elif team and team.id != t.agent_group_id:
            old_team = t.agent_group_id
            t.agent_group_id, t.team = team.id, team
            assignment.route_to_team(db, t, old_team)  # the new team's auto-assignment picks the agent
            done.append(f"moved to team {team.name}")
    if rule.raise_priority:
        p = higher_priority(db, tid, t.priority)
        if p:
            t.priority_id, t.priority = p.id, p
            done.append(f"priority raised to {p.name or p.level}")
    if rule.mark_escalated:
        t.escalation_reason = rule.escalation_reason or f"Escalation rule: {rule.name}"
        done.append("marked escalated")
    if rule.open_major_incident:
        try:
            from grc.modules.helpdesk_native import major_incident
            declare = major_incident.declare
        except (ImportError, AttributeError):
            done.append(MI_SKIPPED)
        else:
            if (t.process or "incident") != "incident" or t.is_major or t.major_parent_id:
                done.append("major incident skipped: not a standalone incident")
            else:
                from fastapi import HTTPException
                try:  # declare() takes the ticket NAME and commits; it raises HTTPException on refusal
                    declare(db, tid, str(t.id), actor="escalation-rule")
                    done.append("major incident opened")
                except HTTPException as exc:
                    done.append(f"major incident skipped: {exc.detail}")
    return done


def _recipients(db: Session, tid: int, rule: HDEscalationRule, t: HDTicket) -> Tuple[List[str], List[int]]:
    emails = list(rule.notify_emails or [])
    ids: List[int] = []
    if rule.notify_assignee and t.assigned_agent:
        emails.append(t.assigned_agent)
    if rule.notify_team_lead:
        ids.append(notify._team_lead(db, t.agent_group_id))
    if rule.notify_role:  # same role resolution the approvals use (Governance -> Roles)
        presets = [p for (p,) in db.query(HDRoleMap.rbac_preset)
                   .filter(HDRoleMap.tenant_id == tid, HDRoleMap.code == rule.notify_role).all() if p]
        ids += notify._users_with_roles(db, tid, presets)
    return emails, [i for i in ids if i]


def _fire(db: Session, tid: int, rule: HDEscalationRule, t: HDTicket, now: Optional[datetime] = None) -> bool:
    if not sla_watch.claim(db, tid, t.id, f"rule:{rule.id}", rule_id=rule.id):
        db.rollback()
        return False
    before = {"agent_group_id": t.agent_group_id, "assigned_agent": t.assigned_agent,
              "priority_id": t.priority_id}
    done = _apply_actions(db, tid, rule, t, now)
    db.add(HDTicketActivity(tenant_id=tid, ticket_id=t.id,
                            action=f"{RULE_ACTIVITY}'{rule.name}': {'; '.join(done) or 'notified'}"))
    hd_audit(db, tenant_id=tid, actor_email=None, action="ticket.escalation_rule", entity="ticket",
             entity_id=t.id, before={**before, "rule_id": None},
             after={"agent_group_id": t.agent_group_id, "assigned_agent": t.assigned_agent,
                    "priority_id": t.priority_id, "rule_id": rule.id})
    db.commit()
    emails, ids = _recipients(db, tid, rule, t)
    if emails or ids:
        notify.notify_users(db, tid, subject=f"Escalation: ticket #{t.id} ({rule.name})",
                            message=f"'{t.subject}' matched escalation rule '{rule.name}'"
                                    + (f": {'; '.join(done)}." if done else "."),
                            emails=emails, user_ids=ids, kind="warning", ticket_id=t.id, event="escalated")
        db.commit()
    if any(d != MI_SKIPPED and not d.startswith("team kept") for d in done):
        sla_watch._emit("ticket_escalated", db, tid, t)
    return True


def run(db: Session, now: Optional[datetime] = None) -> int:
    """Evaluate every enabled rule in order; returns the number of firings."""
    now = now or datetime.utcnow()
    tid = tenant_id(db)
    rules = (db.query(HDEscalationRule)
             .filter(HDEscalationRule.tenant_id == tid, HDEscalationRule.enabled.is_(True))
             .order_by(HDEscalationRule.sort_order.asc(), HDEscalationRule.id.asc()).all())
    if not rules:
        return 0
    cands = sla_watch._open_running(db, tid)
    fired = sla_watch.fired_keys(db, tid, (t.id for t in cands))
    touched = last_touch(db, tid, cands)
    vips = vip.lookup(db, tid) if any(r.condition_type == "requester_vip" for r in rules) else None
    n = 0
    for rule in rules:
        rid, key = rule.id, f"rule:{rule.id}"
        if rule.condition_type == escalation_cluster.CONDITION:
            n += escalation_cluster.run_rule(db, tid, rule, now)
            continue
        for t in cands:
            if (t.id, key) in fired or not matches(rule, t, now, touched.get(t.id),
                                                   vips is not None and vip.why_vip(t, vips) is not None):
                continue
            try:
                n += _fire(db, tid, rule, t, now)
            except Exception:  # noqa: BLE001
                db.rollback()
                logger.exception("helpdesk escalation rule %s failed ticket=%s", rid, t.id)
    return n


# ─── manual Escalate ─────────────────────────────────────────────────────────
def detail_block(db: Session, t: HDTicket) -> dict:
    level = escalation.current_level(db, t)
    return {"level": level, "max_level": escalation.MAX_LEVEL, "reason": t.escalation_reason,
            "can_escalate": level < escalation.MAX_LEVEL and t.status_category != "Resolved"}


def manual_escalate(db: Session, tid: int, name: str, reason: str, actor: Optional[str]) -> dict:
    """Next tier via escalation.escalate (no tier mapping -> team kept, lead belled)."""
    from . import tickets  # lazy: tickets imports a lot
    reason = (reason or "").strip()
    if not reason:
        raise HTTPException(status_code=400, detail="A reason is required to escalate.")
    t = tickets._get_ticket(db, tid, name)
    if not t:
        raise HTTPException(status_code=404, detail="Ticket not found")
    if t.status_category == "Resolved" or t.is_merged:
        raise HTTPException(status_code=400, detail="A resolved or merged ticket can't be escalated.")
    level = escalation.current_level(db, t)
    if level >= escalation.MAX_LEVEL:
        raise HTTPException(status_code=400, detail=f"Already at the top tier (L{escalation.MAX_LEVEL}).")
    before = {"level": level, "agent_group_id": t.agent_group_id, "assigned_agent": t.assigned_agent,
              "support_group_code": t.support_group_code}
    t.escalation_reason = reason
    escalation.escalate(db, t, level + 1, "manual", manual=(actor, reason))
    hd_audit(db, tenant_id=tid, actor_email=actor, action="ticket.escalate", entity="ticket",
             entity_id=t.id, before=before,
             after={"level": level + 1, "agent_group_id": t.agent_group_id,
                    "assigned_agent": t.assigned_agent, "support_group_code": t.support_group_code})
    db.commit()
    sla_watch._emit("ticket_escalated", db, tid, t)
    return {"ok": True, "level": level + 1, "team": t.team.name if t.team else None}


# ─── rule CRUD ───────────────────────────────────────────────────────────────
class RuleIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    enabled: bool = True
    sort_order: int = Field(0, ge=0, le=100000)
    process: Optional[PROCESS] = None
    priority_id: Optional[int] = None
    condition_type: Literal["sla_elapsed_pct", "unassigned_for_minutes", "no_update_for_hours", "breached",
                            "similar_incidents", "requester_vip"]
    condition_value: float = Field(0, ge=0, le=1_000_000)
    notify_assignee: bool = False
    notify_team_lead: bool = False
    notify_emails: List[str] = Field(default_factory=list, max_length=20)
    notify_role: Optional[str] = Field(None, max_length=40)
    reassign_team_id: Optional[int] = None
    raise_priority: bool = False
    mark_escalated: bool = False
    escalation_reason: Optional[str] = Field(None, max_length=500)
    open_major_incident: bool = False
    cluster_window_minutes: Optional[int] = Field(None, ge=1, le=10080)
    cluster_action: Optional[Literal["suggest", "declare"]] = None


class EscalateBody(BaseModel):
    reason: str = Field(..., min_length=1, max_length=1000)


def rule_row(r: HDEscalationRule) -> dict:
    return {"id": r.id, **{f: getattr(r, f) for f in _FIELDS}, "modified": iso(r.updated_at)}


def _clean(db: Session, tid: int, body: RuleIn) -> dict:
    d = body.model_dump()
    d["name"] = d["name"].strip()
    if not d["name"]:
        raise HTTPException(status_code=400, detail="name is required")
    c, v = d["condition_type"], d["condition_value"]
    if c in NO_VALUE:
        d["condition_value"] = v = 0
    elif v <= 0:
        raise HTTPException(status_code=400, detail="The condition needs a value above 0.")
    if c == "sla_elapsed_pct" and v > 1000:
        raise HTTPException(status_code=400, detail="SLA elapsed % must be 1–1000.")
    cluster = c == escalation_cluster.CONDITION
    if cluster:
        if v < 2 or v != int(v) or v > 1000:
            raise HTTPException(status_code=400, detail="Similar incidents: N must be a whole number from 2 to 1000.")
        if not d["cluster_window_minutes"] or not d["cluster_action"]:
            raise HTTPException(status_code=400, detail="Similar incidents: set the time window and what to do.")
        # the cluster action replaces the per-ticket actions; notify fields stay as extra recipients
        d.update(process="incident", reassign_team_id=None, raise_priority=False, mark_escalated=False,
                 escalation_reason=None, open_major_incident=False)
    else:
        d.update(cluster_window_minutes=None, cluster_action=None)
    emails = []
    for e in d["notify_emails"]:
        e = (e or "").strip().lower()
        if not e:
            continue
        if "@" not in e or len(e) > 255:
            raise HTTPException(status_code=400, detail=f"'{e[:60]}' is not an email address")
        if e not in emails:
            emails.append(e)
    d["notify_emails"] = emails
    d["notify_role"] = (d["notify_role"] or "").strip() or None
    d["escalation_reason"] = (d["escalation_reason"] or "").strip() or None
    if d["priority_id"] and not db.query(HDTicketPriority.id).filter(
            HDTicketPriority.id == d["priority_id"], HDTicketPriority.tenant_id == tid).first():
        raise HTTPException(status_code=400, detail="Unknown priority")
    if d["reassign_team_id"] and not db.query(Team.id).filter(
            Team.id == d["reassign_team_id"], Team.tenant_id == tid).first():
        raise HTTPException(status_code=400, detail="Unknown team")
    if d["notify_role"] and not db.query(HDRoleMap.id).filter(
            HDRoleMap.code == d["notify_role"], HDRoleMap.tenant_id == tid).first():
        raise HTTPException(status_code=400, detail="Unknown role")
    if not cluster and not (d["notify_assignee"] or d["notify_team_lead"] or emails or d["notify_role"]
            or d["reassign_team_id"] or d["raise_priority"] or d["mark_escalated"]
            or d["open_major_incident"]):
        raise HTTPException(status_code=400, detail="Pick at least one action.")
    return d


def _get_rule(db: Session, tid: int, rid: int) -> HDEscalationRule:
    r = db.query(HDEscalationRule).filter(HDEscalationRule.id == rid, HDEscalationRule.tenant_id == tid).first()
    if not r:
        raise HTTPException(status_code=404, detail="Escalation rule not found")
    return r


router = APIRouter(prefix="/helpdesk")
R = "/admin/escalation-rules"


@router.get(R)
def list_rules(db: Session = Depends(get_db), _: bool = Depends(require_settings_view)):
    tid = tenant_id(db)
    rows = (db.query(HDEscalationRule).filter(HDEscalationRule.tenant_id == tid)
            .order_by(HDEscalationRule.sort_order.asc(), HDEscalationRule.id.asc()).all())
    return {"rules": [rule_row(r) for r in rows]}


@router.post(R)
def create_rule(body: RuleIn, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    r = HDEscalationRule(tenant_id=tid, **_clean(db, tid, body))
    db.add(r)
    db.flush()
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="escalation_rule.create",
             entity="escalation_rule", entity_id=r.id, before={}, after=rule_row(r))
    db.commit()
    return {"ok": True, "rule": rule_row(r)}


@router.put(R + "/{rid}")
def update_rule(rid: int, body: RuleIn, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    r = _get_rule(db, tid, rid)
    before = rule_row(r)
    for k, v in _clean(db, tid, body).items():
        setattr(r, k, v)
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="escalation_rule.update",
             entity="escalation_rule", entity_id=r.id, before=before, after=rule_row(r))
    db.commit()
    return {"ok": True, "rule": rule_row(r)}


@router.delete(R + "/{rid}")
def delete_rule(rid: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth),
                _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    r = _get_rule(db, tid, rid)
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="escalation_rule.delete",
             entity="escalation_rule", entity_id=r.id, before=rule_row(r), after={})
    db.delete(r)  # its firing rows go with it (ON DELETE CASCADE)
    db.commit()
    return {"ok": True}


@router.post("/tickets/{name}/escalate")
def escalate_ticket(name: str, body: EscalateBody, db: Session = Depends(get_db),
                    user: GRCUser = Depends(require_auth), _: bool = Depends(require_edit)):
    return manual_escalate(db, tenant_id(db), name, body.reason, user.email)
