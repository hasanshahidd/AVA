"""Skills-based routing (night-e).

Agents hold skill tags with a proficiency 1-3 (grc_hd_agent_skill); incident
categories, ticket types, business services and request items list the skills a
ticket carrying them needs (grc_hd_skill_requirement). When HD Settings
assignment_strategy is "skills", assignment.auto_assign picks the least-loaded
team member who has every required skill at the required level, and falls back to
round robin (with a timeline note saying why) when nobody qualifies or the ticket
needs no skill.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...models import (
    GRCUser, HDAgent, HDAgentSkill, HDBusinessService, HDIncidentCategory, HDRequestItem,
    HDSkillRequirement, HDTicketType, get_db,
)
from ...routers.auth_router import require_auth
from .audit import hd_audit
from .common import require_masterdata_view, require_settings_manage, require_settings_view, tenant_id

# target kind -> (model, the HDTicket column that carries it)
KINDS = {
    "incident_category": (HDIncidentCategory, "incident_category_id"),
    "ticket_type": (HDTicketType, "ticket_type_id"),
    "business_service": (HDBusinessService, "business_service_id"),
    "request_item": (HDRequestItem, "request_item_id"),
}
MAX_SKILLS = 30


def norm(skill: str) -> str:
    return re.sub(r"\s+", " ", (skill or "").strip().lower())


def label(need: Dict[str, int]) -> str:
    return ", ".join(f"{s} ({lvl}+)" if lvl > 1 else s for s, lvl in sorted(need.items()))


# ─── routing ─────────────────────────────────────────────────────────────────
def required_for_ticket(db: Session, t) -> Dict[str, int]:
    """{skill: min proficiency} the ticket needs, merged over its category (and the
    category's parents), type, business service and request item; the strictest wins."""
    targets = []
    for kind, (_m, col) in KINDS.items():
        tid_ = getattr(t, col, None)
        if tid_:
            targets.append((kind, tid_))
    cat_id = getattr(t, "incident_category_id", None)
    for _ in range(3):  # category tree is at most category -> subcategory -> item
        parent = (db.query(HDIncidentCategory.parent_id)
                  .filter(HDIncidentCategory.id == cat_id, HDIncidentCategory.tenant_id == t.tenant_id).scalar()
                  if cat_id else None)
        if not parent:
            break
        targets.append(("incident_category", parent))
        cat_id = parent
    need: Dict[str, int] = {}
    for kind, target_id in targets:
        for r in (db.query(HDSkillRequirement)
                  .filter(HDSkillRequirement.tenant_id == t.tenant_id, HDSkillRequirement.target_kind == kind,
                          HDSkillRequirement.target_id == target_id).all()):
            need[r.skill] = max(need.get(r.skill, 0), r.min_proficiency or 1)
    return need


def qualified(db: Session, tid: int, members: List[str], need: Dict[str, int]) -> List[str]:
    """Members (order kept) holding every needed skill at >= the needed level."""
    have: Dict[str, Dict[str, int]] = {}
    for r in (db.query(HDAgentSkill)
              .filter(HDAgentSkill.tenant_id == tid, HDAgentSkill.agent_user.in_(members),
                      HDAgentSkill.skill.in_(list(need))).all()):
        have.setdefault(r.agent_user, {})[r.skill] = r.proficiency or 1
    return [m for m in members if all(have.get(m, {}).get(s, 0) >= lvl for s, lvl in need.items())]


# ─── API ─────────────────────────────────────────────────────────────────────
class SkillIn(BaseModel):
    skill: str = Field(..., min_length=1, max_length=40)
    level: int = Field(1, ge=1, le=3)


class SkillsBody(BaseModel):
    skills: List[SkillIn] = Field(default_factory=list, max_length=MAX_SKILLS)


def _clean(items: List[SkillIn]) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for i in items:
        s = norm(i.skill)
        if not s:
            raise HTTPException(status_code=400, detail="A skill name can't be blank.")
        out[s] = max(out.get(s, 0), i.level)
    return out


def _as_list(rows, attr: str) -> List[dict]:
    return sorted(({"skill": r.skill, "level": getattr(r, attr) or 1} for r in rows), key=lambda x: x["skill"])


def agent_skills(db: Session, tid: int) -> dict:
    by_agent: Dict[str, List[dict]] = {}
    for r in db.query(HDAgentSkill).filter(HDAgentSkill.tenant_id == tid).order_by(HDAgentSkill.skill).all():
        by_agent.setdefault(r.agent_user, []).append({"skill": r.skill, "level": r.proficiency or 1})
    known = {s for (s,) in db.query(HDAgentSkill.skill).filter(HDAgentSkill.tenant_id == tid).distinct()}
    known |= {s for (s,) in db.query(HDSkillRequirement.skill).filter(HDSkillRequirement.tenant_id == tid).distinct()}
    return {"agents": by_agent, "known": sorted(known)}


def set_agent_skills(db: Session, tid: int, user: str, items: List[SkillIn], actor: Optional[str]) -> dict:
    agent = db.query(HDAgent).filter(HDAgent.tenant_id == tid, HDAgent.user == user).first()
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found")
    want = _clean(items)
    q = db.query(HDAgentSkill).filter(HDAgentSkill.tenant_id == tid, HDAgentSkill.agent_user == agent.user)
    before = _as_list(q.all(), "proficiency")
    q.delete(synchronize_session=False)
    db.add_all(HDAgentSkill(tenant_id=tid, agent_user=agent.user, skill=s, proficiency=lvl) for s, lvl in want.items())
    after = [{"skill": s, "level": lvl} for s, lvl in sorted(want.items())]
    hd_audit(db, tenant_id=tid, actor_email=actor, action="agent.skills", entity="agent", entity_id=agent.id,
             before={"skills": before}, after={"skills": after})
    db.commit()
    return {"ok": True, "skills": after}


def _target_rows(db: Session, tid: int) -> List[dict]:
    """Every target an admin can put a requirement on (categories down to subcategory:
    an item inherits its parents' requirements)."""
    out: List[dict] = []
    cats = (db.query(HDIncidentCategory)
            .filter(HDIncidentCategory.tenant_id == tid, HDIncidentCategory.level.in_(("category", "subcategory")))
            .all())
    names = {c.id: c.name for c in cats}
    for c in sorted(cats, key=lambda c: (names.get(c.parent_id) or c.name, c.parent_id is not None, c.name)):
        out.append({"kind": "incident_category", "id": c.id,
                    "name": f"{names[c.parent_id]} / {c.name}" if c.parent_id in names else c.name,
                    "enabled": c.enabled is not False})
    for kind in ("ticket_type", "business_service", "request_item"):
        model = KINDS[kind][0]
        for r in db.query(model).filter(model.tenant_id == tid).order_by(model.name).all():
            enabled = (not r.disabled) if kind == "ticket_type" else r.enabled is not False
            out.append({"kind": kind, "id": r.id, "name": r.name or f"#{r.id}", "enabled": enabled})
    return out


def requirements(db: Session, tid: int) -> dict:
    by_target: Dict[tuple, List[dict]] = {}
    for r in (db.query(HDSkillRequirement).filter(HDSkillRequirement.tenant_id == tid)
              .order_by(HDSkillRequirement.skill).all()):
        by_target.setdefault((r.target_kind, r.target_id), []).append({"skill": r.skill, "level": r.min_proficiency or 1})
    return {"targets": [{**t, "skills": by_target.get((t["kind"], t["id"]), [])} for t in _target_rows(db, tid)]}


def set_requirements(db: Session, tid: int, kind: str, target_id: int, items: List[SkillIn],
                     actor: Optional[str]) -> dict:
    if kind not in KINDS:
        raise HTTPException(status_code=400, detail="Unknown target kind")
    model = KINDS[kind][0]
    if not db.query(model.id).filter(model.id == target_id, model.tenant_id == tid).first():
        raise HTTPException(status_code=404, detail="Not found")
    want = _clean(items)
    q = db.query(HDSkillRequirement).filter(HDSkillRequirement.tenant_id == tid, HDSkillRequirement.target_kind == kind,
                                            HDSkillRequirement.target_id == target_id)
    before = _as_list(q.all(), "min_proficiency")
    q.delete(synchronize_session=False)
    db.add_all(HDSkillRequirement(tenant_id=tid, target_kind=kind, target_id=target_id, skill=s, min_proficiency=lvl)
               for s, lvl in want.items())
    after = [{"skill": s, "level": lvl} for s, lvl in sorted(want.items())]
    hd_audit(db, tenant_id=tid, actor_email=actor, action="skill_requirement.set", entity=kind,
             entity_id=target_id, before={"skills": before}, after={"skills": after})
    db.commit()
    return {"ok": True, "skills": after}


router = APIRouter(prefix="/helpdesk", tags=["Help Desk skills routing (native)"])


@router.get("/skills")
def r_agent_skills(db: Session = Depends(get_db), _: bool = Depends(require_masterdata_view)):
    return agent_skills(db, tenant_id(db))


@router.put("/agents/{user}/skills")
def r_set_agent_skills(user: str, body: SkillsBody, db: Session = Depends(get_db),
                       current_user: GRCUser = Depends(require_auth), _: bool = Depends(require_settings_manage)):
    return set_agent_skills(db, tenant_id(db), user, body.skills, current_user.email)


@router.get("/admin/skill-requirements")
def r_requirements(db: Session = Depends(get_db), _: bool = Depends(require_settings_view)):
    return requirements(db, tenant_id(db))


@router.put("/admin/skill-requirements/{kind}/{target_id}")
def r_set_requirements(kind: str, target_id: int, body: SkillsBody, db: Session = Depends(get_db),
                       current_user: GRCUser = Depends(require_auth), _: bool = Depends(require_settings_manage)):
    return set_requirements(db, tenant_id(db), kind, target_id, body.skills, current_user.email)
