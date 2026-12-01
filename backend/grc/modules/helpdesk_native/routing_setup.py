"""Routing setup checklist (r5-ops): what is still missing before tickets route and escalate.

Out of the box the seeded departments have no default team, so a department-only ticket lands
with no team and no assignee, and nothing escalates until support groups exist. Teams are never
invented here: this only reports each gap with the screen that fixes it.

  departments    enabled departments without a default team (their tickets arrive unrouted)
  support_groups no support groups, an unmapped group, or an L1 group missing its L2/L3 tier
  agent_statuses no enabled agent status (agents can't be added without one)
  team_members   active teams with no members (auto-assignment finds nobody)
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ...models import HDAgentStatus, HDDepartment, HDSupportGroupMap, Team, TeamMember, get_db
from .common import require_settings_view, tenant_id
from .escalation import _TIER_RE, next_tier_code

router = APIRouter(prefix="/helpdesk", tags=["Help Desk (native)"])

MAX_LISTED = 12  # names shown per item; the rest are counted


def _item(key: str, title: str, missing: list, ok_text: str, gap_text: str, link: str, cta: str) -> dict:
    return {"key": key, "title": title, "ok": not missing, "detail": ok_text if not missing else gap_text,
            "missing": missing[:MAX_LISTED], "more": max(0, len(missing) - MAX_LISTED), "link": link, "cta": cta}


def _tier_gaps(groups: list) -> list:
    codes = {g.code.upper() for g in groups}
    gaps = [f"{g.name} is not mapped to a team" for g in groups if not g.team_id]
    l1 = [g for g in groups if (m := _TIER_RE.match(g.code or "")) and m.group(3) == "1"]
    if groups and not l1:
        gaps.append("No L1 group: give the first-line group a code ending in L1, e.g. GRP-NET-L1")
    for g in l1:
        for level in (2, 3):
            nxt = next_tier_code(g.code, level)
            if nxt and nxt.upper() not in codes:
                gaps.append(f"{g.name} has no L{level} group ({nxt})")
    return gaps


def checklist(db: Session, tid: int) -> dict:
    depts = (db.query(HDDepartment.name)
             .filter(HDDepartment.tenant_id == tid, HDDepartment.enabled.isnot(False),
                     HDDepartment.default_team_id.is_(None))
             .order_by(HDDepartment.name).all())
    groups = db.query(HDSupportGroupMap).filter(HDSupportGroupMap.tenant_id == tid).order_by(HDSupportGroupMap.code).all()
    statuses = (db.query(HDAgentStatus.id)
                .filter(HDAgentStatus.tenant_id == tid, HDAgentStatus.enabled.isnot(False)).first())
    staffed = {t for (t,) in db.query(TeamMember.team_id).distinct()}
    empty = [n for i, n in db.query(Team.id, Team.name).filter(Team.tenant_id == tid, Team.is_active.isnot(False))
             .order_by(Team.name).all() if i not in staffed]
    items = [
        _item("departments", "Every department has a default team", [n for (n,) in depts],
              "Tickets raised for a department go to its team and are auto-assigned.",
              "Tickets for these departments arrive with no team and no assignee:",
              "/helpdesk/settings/people?tab=departments", "Set default teams"),
        _item("support_groups", "Support groups L1 → L2 → L3", ["No support groups yet"] if not groups else _tier_gaps(groups),
              "A ticket that misses its SLA moves to the next tier's team.",
              "SLA breaches can't escalate to a next tier until this is fixed:",
              "/helpdesk/settings/people?tab=support-groups", "Set up support groups"),
        _item("agent_statuses", "At least one agent status", [] if statuses else ["No enabled agent status"],
              "Agents can be added and show their availability.",
              "New agents can't be added until an agent status exists:",
              "/helpdesk/settings/people?tab=agent-statuses", "Add an agent status"),
        _item("team_members", "Every team has members", empty,
              "Auto-assignment has someone to pick in every team.",
              "Tickets routed to these teams wait unassigned:",
              "/admin/teams", "Add team members"),
    ]
    return {"ready": all(i["ok"] for i in items), "items": items}


@router.get("/routing-setup")
def routing_setup(db: Session = Depends(get_db), _: bool = Depends(require_settings_view)):
    return checklist(db, tenant_id(db))
