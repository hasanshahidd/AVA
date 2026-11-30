"""Test helper: give a user a role that can work Help Desk tickets (helpdesk:tickets:view + edit).

Assignment only ever picks agents whose role can open and edit tickets (helpdesk_native/workable.py),
so fixtures that create agents must also give them that role. Needs the grc_roles,
grc_permissions, grc_role_permissions and grc_user_roles tables.
"""
from grc.models import GRCUser, Permission, Role, RolePermission, UserRole

ROLE = "Help Desk Agent"
PERMS = ("helpdesk:tickets:view", "helpdesk:tickets:edit")


def ticket_role(db, tenant_id=1, name=ROLE, perms=PERMS):
    role = db.query(Role).filter(Role.name == name).first()
    if role is None:
        role = Role(name=name, tenant_id=tenant_id)
        db.add(role)
        db.flush()
        for p in perms:
            perm = db.query(Permission).filter(Permission.name == p).first()
            if perm is None:
                perm = Permission(name=p, resource=p.rsplit(":", 1)[0], action=p.rsplit(":", 1)[1])
                db.add(perm)
                db.flush()
            db.add(RolePermission(role_id=role.id, permission_id=perm.id))
        db.flush()
    return role


def grant_ticket_role(db, user_or_email, tenant_id=1):
    """Give the user (a GRCUser or an email; created if missing) the ticket-capable role."""
    user = user_or_email
    if isinstance(user_or_email, str):
        user = db.query(GRCUser).filter(GRCUser.email == user_or_email).first()
        if user is None:
            user = GRCUser(username=user_or_email, email=user_or_email)
            db.add(user)
            db.flush()
    role = ticket_role(db, tenant_id)
    if not db.query(UserRole).filter(UserRole.user_id == user.id, UserRole.role_id == role.id).first():
        db.add(UserRole(user_id=user.id, role_id=role.id, tenant_id=tenant_id))
        db.flush()
    return user
