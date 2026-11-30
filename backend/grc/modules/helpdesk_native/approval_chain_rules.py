"""Server-side checks for approval chains (Service Desk Admin -> Approval chains).

A chain is only saved when every role exists in Governance -> Roles, every named
approver is an active user, and every stage has at least one approver and a quorum
it can reach. An ENABLED chain must also be satisfiable end to end: each stage
needs `quorum` different people (one vote per person per approval, so a person
can't sign two stages), checked with a small bipartite matching.
"""
from __future__ import annotations

from typing import Dict, List, Sequence, Set

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from ...models import GRCUser, HDRoleMap, Role, UserRole


def role_options(db: Session, tid: int) -> List[dict]:
    rows = db.query(HDRoleMap).filter(HDRoleMap.tenant_id == tid).order_by(HDRoleMap.name).all()
    return [{"code": r.code, "name": r.name, "holders": len(role_holders(db, tid, r.code))} for r in rows]


def user_options(db: Session) -> List[dict]:
    rows = (db.query(GRCUser).filter(GRCUser.is_active.is_(True))
            .order_by(GRCUser.display_name.asc(), GRCUser.email.asc()).all())
    return [{"email": u.email.lower(), "name": u.display_name or u.username or u.email} for u in rows if u.email]


def role_holders(db: Session, tid: int, code: str) -> Set[str]:
    """Active users whose AVA role is the preset this ROLE-* code maps to."""
    preset = (db.query(HDRoleMap.rbac_preset)
              .filter(HDRoleMap.tenant_id == tid, HDRoleMap.code == code).scalar())
    if not preset:
        return set()
    return {e.lower() for (e,) in db.query(GRCUser.email)
            .join(UserRole, UserRole.user_id == GRCUser.id)
            .join(Role, Role.id == UserRole.role_id)
            .filter(UserRole.tenant_id == tid, Role.name == preset, GRCUser.is_active.is_(True)).all() if e}


def can_staff(pools: Sequence[Set[str]], quorums: Sequence[int]) -> bool:
    """True when every stage i can get quorums[i] DIFFERENT people from pools[i],
    nobody used twice across stages (Kuhn's augmenting-path matching)."""
    slots = [i for i, q in enumerate(quorums) for _ in range(q)]
    owner: Dict[str, int] = {}

    def place(slot: int, seen: Set[str]) -> bool:
        for person in pools[slots[slot]]:
            if person in seen:
                continue
            seen.add(person)
            if person not in owner or place(owner[person], seen):
                owner[person] = slot
                return True
        return False

    return all(place(s, set()) for s in range(len(slots)))


def _fail(msg: str) -> None:
    raise HTTPException(status_code=422, detail=msg)


def validate(db: Session, tid: int, stages: List[dict], enabled: bool) -> None:
    """Raise a 422 with a plain-language reason when the chain is not usable."""
    names = {r.code: r.name for r in db.query(HDRoleMap).filter(HDRoleMap.tenant_id == tid).all()}
    wanted = {u for st in stages for u in st["users"]}
    active = {e.lower() for (e,) in db.query(GRCUser.email)
              .filter(func.lower(GRCUser.email).in_(wanted), GRCUser.is_active.is_(True)).all() if e} if wanted else set()
    pools: List[Set[str]] = []
    for n, st in enumerate(stages, 1):
        unknown = [r for r in st["role_codes"] if r not in names]
        if unknown:
            _fail(f"Stage {n}: {', '.join(unknown)} is not a role in Governance → Roles. Pick roles from the list.")
        missing = [u for u in st["users"] if u not in active]
        if missing:
            _fail(f"Stage {n}: {', '.join(missing)} is not an active user. Pick approvers from the list.")
        people = set(st["users"])
        for code in st["role_codes"]:
            people |= role_holders(db, tid, code)
        # an unmapped role still counts as one approver slot for a draft (admin may map it later)
        slots = len(st["users"]) + sum(max(1, len(role_holders(db, tid, c))) for c in st["role_codes"])
        if st["quorum"] > slots:
            _fail(f"Stage {n} needs {st['quorum']} approvals but has only {slots} approver"
                  f"{'' if slots == 1 else 's'}. Lower the quorum or add approvers.")
        pools.append(people)
    if not enabled:
        return
    for n, (st, people) in enumerate(zip(stages, pools), 1):
        if len(people) < st["quorum"]:
            empty = [names[c] for c in st["role_codes"] if not role_holders(db, tid, c)]
            why = (f" {', '.join(empty)} {'has' if len(empty) == 1 else 'have'} no users mapped in Governance → Roles."
                   if empty else "")
            _fail(f"This chain can't be enabled: stage {n} needs {st['quorum']} approvals but only "
                  f"{len(people)} {'person' if len(people) == 1 else 'people'} can approve it.{why} "
                  "Save it disabled, or add approvers.")
    if not can_staff(pools, [st["quorum"] for st in stages]):
        _fail("This chain can't be enabled: the same people are needed in more than one stage, and a person can "
              "only approve one stage of a request. Add different approvers to the later stages, or lower a quorum.")
