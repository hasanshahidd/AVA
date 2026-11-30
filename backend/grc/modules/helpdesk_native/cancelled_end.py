"""A ticket that ends Cancelled / Rejected is closed WITHOUT a resolution (QA r10 #1).

Such a ticket is in the Resolved status group (it is finished), but it was never resolved: it has no
resolution date, no time to resolve and no resolution SLA. Every count of "resolved" in the Help Desk
(dashboards, TAT, standard reports, report datasets, the incident report) reads ``resolution_date``,
so leaving it empty is the one place the rule lives. When it ended is kept in ``cancelled_on``.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import func
from sqlalchemy.orm import Session

from ...models import HDTicket, HDTicketStatus
from .sla_state import NOT_APPLICABLE, UNRESOLVED_ENDS


def close_unresolved(ticket, now: datetime) -> None:
    """Stamp a ticket entering Cancelled / Rejected: when it ended, and no resolution."""
    ticket.cancelled_on = now
    ticket.resolution_date = None
    ticket.resolution_time = None
    ticket.resolution_failed_by = None


def heal(db: Session, tid: int) -> int:
    """Boot heal: tickets cancelled before this rule were stamped as resolved. Move the stamp to
    ``cancelled_on`` and clear the resolution figures. Idempotent. Commits; returns rows healed."""
    rows = (db.query(HDTicket)
            .join(HDTicketStatus, HDTicketStatus.id == HDTicket.status_id)
            .filter(HDTicket.tenant_id == tid, HDTicketStatus.tenant_id == tid,
                    HDTicket.status_category == "Resolved", HDTicketStatus.category == "Resolved",
                    HDTicket.resolution_date.isnot(None),
                    func.lower(func.trim(HDTicketStatus.label_agent)).in_(tuple(UNRESOLVED_ENDS)))
            .all())
    for t in rows:
        ended = t.cancelled_on or t.resolution_date
        close_unresolved(t, ended)
        t.agreement_status = NOT_APPLICABLE
    db.commit()
    return len(rows)
