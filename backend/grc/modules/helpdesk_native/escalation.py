"""SLA-breach auto-escalation (L1 -> L2 -> L3), run by the Celery beat sweep in
grc/tasks/helpdesk_escalation.py every 5 minutes.

When an open ticket misses its first-response or resolution deadline it escalates:
  * L2 the moment the earliest missed deadline passes;
  * L3 once it has stayed overdue for one more full SLA window (deadline - SLA start,
    at least 1h). Timing therefore follows the ticket's own SLA policy / ITSM target.

Each escalation step:
  1. appends an activity row "SLA escalation L<n>: ..." (the ticket's audit trail AND
     the idempotency key: the current level = 1 + number of such rows, so a level is
     never applied twice);
  2. reassigns to the next-level support group when one is configured (below);
  3. sends an in-app notification (header bell, grc_workflow_notifications) to the
     assigned agent and the leads (grc_teams.lead_user_id) of the old and new team.

Configuring L2/L3 (no extra settings): in Governance -> Support groups give each tier
a code ending in L1/L2/L3 with the same stem, each mapped to its team, e.g.
GRP-NET-L1 -> "Network L1", GRP-NET-L2 -> "Network L2", GRP-NET-L3 -> "Network L3".
A ticket in GRP-NET-L1 that breaches moves to GRP-NET-L2 and the L2 team's normal
auto-assignment picks the agent (assignment.route_to_team; nobody available -> it waits
unassigned and the L2 lead is belled), then to GRP-NET-L3. A ticket whose group has no
L-suffix, or whose next-tier group does not exist, keeps its team: the level is still
recorded and the team lead + agent are notified.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from typing import List, Optional, Tuple

from sqlalchemy import or_
from sqlalchemy.orm import Session

from ...models import (
    GRCUser, HDSupportGroupMap, HDTicket, HDTicketActivity, Team, WorkflowNotification,
)
from . import assignment

logger = logging.getLogger(__name__)

MAX_LEVEL = 3
MIN_WINDOW = timedelta(hours=1)
ACTIVITY_PREFIX = "SLA escalation L"
MANUAL_PREFIX = "Escalated to L"  # manual Escalate button; counts toward the level too
_TIER_RE = re.compile(r"^(.*?)(L)(\d)$", re.IGNORECASE)


# ─── pure selection logic (unit-tested) ──────────────────────────────────────
def breached_deadline(ticket, now: datetime) -> Optional[Tuple[str, datetime]]:
    """(which, deadline) of the earliest missed SLA deadline of an OPEN, running
    ticket, else None. Paused / on-hold / awaiting-approval / resolved / merged
    tickets never escalate (their SLA clock is not running)."""
    if (ticket.status_category in ("Resolved", "Paused") or ticket.on_hold_since
            or ticket.is_merged or (ticket.approval_state or "") == "pending_approval"):
        return None
    missed = []
    if ticket.response_by and not ticket.first_responded_on and ticket.response_by < now:
        missed.append(("first-response", ticket.response_by))
    if ticket.resolution_by and not ticket.resolution_date and ticket.resolution_by < now:
        missed.append(("resolution", ticket.resolution_by))
    return min(missed, key=lambda m: m[1]) if missed else None


def due_level(ticket, now: datetime) -> int:
    """The escalation level the ticket should be at right now (1 = not escalated)."""
    hit = breached_deadline(ticket, now)
    if hit is None:
        return 1
    deadline = hit[1]
    start = ticket.service_level_agreement_creation or ticket.created_at or deadline
    window = max(deadline - start, MIN_WINDOW)
    return min(MAX_LEVEL, 2 + int((now - deadline) // window))


def next_tier_code(code: Optional[str], level: int) -> Optional[str]:
    """GRP-NET-L1 + level 2 -> GRP-NET-L2 (keeps the stem and the L's case)."""
    m = _TIER_RE.match(code or "")
    return f"{m.group(1)}{m.group(2)}{level}" if m else None


# ─── side effects ────────────────────────────────────────────────────────────
def current_level(db: Session, ticket: HDTicket) -> int:
    # shortcut: count-based idempotency assumes ONE sweep at a time (one ava-scheduler
    # with embedded beat); add a ticket column + compare-and-set if beat ever scales out.
    n = (db.query(HDTicketActivity.id)
         .filter(HDTicketActivity.ticket_id == ticket.id,
                 or_(HDTicketActivity.action.like(ACTIVITY_PREFIX + "%"),
                     HDTicketActivity.action.like(MANUAL_PREFIX + "%")))
         .count())
    return 1 + n


def _team_lead(db: Session, team_id: Optional[int]) -> Optional[int]:
    if not team_id:
        return None
    team = db.query(Team).filter(Team.id == team_id).first()
    return team.lead_user_id if team else None


def _user_id(db: Session, email: Optional[str]) -> Optional[int]:
    if not email:
        return None
    u = db.query(GRCUser.id).filter(GRCUser.email == email).first()
    return u.id if u else None


def escalate(db: Session, ticket: HDTicket, level: int, why: str,
             manual: Optional[Tuple[Optional[str], str]] = None) -> None:
    """Apply ONE escalation step to `level`. `manual` = (actor, reason) for the
    Escalate button (activity/bell say so instead of "SLA breached"). Caller commits."""
    old_team, old_agent = ticket.agent_group_id, ticket.assigned_agent
    moved = ""
    code = next_tier_code(ticket.support_group_code, level)
    grp = (db.query(HDSupportGroupMap)
           .filter(HDSupportGroupMap.tenant_id == ticket.tenant_id, HDSupportGroupMap.code == code)
           .first()) if code else None
    if grp is not None and grp.team_id:
        ticket.support_group_code = grp.code
        ticket.agent_group_id = grp.team_id
        moved = f"; moved to support group {grp.code}"
        if old_agent and grp.team_id != old_team:
            moved += f" (was assigned to {old_agent})"

    if manual:
        cause = f"escalated by {manual[0] or 'an agent'}: {manual[1]}"
        action = f"{MANUAL_PREFIX}{level} by {manual[0] or 'an agent'}: {manual[1]}{moved}"
    else:
        cause = f"{why} SLA breached"
        action = f"{ACTIVITY_PREFIX}{level}: {cause}{moved}"
    db.add(HDTicketActivity(tenant_id=ticket.tenant_id, ticket_id=ticket.id, action=action))
    # the next tier takes over: its own auto-assignment picks the agent (or it waits, lead belled)
    assignment.route_to_team(db, ticket, old_team, keep_assignee=False)

    recipients: List[int] = []
    for uid in (_user_id(db, old_agent), _team_lead(db, old_team), _team_lead(db, ticket.agent_group_id)):
        if uid and uid not in recipients:
            recipients.append(uid)
    for uid in recipients:
        db.add(WorkflowNotification(
            tenant_id=ticket.tenant_id, user_id=uid, notification_type="warning",
            subject=f"Ticket #{ticket.id} escalated to support tier L{level}",
            message=f"'{ticket.subject}': {cause}{moved}.",
        ))


def run_sweep(db: Session, now: Optional[datetime] = None) -> int:
    """Escalate every open breached ticket in this tenant DB by one level when due.
    Returns the number of escalation steps applied. One ticket's failure rolls back
    only that ticket."""
    now = now or datetime.utcnow()
    candidates = (db.query(HDTicket.id)
                  .filter((HDTicket.status_category.is_(None))
                          | (HDTicket.status_category.notin_(("Resolved", "Paused"))))
                  .filter((HDTicket.response_by < now) | (HDTicket.resolution_by < now))
                  .all())
    done = 0
    for (tid_,) in candidates:
        try:
            ticket = db.query(HDTicket).filter(HDTicket.id == tid_).first()
            hit = breached_deadline(ticket, now) if ticket else None
            if hit is None:
                continue
            level = current_level(db, ticket)
            if level >= MAX_LEVEL or due_level(ticket, now) <= level:
                continue
            escalate(db, ticket, level + 1, hit[0])
            db.commit()
            done += 1
        except Exception:  # noqa: BLE001
            db.rollback()
            logger.exception("helpdesk escalation failed ticket=%s", tid_)
    return done
