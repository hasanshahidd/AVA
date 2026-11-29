"""Assignment engine — native port of the core Assignment Rule selection.

Converts logic spec §2 (Assignment). Frappe delegates round-robin / load-balancing
to its core `Assignment Rule` engine + the `_assign` JSON column; HD Team only
*provisions* the rule (`hd_team.py:create_assignment_rule`) and does cleanup
(`hd_ticket.py:remove_assignment_if_not_in_team`). This module reimplements the
core engine's *selection*, which §2.2 summarises as three strategies, and the
cleanup.

Model reality (see docs/HELPDESK_NATIVE_MODEL_MAP.md): the core `Assignment Rule`
doctype was NOT converted — `HDTeam.assignment_rule` is just a String holding the
Frappe rule name. So the native model carries **no** strategy field, **no** per-member
`weight`, and **no** `last_user` pointer. Consequences, handled here:
  * strategy defaults to "Round Robin" (Frappe's Assignment Rule default); see
    `_select` — a future `HDTeam.assignment_strategy` column would be honoured
    automatically but is not required.
  * round-robin's "last assigned user" state is reconstructed from the durable
    ticket store (the newest already-assigned ticket in the team) instead of a
    `last_user` column — DB-backed + tenant-scoped.
  * weighted distribution reads each member's share from grc_team_members.weight
    (r3-assign; default 1, set on Help Desk -> Teams) and balances the team's recent
    assignments in proportion to it.

The ticket core already persists the single current assignee on
`HDTicket.assigned_agent` (manual assign, §A15); this module adds the automatic
selection. Never raises for empty input.
"""
from __future__ import annotations

import logging
from collections import Counter
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from ...models import GRCUser, HDAgent, HDSettings, HDTicket, HDTicketActivity, Team, TeamMember

logger = logging.getLogger(__name__)

# status_category "Open" is what remove_assignment_if_not_in_team gates on
# (hd_ticket.py:431 — `self.status_category == "Open"`).
OPEN_CATEGORY = "Open"


# ─── helpers ─────────────────────────────────────────────────────────────────
def _members(db: Session, tid: int, team) -> list:
    """The team's assignable member logins, in membership order, deduped.

    SOURCE CHANGE (teams unification): members now come from the AVA Administration
    team (grc_teams → Team.members, each a GRCUser), not the retired HDTeamMember
    list. The login we rotate over is the member's GRCUser.email — the same value
    HDAgent.user holds. Restricted to members who are HD agents of this tenant, so
    a non-agent team member is never auto-assigned a ticket. The selection BEHAVIOUR
    (round-robin / load-balance over this ordered list) is unchanged.
    """
    seen: set = set()
    emails: list = []
    for m in team.members:  # TeamMember rows (grc_team_members)
        email = m.user.email if m.user else None
        if email and email not in seen:
            seen.add(email)
            emails.append(email)
    if not emails:
        return []
    agents = {
        r[0] for r in db.query(HDAgent.user)
        .filter(HDAgent.tenant_id == tid, HDAgent.user.in_(emails),
                HDAgent.is_active.isnot(False))  # inactive agents are never auto-assigned
        .all()
    }
    from .workable import workable  # r5-ops: an agent whose role can't view/edit tickets never gets one
    able = workable(db, [e for e in emails if e in agents])
    return [e for e in emails if e in able]


def _next_in_cycle(members: list, last):
    """Round-robin core: the user after `last` in order, wrapping; start at the
    first user when there is no prior / an unknown last user."""
    if last in members:
        return members[(members.index(last) + 1) % len(members)]
    return members[0]


# ─── selection strategies (spec §2.2) ────────────────────────────────────────
def _round_robin(db: Session, ticket, team, members: list):
    """Cycle through `users` in order, tracking the last-assigned user so each new
    matching doc goes to the next user (wraps around).

    Frappe tracks "last_user" on the Assignment Rule; the native model has no such
    column, so the pointer is reconstructed from the durable ticket store: the
    assignee of the most-recently-assigned ticket in THIS team = the last user.
    # ponytail: id-desc proxy for last_user — a manual assign in the team also
    # moves the pointer; add an HDTeam.last_assigned_agent column if exact
    # rule-only rotation is ever required.
    """
    last = (
        db.query(HDTicket.assigned_agent)
        .filter(
            HDTicket.tenant_id == ticket.tenant_id,
            HDTicket.agent_group_id == team.id,
            HDTicket.assigned_agent.isnot(None),
            HDTicket.id != ticket.id,
        )
        .order_by(HDTicket.id.desc())
        .first()
    )
    return _next_in_cycle(members, last[0] if last else None)


