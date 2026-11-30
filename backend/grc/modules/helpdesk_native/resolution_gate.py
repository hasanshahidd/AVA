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


# r13 (prod #14): a change waiting for CAB approval was resolved by its raiser and the approval was
# left hanging. While an approval is pending only Cancel ends the ticket (it withdraws the approval).
PENDING = ("pending", "pending_approval")
NEEDS_DECISION = ("This is waiting for approval, so it can't be resolved or closed yet. Wait for the "
                  "approvers' decision, or Cancel it to withdraw the approval request.")


def approval_refusal(ticket, new_status):
    """The reason a move must wait for the pending approval, or None (Cancel / Reject always pass)."""
    if (getattr(ticket, "approval_state", None) or "") in PENDING and resolves(new_status):
        return NEEDS_DECISION
    return None


def refusal(ticket, new_status):
    """The plain-words reason this move must go through Resolve, or None. A ticket already in the
    Resolved group (Resolved -> Closed) was resolved with its record, so it moves freely."""
    if ticket.status_category != RESOLVED and resolves(new_status):
        return NEEDS_RESOLVE
    return None
