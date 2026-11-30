"""What the ticket page's stepper and assignee control need to guide the agent (owner #23/#24, 2026-11-30).

* ``assign_block``: who can take this ticket. With a team, only its eligible members (assignment._members: an
  active Help Desk agent whose role can view and edit tickets, workable.py), and when nobody qualifies, why
  in plain words, so the assignee field never sits there greyed out with no explanation.
* ``auto_close_days``: Settings -> General auto-close (tickets.close_tickets_after_n_days), or None when off.
* ``from_alert``: the ticket was opened by a monitoring alert (itsm_integrations). Only such a ticket can be
  resolved automatically, by its alert's recovery message; every other ticket is resolved by a person.

Read-only. Private to the ticket detail endpoint (router.ticket_detail).
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy.orm import Session

from ...models import HDAgent


def assign_block(db: Session, tid: int, t) -> dict:
    team = getattr(t, "team", None)
    if team is None:
        return {"team": None, "eligible": None, "reason": None}
    from .assignment import _members
    emails = _members(db, tid, team)
    names = {a.user: a.agent_name for a in db.query(HDAgent).filter(HDAgent.tenant_id == tid, HDAgent.user.in_(emails))} \
        if emails else {}
    reason = None
    if not emails:
        name = team.name
        members = [m.user.email for m in (team.members or []) if m.user and m.user.email]
        if not members:
            reason = (f"{name} has no members yet: add people to it (Administration → Teams), "
                      "or pick another team.")
        elif not db.query(HDAgent.id).filter(HDAgent.tenant_id == tid, HDAgent.user.in_(members),
                                             HDAgent.is_active.isnot(False)).first():
            reason = (f"No one in {name} is an active Help Desk agent: add them as agents "
                      "(Agents & access), or pick another team.")
        else:
            reason = (f"No agent in {name} can take tickets: give someone the Help Desk agent role "
                      "(view and edit tickets) in Administration → Roles.")
    out = {"team": team.name, "eligible": [{"email": e, "name": names.get(e) or e} for e in emails],
           "reason": reason}
    if reason:  # r13: the note links straight to the fix, filtered to this team
        out["fix"] = {"href": f"/helpdesk/agents?team={team.id}", "label": f"Add an agent to {team.name}"}
    return out


def auto_close_days(db: Session, tid: int) -> Optional[int]:
    from .tickets import _settings
    st = _settings(db, tid)
    return int(st.auto_close_after_days or 0) if st is not None and st.auto_close_tickets else None


def from_alert(db: Session, tid: int, t) -> bool:
    try:
        from ..itsm_integrations.models import ItsmAlertLink
        return db.query(ItsmAlertLink.id).filter(ItsmAlertLink.tenant_id == tid,
                                                 ItsmAlertLink.ticket_id == t.id).first() is not None
    except Exception:  # noqa: BLE001 - the alert module's table may not exist on a tenant DB yet
        db.rollback()
        return False
