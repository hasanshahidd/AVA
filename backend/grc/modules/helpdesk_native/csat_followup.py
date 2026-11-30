"""Low-CSAT follow-up (night-a).

When a requester rates a ticket at or below the tenant's threshold
(HDSettings.csat_followup_threshold stars of 5, default 2; 0 = off), open ONE
follow-up ticket so a lead calls the customer back:

  * linked to the original via origin_ticket_id/origin_process, so it shows
    "Raised from <process> #<id>" and the original lists it as related;
  * on the original ticket's team (or, when it had none, a team the original
    agent belongs to), assigned to that team's lead when it has one, otherwise
    left to the team's normal routing;
  * created through tickets.create_ticket, so SLA, audit and the existing
    `ticket_assigned` notification (bell + email via notify.notify_users, to the
    assignee or the team lead) all apply unchanged.

Called by both rating paths (portal + CSAT email link) AFTER the rating is
committed. Never raises: a failed follow-up must not lose the customer's rating.
"""
from __future__ import annotations

import logging
from typing import Optional

from sqlalchemy.orm import Session

from ...models import GRCUser, HDSettings, HDTicket, Team, TeamMember
from . import tickets
from .audit import hd_audit

logger = logging.getLogger(__name__)

DEFAULT_THRESHOLD = 2
SUBJECT_PREFIX = "Low CSAT follow-up"


def stars(rating) -> int:
    """Stored ratings are 0..1 (5 stars = 1.0)."""
    return int(round(float(rating) * 5))


def threshold(db: Session, tid: int) -> int:
    s = db.query(HDSettings).filter(HDSettings.tenant_id == tid).first()
    if s is None or s.csat_followup_threshold is None:
        return DEFAULT_THRESHOLD
    return int(s.csat_followup_threshold)


def _team_for(db: Session, tid: int, ticket: HDTicket) -> Optional[Team]:
    """The original ticket's team, else an active team the original agent is in."""
    if ticket.agent_group_id:
        team = db.query(Team).filter(Team.id == ticket.agent_group_id, Team.tenant_id == tid).first()
        if team:
            return team
    if not ticket.assigned_agent:
        return None
    return (db.query(Team)
            .join(TeamMember, TeamMember.team_id == Team.id)
            .join(GRCUser, GRCUser.id == TeamMember.user_id)
            .filter(Team.tenant_id == tid, Team.is_active == True,  # noqa: E712
                    GRCUser.email == ticket.assigned_agent)
            .order_by(Team.id).first())


def _existing(db: Session, tid: int, ticket: HDTicket) -> Optional[HDTicket]:
    # shortcut: the follow-up is recognised by origin link + subject prefix (no marker
    # column); add one if follow-ups ever get renamed or created another way.
    return (db.query(HDTicket)
            .filter(HDTicket.tenant_id == tid, HDTicket.origin_ticket_id == ticket.id,
                    HDTicket.subject.like(f"{SUBJECT_PREFIX}%"))
            .first())


def maybe_open_followup(db: Session, tid: int, ticket: HDTicket,
                        actor_email: Optional[str] = None) -> Optional[str]:
    """Open the follow-up when the committed rating is low. Returns its ticket name,
    or None (rating fine, feature off, already opened, or a failure — logged)."""
    try:
        rating = ticket.feedback_rating
        if rating is None or not 0 < float(rating) <= 1:
            return None
        limit = threshold(db, tid)
        given = stars(rating)
        if limit <= 0 or given > limit:
            return None
        if _existing(db, tid, ticket):
            return None
        team = _team_for(db, tid, ticket)
        lead = (db.query(GRCUser.email).filter(GRCUser.id == team.lead_user_id).scalar()
                if team and team.lead_user_id else None)
        comment = (ticket.feedback_extra or "").strip()
        description = (
            f"The requester rated ticket #{ticket.id} {given}/5.\n\n"
            + (f"Their comment: {comment}\n\n" if comment else "")
            + f"Contact them, find out what went wrong, and record the outcome here. "
              f"Original assignee: {ticket.assigned_agent or 'none'}."
        )
        res = tickets.create_ticket(db, tid, {
            "subject": f"{SUBJECT_PREFIX}: #{ticket.id} {ticket.subject or ''}".strip()[:255],
            "description": description,
            "process": "incident",
            "agent_group_id": team.id if team else None,
            "assigned_agent": lead,
            "customer_id": ticket.customer_id,
            "contact": ticket.contact or ticket.raised_by,
            "department_id": ticket.department_id,
            "origin_ticket_id": ticket.id,
            "origin_process": ticket.process or "incident",
        }, raised_by=None)
        name = res.get("name")
        hd_audit(db, tenant_id=tid, actor_email=actor_email, action="ticket.csat_followup",
                 entity="ticket", entity_id=ticket.id,
                 after={"followup_id": name, "stars": given, "threshold": limit,
                        "team_id": team.id if team else None, "assigned": bool(lead)})
        db.commit()  # persist the audit row
        return name
    except Exception:  # noqa: BLE001 — never lose the rating over a follow-up failure
        db.rollback()
        logger.warning("helpdesk csat follow-up failed ticket=%s", getattr(ticket, "id", None), exc_info=True)
        return None
