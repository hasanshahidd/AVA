"""What the caller may view. Mirrors auth_router.require_tenant_permission (primary contact and the
Administrator role see everything) but answers yes/no instead of raising, so one search request can
skip the modules a user may not open. `module:resource:*` matches any action on that resource — the
same wildcard the sidebar uses to decide whether a module is shown.
"""
from __future__ import annotations

from typing import Optional, Set

from sqlalchemy.orm import Session


# An entity whose product area is switched off for the install (feature_flags.py): nobody, admins included.
FEATURE_OFF = "feature:off:none"


class Grants:
    def __init__(self, everything: bool, names: Set[str]):
        self.everything, self.names = everything, names

    def can(self, permission: Optional[str]) -> bool:
        if permission == FEATURE_OFF:
            return False
        if permission is None or self.everything:
            return True
        if permission.endswith(":*"):
            return any(n.startswith(permission[:-1]) for n in self.names)
        return permission in self.names


def load_grants(db: Session, user) -> Grants:
    from grc.models import Permission, Role, RolePermission, Tenant, UserRole

    tenant = db.query(Tenant).first()
    email = (getattr(user, "email", None) or "").lower()
    if tenant and tenant.primary_contact_email and email and tenant.primary_contact_email.lower() == email:
        return Grants(True, set())
    role_ids = [r for (r,) in db.query(UserRole.role_id).filter(UserRole.user_id == user.id).all()]
    if not role_ids:
        return Grants(False, set())
    if db.query(Role.id).filter(Role.id.in_(role_ids), Role.name == "Administrator").first():
        return Grants(True, set())
    names = {n for (n,) in db.query(Permission.name).join(RolePermission, RolePermission.permission_id == Permission.id)
             .filter(RolePermission.role_id.in_(role_ids)).all()}
    return Grants(False, names)
