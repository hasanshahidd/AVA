"""The ONE live SLA status, derived from the ticket's deadlines at a given moment.

The stored `agreement_status` is only rewritten when a ticket changes or the
5-minute beat sweep runs, so on its own it goes stale ("First Response Due" on a
ticket whose deadline passed hours ago). The dashboard, the ticket list and the
Help Desk reports all read `live_status` (sla.py's own rule, evaluated now), and
the reports persist it first (`sync_stored`) so SQL filters and breakdowns over
the column agree with the dashboard to the ticket.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import or_
from sqlalchemy.orm import Session

from ...models import HDTicket
from . import sla


class _Probe:
    """Reads through to the ticket; keeps the derived status to itself, so deriving
    never dirties the ORM row."""

    def __init__(self, ticket) -> None:
        object.__setattr__(self, "_t", ticket)
        object.__setattr__(self, "agreement_status", ticket.agreement_status)

    def __getattr__(self, name):
        return getattr(self._t, name)

    def __setattr__(self, name, value) -> None:
        if name != "agreement_status":
            raise AttributeError(f"read-only probe: {name}")
        object.__setattr__(self, name, value)


def live_status(t, now: Optional[datetime] = None) -> Optional[str]:
    """Failed is sticky (as in sla.py); otherwise re-derive from the deadlines."""
    if t.agreement_status == "Failed":
        return "Failed"
    if not (t.response_by or t.resolution_by):
        return t.agreement_status
    probe = _Probe(t)
    sla.refresh_agreement_status(probe, now or datetime.utcnow())
    return probe.agreement_status


def is_breached(t, now: Optional[datetime] = None) -> bool:
    return live_status(t, now) == "Failed"


def sync_stored(db: Session, tid: int, now: Optional[datetime] = None) -> int:
    """Persist the live status on every ticket whose stored one is stale. Commits."""
    now = now or datetime.utcnow()
    changed = 0
    rows = (db.query(HDTicket)
            .filter(HDTicket.tenant_id == tid, or_(HDTicket.response_by.isnot(None),
                                                   HDTicket.resolution_by.isnot(None)),
                    or_(HDTicket.agreement_status.is_(None), HDTicket.agreement_status != "Failed"))
            .all())
    stale: dict = {}
    for t in rows:
        live = live_status(t, now)
        if live != t.agreement_status:
            stale.setdefault(live, []).append(t.id)
    for status, ids in stale.items():
        # keep updated_at: a status catching up with the clock is not an edit (Recent tickets order)
        changed += (db.query(HDTicket).filter(HDTicket.tenant_id == tid, HDTicket.id.in_(ids))
                    .update({HDTicket.agreement_status: status, HDTicket.updated_at: HDTicket.updated_at},
                            synchronize_session=False))
    db.commit()
    return changed
