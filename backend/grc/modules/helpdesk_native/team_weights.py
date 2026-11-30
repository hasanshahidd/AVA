"""Weighted auto-assignment shares (r3-assign).

PUT /helpdesk/teams/{team_id}/weights sets each member's weight (grc_team_members.weight, 1-100,
default 1) used by the "Weighted" auto-assignment strategy (assignment._weighted): a member with
weight 3 gets three tickets for every one a weight-1 member gets. Edited on Help Desk -> Teams.
Membership itself stays in Administration -> Teams; this only sets the share.
"""
from __future__ import annotations

from typing import List

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...models import GRCUser, Team, TeamMember, get_db
from ...routers.auth_router import require_auth
from .assignment import MAX_WEIGHT
from .audit import hd_audit
from .common import require_settings_manage, tenant_id

router = APIRouter(prefix="/helpdesk", tags=["Help Desk (native)"])


class MemberWeight(BaseModel):
    user_id: int
    weight: int = Field(..., ge=1, le=MAX_WEIGHT)


class WeightsBody(BaseModel):
    weights: List[MemberWeight] = Field(..., min_length=1, max_length=500)


def set_weights(db: Session, tid: int, team_id: int, weights: List[MemberWeight], actor) -> dict:
    team = db.query(Team).filter(Team.id == team_id, Team.tenant_id == tid).first()
    if team is None:
        raise HTTPException(status_code=404, detail="Team not found")
    rows = {m.user_id: m for m in db.query(TeamMember).filter(TeamMember.team_id == team.id).all()}
    unknown = [w.user_id for w in weights if w.user_id not in rows]
    if unknown:
        raise HTTPException(status_code=400, detail=f"Not a member of {team.name}: user {unknown[0]}")
    before, after = {}, {}
    for w in weights:
        m = rows[w.user_id]
        if (m.weight or 1) != w.weight:
            before[str(w.user_id)], after[str(w.user_id)] = m.weight or 1, w.weight
            m.weight = w.weight
    if after:
        hd_audit(db, tenant_id=tid, actor_email=actor, action="team.weights", entity="team",
                 entity_id=team.id, before=before, after=after)
    db.commit()
    return {"ok": True, "changed": len(after)}


@router.put("/teams/{team_id}/weights")
def put_weights(team_id: int, body: WeightsBody, db: Session = Depends(get_db),
                user: GRCUser = Depends(require_auth), _: bool = Depends(require_settings_manage)):
    return set_weights(db, tenant_id(db), team_id, body.weights, user.email)
