"""Agents & access as ONE list (r13, owner): one row per person with their Help Desk access levels, their
Administration teams, their agent record, and WHY they can't take tickets yet, so every fix is one click.

  * GET    /helpdesk/people                  every active user + every agent row (seeded ones included)
  * POST   /helpdesk/people/orphan-agent/remove  remove an agent row whose email is not a user in this workspace
                                             (asked for in the UI first; never automatic)

Reasons (``blockers``), in the order a fix makes sense:
  not_a_user        the agent's email is no sign-in here (an old seeded/demo agent)
  deactivated       the sign-in exists but is switched off
  no_agent          no agent record: "Give agent access" grants the Agent level (creates it)
  inactive          the agent record is switched off
  no_ticket_access  their roles can't open and edit tickets (workable.py)
  no_team           in no Administration team, so routing never reaches them
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from ...models import GRCUser, HDAgent, Team, get_db
from .common import require_settings_manage, require_settings_view, tenant_id

router = APIRouter(prefix="/helpdesk", tags=["Help Desk people"])


def blockers(*, is_user: bool, user_active: bool, agent: Optional[HDAgent], can_work: bool, teams: list) -> list:
    """Why this person can't take tickets (empty = they can). Pure."""
    if not is_user:
        return ["not_a_user"]
    if not user_active:
        return ["deactivated"]
    out = []
    if agent is None:
        out.append("no_agent")
    elif not agent.is_active:
        out.append("inactive")
    if not can_work:
        out.append("no_ticket_access")
    if not teams:
        out.append("no_team")
    return out


def list_people(db: Session, tid: int) -> dict:
    from .people import list_hd_roles  # lazy: people imports this module's siblings
    from .workable import workable
    access = {u["email"].lower(): u for u in list_hd_roles(db, tid)["users"] if u.get("email")}
    agents = {(a.user or "").lower(): a for a in db.query(HDAgent).filter(HDAgent.tenant_id == tid).all() if a.user}
    known = {(e or "").lower(): bool(active) for e, active in
             db.query(GRCUser.email, GRCUser.is_active).filter(func.lower(GRCUser.email).in_(list(agents))).all()} \
        if agents else {}
    teams_by_email: dict = {}
    team_list = []
    for t in db.query(Team).filter(Team.tenant_id == tid).order_by(Team.name.asc()).all():
        team_list.append({"id": t.id, "name": t.name, "active": bool(t.is_active)})
        for m in t.members:
            e = (m.user.email or "").lower() if m.user else ""
            if e:
                # member_id: the Administration -> Teams membership row, so Agents & access removes the same one
                teams_by_email.setdefault(e, []).append({"id": t.id, "name": t.name, "member_id": m.id})
    emails = sorted(set(access) | set(agents))
    able = {e.lower() for e in workable(db, emails)}
    rows = []
    for e in emails:
        u, a = access.get(e), agents.get(e)
        is_user = u is not None or e in known
        teams = teams_by_email.get(e, [])
        rows.append({
            "email": u["email"] if u else a.user,
            "user_id": u["id"] if u else None,
            "name": (u["display_name"] if u else None) or (a.agent_name if a else None) or e,
            "roles": u["roles"] if u else [],
            "platform_admin": bool(u and u["platform_admin"]),
            "is_user": is_user,
            "agent": None if a is None else {"name": a.user, "is_active": bool(a.is_active),
                                             "availability": a.availability or ("Active" if a.is_active else "Unavailable")},
            "teams": teams,
            "can_work": e in able,
            "blockers": blockers(is_user=is_user, user_active=u is not None or known.get(e, False),
                                 agent=a, can_work=e in able, teams=teams),
        })
    rows.sort(key=lambda r: (r["name"] or "").lower())
    return {"people": rows, "teams": team_list}


def remove_orphan_agent(db: Session, tid: int, email: str) -> dict:
    """Delete an agent row only when its email is no user here; real people are never removed this way."""
    e = (email or "").strip().lower()
    row = (db.query(HDAgent).filter(HDAgent.tenant_id == tid, func.lower(HDAgent.user) == e).first()) if e else None
    if row is None:
        raise HTTPException(status_code=404, detail="That agent is not in the list any more.")
    if db.query(GRCUser.id).filter(func.lower(GRCUser.email) == e).first():
        raise HTTPException(status_code=409, detail="This person is a user in this workspace. Switch their Agent access off instead.")
    db.delete(row)
    db.commit()
    return {"ok": True}


class OrphanBody(BaseModel):
    email: str = Field(..., min_length=3, max_length=255)


@router.get("/people")
def r_people(db: Session = Depends(get_db), _: bool = Depends(require_settings_view)):
    return list_people(db, tenant_id(db))


@router.post("/people/orphan-agent/remove")
def r_remove_orphan(body: OrphanBody, db: Session = Depends(get_db), _: bool = Depends(require_settings_manage)):
    return remove_orphan_agent(db, tenant_id(db), body.email)
