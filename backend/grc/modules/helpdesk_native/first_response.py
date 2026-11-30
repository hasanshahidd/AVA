"""When a ticket's first response is recorded (QA r7).

Only a genuine agent response counts: a public reply (tickets._public_reply), an agent's
resolution notes (tickets.resolve), or an agent moving the ticket into a working status
(this module). Cancelling, closing, putting on hold, approval parking and every system move
never count, so a ticket cancelled with no reply shows its response SLA as not met / not
applicable instead of "Met".
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session

# Statuses that only say who owns the ticket, not that anyone answered.
NOT_A_RESPONSE = frozenset({"assigned"})


def is_working(db: Session, tid: int, ticket, new_status) -> bool:
    """An Open-category status past the process's entry status (In Progress, Investigation,
    Replied …), excluding assignment-only statuses."""
    if (new_status.category or "") != "Open":
        return False
    if (new_status.label_agent or "").strip().lower() in NOT_A_RESPONSE:
        return False
    from .tickets import _default_open_status  # lazy: tickets imports this module
    entry = _default_open_status(db, tid, ticket.process or "incident")
    return entry is None or entry.id != new_status.id


def on_agent_status(db: Session, tid: int, ticket, new_status, now: Optional[datetime] = None) -> None:
    """Stamp first_responded_on when an agent moves the ticket into a working status."""
    if ticket.first_responded_on is None and is_working(db, tid, ticket, new_status):
        ticket.first_responded_on = now or datetime.utcnow()
