"""A move INTO the Resolved group that really resolves a ticket (Resolved, Closed, Fulfilled; not
Cancelled or Rejected) goes through Resolve, which records the resolution code and notes (QA r9 #1).

The status picker, the bulk "Set status" and the /status and /update endpoints all ask here, so
none of them can resolve a ticket without the code and notes. ``tickets.resolve`` itself and
system resolves (an NMS "up" alert) don't: they bring their own record.
"""
from __future__ import annotations

from .sla_state import ends_unresolved

RESOLVED = "Resolved"
NEEDS_RESOLVE = ("Resolving needs a resolution code and notes. Use Resolve on the ticket "
                 "to record how it was fixed.")


def resolves(status) -> bool:
    """This status resolves a ticket (as opposed to ending it as Cancelled / Rejected)."""
    return status is not None and (status.category or "") == RESOLVED and not ends_unresolved(status)


def refusal(ticket, new_status):
    """The plain-words reason this move must go through Resolve, or None. A ticket already in the
    Resolved group (Resolved -> Closed) was resolved with its record, so it moves freely."""
    if ticket.status_category != RESOLVED and resolves(new_status):
        return NEEDS_RESOLVE
    return None
