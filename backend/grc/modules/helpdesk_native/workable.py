"""Who can actually work Help Desk tickets (RFP row 43, r5-ops).

An HD agent row alone is not enough: auto-assignment gave an L2 ticket to a user whose role
could not even open the ticket queue. A person can work tickets when their sign-in is active
and their roles grant BOTH helpdesk:tickets:view and helpdesk:tickets:edit, or they bypass
RBAC the way require_tenant_permission does (the Administrator role, the tenant's primary
contact). Auto-assignment (assignment._members), the assign checks in tickets.py and the
assignee pickers (people.list_agents "can_work") all use this one function.
"""
from __future__ import annotations

from typing import Iterable, Set

from sqlalchemy import func
from sqlalchemy.orm import Session

from ...models import GRCUser, Permission, Role, RolePermission, Tenant, UserRole

WORK_PERMS = frozenset({"helpdesk:tickets:view", "helpdesk:tickets:edit"})
ADMIN_ROLE = "Administrator"


def workable(db: Session, emails: Iterable[str]) -> Set[str]:
    """The subset of `emails` (returned as given) that can view and edit tickets."""
    wanted = {e.strip().lower(): e for e in emails if e and e.strip()}
    if not wanted:
        return set()
    users = {uid: (email or "").lower() for uid, email, active in
             db.query(GRCUser.id, GRCUser.email, GRCUser.is_active)
             .filter(func.lower(GRCUser.email).in_(list(wanted))).all()
             if active is not False}
    tenant = db.query(Tenant.primary_contact_email).first()
    primary = ((tenant[0] if tenant else None) or "").strip().lower()
    ok = {e for e in users.values() if primary and e == primary}
    links = db.query(UserRole.user_id, UserRole.role_id).filter(UserRole.user_id.in_(list(users))).all() if users else []
    role_ids = {r for _, r in links}
    admin = {r for (r,) in db.query(Role.id).filter(Role.id.in_(role_ids), Role.name == ADMIN_ROLE)} if role_ids else set()
    granted: dict = {}
    if role_ids:
        for rid, name in (db.query(RolePermission.role_id, Permission.name)
                          .join(Permission, Permission.id == RolePermission.permission_id)
                          .filter(RolePermission.role_id.in_(role_ids), Permission.name.in_(WORK_PERMS))):
            granted.setdefault(rid, set()).add(name)
    per_user: dict = {}
    for uid, rid in links:
        if rid in admin:
            ok.add(users[uid])
        per_user.setdefault(uid, set()).update(granted.get(rid, ()))
    ok |= {users[uid] for uid, names in per_user.items() if WORK_PERMS <= names}
    return {orig for low, orig in wanted.items() if low in ok}


def can_work(db: Session, email: str) -> bool:
    return bool(email) and email in workable(db, [email])
