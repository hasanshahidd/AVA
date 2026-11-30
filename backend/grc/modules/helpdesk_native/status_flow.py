"""Which statuses a ticket may move to next, and a plain-words reason when a move is refused.

The state machine itself is data (grc_hd_state_transition, Governance -> State transitions) and
``tickets.transition_allowed`` enforces it. This module only reads it for the UI: the ticket page's
status picker offers the current status plus the moves allowed right now (detail["next_statuses"]),
so an agent is never shown a status from another process or one the workflow forbids.
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy.orm import Session

from ...models import HDStateTransition, HDTicketStatus

_ARTICLE = {"incident": "An incident", "problem": "A problem", "change": "A change",
            "service_request": "A service request", "question": "A question"}


def _process_statuses(db: Session, tid: int, process: str) -> list:
    rows = (db.query(HDTicketStatus)
            .filter(HDTicketStatus.tenant_id == tid, HDTicketStatus.enabled == True)  # noqa: E712
            .all())
    rows = [s for s in rows if s.process in (process, "shared", None)]  # never another process's status
    rows.sort(key=lambda s: (s.order if s.order is not None else 9999, s.id))
    return rows


def next_statuses(db: Session, tid: int, ticket) -> list[dict]:
    """The current status first, then every status this ticket may move to now (same rule as a save)."""
    from .tickets import transition_allowed
    process = ticket.process or "incident"
    out = [s for s in _process_statuses(db, tid, process)
           if s.id == ticket.status_id or transition_allowed(db, tid, ticket, s)[0]]
    cur = ticket.status if ticket.status_id else None
    if cur is not None and all(s.id != cur.id for s in out):
        out.insert(0, cur)  # a legacy ticket in another process's status still shows where it is
    out.sort(key=lambda s: 0 if s.id == ticket.status_id else 1)
    from .resolution_gate import resolves
    return [{"name": s.label_agent, "category": s.category, "current": s.id == ticket.status_id,
             "resolves": resolves(s)} for s in out]  # r9: picking a resolving status opens Resolve


def allowed_labels(db: Session, tid: int, process: str, from_status_id: int) -> list[str]:
    rows = (db.query(HDTicketStatus.label_agent)
            .join(HDStateTransition, HDStateTransition.to_status_id == HDTicketStatus.id)
            .filter(HDStateTransition.tenant_id == tid, HDStateTransition.process == process,
                    HDStateTransition.from_status_id == from_status_id, HDTicketStatus.tenant_id == tid)
            .order_by(HDTicketStatus.order.asc())
            .all())
    return [r[0] for r in rows]


def _join(labels: list[str]) -> str:
    return labels[0] if len(labels) == 1 else f"{', '.join(labels[:-1])} or {labels[-1]}"


def refusal(db: Session, tid: int, process: str, from_status_id: int, to_label: str) -> str:
    """e.g. "An incident can't go from New to In Progress directly. From New it can move to Assigned or Cancelled." """
    cur: Optional[HDTicketStatus] = (db.query(HDTicketStatus)
                                     .filter(HDTicketStatus.tenant_id == tid, HDTicketStatus.id == from_status_id)
                                     .first())
    here = cur.label_agent if cur else "its current status"
    msg = f"{_ARTICLE.get(process, 'This ticket')} can't go from {here} to {to_label} directly."
    nxt = allowed_labels(db, tid, process, from_status_id)
    return f"{msg} From {here} it can move to {_join(nxt)}." if nxt else f"{msg} {here} is a final status."