def _load_balanced(db: Session, ticket, team, members: list):
    """Pick the user with the fewest currently-open assignments (open ToDo rows)
    for the rule's document type. Native equivalent: fewest open-category tickets
    assigned to the member, tenant-scoped (matching the core per-user, per-doctype
    count). Tie-break by member order."""
    rows = (
        db.query(HDTicket.assigned_agent, func.count(HDTicket.id))
        .filter(
            HDTicket.tenant_id == ticket.tenant_id,
            HDTicket.assigned_agent.in_(members),
            HDTicket.status_category == OPEN_CATEGORY,
        )
        .group_by(HDTicket.assigned_agent)
        .all()
    )
    counts = {agent: n for agent, n in rows}
    return min(members, key=lambda m: (counts.get(m, 0), members.index(m)))


WEIGHT_WINDOW = 100  # the team's most recent assigned tickets the shares are balanced over
MAX_WEIGHT = 100


def member_weights(db: Session, team, members: list) -> dict:
    """{login: weight >= 1} from grc_team_members.weight (missing / null = 1). A tenant
    DB the boot heal hasn't reached yet (no column) gets equal weights, never an error."""
    try:
        with db.begin_nested():
            rows = (db.query(GRCUser.email, TeamMember.weight)
                    .join(TeamMember, TeamMember.user_id == GRCUser.id)
                    .filter(TeamMember.team_id == team.id).all())
    except Exception:  # noqa: BLE001
        logger.warning("helpdesk weighted assignment: weights unreadable, using 1", exc_info=True)
        rows = []
    got = {e: max(1, int(w or 1)) for e, w in rows if e}
    return {m: got.get(m, 1) for m in members}


def pick_weighted(members: list, weights: dict, counts: dict):
    """The member whose share after one more ticket is lowest for their weight:
    min((count + 1) / weight), ties by member order. Weights 3:1 -> a,a,a,b,a,a,a,b."""
    return min(members, key=lambda m: ((counts.get(m, 0) + 1) / weights.get(m, 1), members.index(m)))


def _weighted(db: Session, ticket, team, members: list):
    """Distribute across the members proportional to their weight, over the team's
    last WEIGHT_WINDOW assigned tickets (a sliding window, so a member who joins late
    catches up within a window instead of taking every ticket for weeks)."""
    recent = (db.query(HDTicket.assigned_agent)
              .filter(HDTicket.tenant_id == ticket.tenant_id, HDTicket.agent_group_id == team.id,
                      HDTicket.assigned_agent.in_(members), HDTicket.id != ticket.id)
              .order_by(HDTicket.id.desc()).limit(WEIGHT_WINDOW).all())
    return pick_weighted(members, member_weights(db, team, members), Counter(a for (a,) in recent))


_STRATEGIES = {
    "Round Robin": _round_robin,
    "Load Balancing": _load_balanced,
    "Weighted Distribution": _weighted,
}


_SETTING_STRATEGY = {"round_robin": "Round Robin", "load_balanced": "Load Balancing", "skills": "Skills",
                     "weighted": "Weighted Distribution"}


def _skills(db: Session, ticket, team, members: list):
    """Least-loaded member holding every required skill; else round robin. Returns
    (agent, timeline note) so the ticket records why it went where it did."""
    from . import skills  # lazy: skills imports the API layer
    need = skills.required_for_ticket(db, ticket)
    if not need:
        return (_round_robin(db, ticket, team, members),
                "Skills routing: this ticket's category, type and service need no skills; used round robin")
    fit = skills.qualified(db, ticket.tenant_id, members, need)
    if fit:
        agent = _load_balanced(db, ticket, team, fit)
        return agent, f"Skills routing: assigned to {agent}, the least-loaded agent with {skills.label(need)}"
    return (_round_robin(db, ticket, team, members),
            f"Skills routing: nobody in {team.name} has {skills.label(need)}; fell back to round robin")


def _select(db: Session, ticket, team, members: list):
    """(agent, note or None). Strategy: a per-team column if one ever exists, else HD
    Settings assignment_strategy (round_robin default | load_balanced | skills | weighted)."""
    setting = (db.query(HDSettings.assignment_strategy)
               .filter(HDSettings.tenant_id == ticket.tenant_id).scalar())
    strategy = (getattr(team, "assignment_strategy", None)
                or _SETTING_STRATEGY.get(setting or "", "Round Robin"))
    if strategy == "Skills":
        return _skills(db, ticket, team, members)
    return _STRATEGIES.get(strategy, _round_robin)(db, ticket, team, members), None


