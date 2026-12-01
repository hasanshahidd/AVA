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

from ...models import HDStateTransition, HDTicket, HDTicketActivity, HDTicketStatus
from .sla_state import NOT_APPLICABLE, UNRESOLVED_ENDS

CANCELLED = "Cancelled"
_CANCEL_NAMES = ("cancelled", "canceled")
REQUESTER_CANCELLED = "cancelled by the requester"  # portal.cancel_request's activity line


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


def cancelled_status(db: Session, tid: int):
    """r16: the tenant's Cancelled status (any spelling or case), created when missing: a tenant seeded without
    one ended a cancelled change, and a requester's withdrawn request, as "Closed". Shared by every process,
    Resolved group, terminal; each process with a state machine may move into it from its open statuses.
    None only when an admin made a "Cancelled" outside the Resolved group (the label is unique per tenant)."""
    rows = (db.query(HDTicketStatus)
            .filter(HDTicketStatus.tenant_id == tid,
                    func.lower(func.trim(HDTicketStatus.label_agent)).in_(_CANCEL_NAMES)).all())
    if rows:
        return next((s for s in rows if s.category == "Resolved"), None)
    last = (db.query(func.max(HDTicketStatus.order)).filter(HDTicketStatus.tenant_id == tid).scalar() or 0)
    st = HDTicketStatus(tenant_id=tid, label_agent=CANCELLED, category="Resolved", process="shared",
                        is_terminal=True, enabled=True, order=last + 1, sort_order=last + 1)
    db.add(st)
    db.flush()
    resolved_ids = {i for (i,) in db.query(HDTicketStatus.id).filter(HDTicketStatus.tenant_id == tid,
                                                                     HDTicketStatus.category == "Resolved")}
    pairs = db.query(HDStateTransition.process, HDStateTransition.from_status_id, HDStateTransition.to_status_id)         .filter(HDStateTransition.tenant_id == tid).all()
    froms = {(p, sid) for p, a, b in pairs for sid in (a, b) if sid not in resolved_ids}
    for process, sid in sorted(froms):
        db.add(HDStateTransition(tenant_id=tid, process=process, from_status_id=sid, to_status_id=st.id))
    db.flush()
    return st


def heal_status(db: Session, tid: int) -> int:
    """Boot heal (r16): make sure the Cancelled status exists, then move tickets that were cancelled but show
    another end ("Closed"): a cancelled change (cancelled_on set) and a request its requester withdrew. They
    end Cancelled with cancelled_on and no resolution, like any cancel now. Idempotent. Commits; returns moves."""
    st = cancelled_status(db, tid)
    if st is None:
        db.commit()
        return 0
    withdrawn = (db.query(HDTicketActivity.ticket_id)
                 .filter(HDTicketActivity.tenant_id == tid, HDTicketActivity.action == REQUESTER_CANCELLED))
    rows = (db.query(HDTicket)
            .filter(HDTicket.tenant_id == tid, HDTicket.status_category == "Resolved", HDTicket.status_id != st.id,
                    (HDTicket.cancelled_on.isnot(None)) | (HDTicket.id.in_(withdrawn)))
            .all())
    moved = 0
    for t in rows:
        if t.status is not None and t.status.category == "Resolved" and                 (t.status.label_agent or "").strip().lower() in UNRESOLVED_ENDS:
            continue  # already ends Cancelled / Rejected
        t.status_id = st.id
        close_unresolved(t, t.cancelled_on or t.resolution_date or t.updated_at)
        t.agreement_status = NOT_APPLICABLE
        moved += 1
    db.commit()
    return moved