# ─── entry points (called by tickets.py) ─────────────────────────────────────
def auto_assign(db: Session, ticket) -> None:
    """Pick and stamp an agent when a ticket is created/becomes Open with a team.

    §2.1 assign_condition `status == 'Open' and agent_group == '<team>'`
    (hd_team.py:create_assignment_rule): auto-assign fires only for Open-labelled
    tickets that carry a team. A disabled team's rule is disabled, so it never
    assigns (hd_team.py:on_update sets ar.disabled = team.disabled). No team / no
    members → no-op (ticket stays unassigned for manual §A15 assignment).
    """
    if ticket.agent_group_id is None:
        return
    status = ticket.status
    # Any status in the Open category ("New", "Open", "Assigned"...), not only the label "Open":
    # the ITSM processes start tickets at "New", which never auto-assigned.
    if status is None or status.category != OPEN_CATEGORY:
        return
    team = ticket.team
    if team is None or not team.is_active:  # AVA Team uses is_active (was HDTeam.disabled)
        return
    members = _members(db, ticket.tenant_id, team)
    if not members:
        return
    agent, note = _select(db, ticket, team, members)
    if agent:
        ticket.assigned_agent = agent  # agent_group (team) is kept as set
    if note and ticket.id:
        db.add(HDTicketActivity(tenant_id=ticket.tenant_id, ticket_id=ticket.id, action=note[:500]))


def route_to_team(db: Session, ticket, old_team_id, *, keep_assignee: bool = True) -> Optional[str]:
    """THE one re-assignment after a team / support-group move. Every path that changes
    a ticket's team calls it: SLA + manual escalation, escalation-rule reassign, manual and
    bulk team edits and ITSM inbound (tickets.assign), the rail / workflow set_field team
    and support-group edits (tickets.update). Mail-rule routing sets the team at create,
    where create_ticket's auto_assign runs.

    The new team picks the agent with the tenant's strategy (round robin / load balanced /
    skills / weighted) over its ACTIVE agent members. An assignee who is already an active
    member of the new team is kept unless `keep_assignee` is False (escalation: the next tier
    takes over). Nobody available -> left unassigned, an activity line says why, and the team
    lead is belled. Resolved / merged tickets keep their assignee. Caller commits.
    Returns "assigned", "waiting" or None (nothing changed)."""
    if ticket.agent_group_id is None or ticket.agent_group_id == old_team_id:
        return None
    if (ticket.status_category or "") == "Resolved" or getattr(ticket, "is_merged", False):
        return None
    team = (db.query(Team).filter(Team.id == ticket.agent_group_id, Team.tenant_id == ticket.tenant_id)
            .first())
    members = _members(db, ticket.tenant_id, team) if team is not None and team.is_active else []
    if keep_assignee and ticket.assigned_agent in members:
        return None
    previous = ticket.assigned_agent
    ticket.assigned_agent = None
    agent, note = _select(db, ticket, team, members) if members else (None, None)
    name = team.name if team is not None else f"team #{ticket.agent_group_id}"
    from . import notify  # lazy: notify imports mail, mail imports tickets
    if agent:
        ticket.assigned_agent = agent
        _note(db, ticket, f"Moved to {name}: " + (note or f"auto-assigned to {agent}"))
        # shortcut: the email goes out before the caller commits; move to an after-commit hook if a
        # rolled-back move ever mails someone.
        notify.notify_users(db, ticket.tenant_id, subject=f"Ticket #{ticket.id} assigned to you",
                            message=f"'{ticket.subject}' moved to {name} and was auto-assigned to you.",
                            emails=[agent], ticket_id=ticket.id, event="assigned")
        return "assigned"
    why = ("the team is inactive" if team is not None and not team.is_active
           else "the team has no members" if team is None or not team.members
           else "none of its members is an active agent")
    _note(db, ticket, f"Moved to {name}; waiting for an agent: {why}"
                      + (f" (was assigned to {previous})" if previous else ""))
    lead = team.lead_user_id if team is not None else None
    if lead:
        notify.notify_users(db, ticket.tenant_id, subject=f"Ticket #{ticket.id} is waiting in {name}",
                            message=f"'{ticket.subject}' moved to {name} but nobody could be auto-assigned: "
                                    f"{why}. Assign it, or add active agents to the team.",
                            user_ids=[lead], ticket_id=ticket.id, kind="warning", event="assigned")
    return "waiting"


def _note(db: Session, ticket, action: str) -> None:
    db.add(HDTicketActivity(tenant_id=ticket.tenant_id, ticket_id=ticket.id, action=action[:500]))


if __name__ == "__main__":  # pure round-robin cycle math (no DB needed)
    assert _next_in_cycle(["a", "b", "c"], "a") == "b"
    assert _next_in_cycle(["a", "b", "c"], "c") == "a"      # wrap
    assert _next_in_cycle(["a", "b", "c"], None) == "a"     # no prior
    assert _next_in_cycle(["a", "b", "c"], "x") == "a"      # unknown last (left team)
    assert _next_in_cycle(["a"], "a") == "a"                # single member
    seq, cnt = [], {}
    for _ in range(8):  # weights 3:1 -> 6 of 8 to a
        m = pick_weighted(["a", "b"], {"a": 3, "b": 1}, cnt)
        seq.append(m)
        cnt[m] = cnt.get(m, 0) + 1
    assert seq == ["a", "a", "a", "b", "a", "a", "a", "b"], seq
    print("assignment self-check ok")
