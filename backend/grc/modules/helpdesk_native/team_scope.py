"""Restrict tickets to own team (RFP row 3, r3-assign).

When Settings -> General -> "Restrict tickets to own team" (HDSettings.restrict_tickets_by_agent_group)
is on, an agent who is not an administrator or help-desk manager sees only the tickets of the
teams they belong to (member or team lead) plus the tickets assigned to them. Administrators,
the tenant primary contact and holders of helpdesk:settings:manage (Help Desk Admin) see all.

How it reaches every surface without a new parameter on each function: `bind_request` runs as a
router-level dependency on the whole /helpdesk surface. It resolves the caller once and stores the
scope on the request's DB session (`db.info`). Readers then add `*team_scope.where(db)` to their
HDTicket query: the ticket list + search + CSV export + process lists (tickets.list_tickets), the
dashboards and their counts (dashboard.py), the analytics endpoints, bulk reply. The reporting
dataset and the OData feed bind their own scope (the report user; the API key's creator). Every
per-ticket route (/helpdesk/tickets/{id}/..., incidents/problems/changes/service-requests/{id},
analytics/ticket/{id}) answers 403 for a ticket outside the scope (a requester still opens their
own request's routes), which also covers bulk status / priority / team / assignee (they call the
per-ticket routes).

Background work (SLA sweep, escalation, mail, ITSM sync) never binds a scope, so it is unaffected.
The requester portal filters by raised_by and is never team-scoped.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Optional

from fastapi import Cookie, Depends, Header, HTTPException, Request
from sqlalchemy import false, func, or_
from sqlalchemy.orm import Session

from ...models import (
    GRCUser, HDSettings, HDTicket, Permission, Role, RolePermission, Team, TeamMember, Tenant, UserRole, get_db,
)

logger = logging.getLogger(__name__)

KEY = "hd_team_scope"
MANAGER_PERMISSION = "helpdesk:settings:manage"
_TICKET_PATH = re.compile(
    r"/helpdesk/(?:tickets|incidents|problems|changes|service-requests|analytics/ticket)/(\d+)(?:/|$)")


@dataclass(frozen=True)
class Scope:
    """What a restricted agent may see: tickets of these teams, or assigned to this login."""
    email: str
    team_ids: frozenset


def enabled(db: Session, tid: Optional[int]) -> bool:
    """Is the setting on? A DB without the settings table can't have switched it on."""
    if not tid:
        return False
    try:
        with db.begin_nested():
            return bool(db.query(HDSettings.restrict_tickets_by_agent_group)
                        .filter(HDSettings.tenant_id == tid).scalar())
    except Exception:  # noqa: BLE001
        logger.warning("helpdesk team scope: settings unreadable, not restricting", exc_info=True)
        return False


def sees_everything(db: Session, user: GRCUser) -> bool:
    """Administrator role, the tenant primary contact, or a help-desk manager (settings:manage)."""
    tenant = db.query(Tenant).first()
    if tenant and tenant.primary_contact_email and user.email \
            and tenant.primary_contact_email.lower() == user.email.lower():
        return True
    role_ids = [r for (r,) in db.query(UserRole.role_id).filter(UserRole.user_id == user.id).all()]
    if not role_ids:
        return False
    if db.query(Role.id).filter(Role.id.in_(role_ids), Role.name == "Administrator").first():
        return True
    return db.query(RolePermission.id).join(Permission, Permission.id == RolePermission.permission_id) \
        .filter(RolePermission.role_id.in_(role_ids), Permission.name == MANAGER_PERMISSION).first() is not None


def for_user(db: Session, tid: Optional[int], user: Optional[GRCUser]) -> Optional[Scope]:
    """The caller's scope, or None when nothing is restricted (setting off / admin / manager).
    An unknown user under an active restriction gets an empty scope (sees nothing)."""
    if not enabled(db, tid):
        return None
    if user is None:
        return Scope("", frozenset())
    if sees_everything(db, user):
        return None
    member = {t for (t,) in db.query(TeamMember.team_id).join(Team, Team.id == TeamMember.team_id)
              .filter(TeamMember.user_id == user.id, Team.tenant_id == tid).all()}
    led = {t for (t,) in db.query(Team.id).filter(Team.tenant_id == tid, Team.lead_user_id == user.id).all()}
    return Scope((user.email or "").strip().lower(), frozenset(member | led))


def for_email(db: Session, tid: Optional[int], email: Optional[str]) -> Optional[Scope]:
    if not enabled(db, tid):
        return None
    user = (db.query(GRCUser).filter(func.lower(GRCUser.email) == email.strip().lower()).first()
            if email else None)
    return for_user(db, tid, user)


def bind(db: Session, scope: Optional[Scope]) -> None:
    db.info[KEY] = scope


def clause(scope: Scope):
    conds = [func.lower(HDTicket.assigned_agent) == scope.email] if scope.email else []
    if scope.team_ids:
        conds.append(HDTicket.agent_group_id.in_(sorted(scope.team_ids)))
    return or_(*conds) if conds else false()


def where(db: Session) -> list:
    """Extra HDTicket filter criteria for this session's caller ([] = unrestricted)."""
    scope = db.info.get(KEY)
    return [] if scope is None else [clause(scope)]


def visible(scope: Optional[Scope], agent_group_id, assigned_agent) -> bool:
    if scope is None:
        return True
    return (agent_group_id in scope.team_ids
            or bool(scope.email) and (assigned_agent or "").strip().lower() == scope.email)


def can_see(db: Session, ticket) -> bool:
    return visible(db.info.get(KEY), ticket.agent_group_id, ticket.assigned_agent)


def _caller(request: Request, token, authorization, db: Session) -> Optional[GRCUser]:
    from ...routers.auth_router import _resolve_token, decode_token  # lazy: auth_router is heavy
    raw = _resolve_token(request, token, authorization)
    payload = decode_token(raw) if raw else None
    sub = payload.get("sub") if payload else None
    return db.query(GRCUser).filter(GRCUser.username == sub).first() if sub else None


def bind_request(request: Request,
                 token: Optional[str] = Cookie(None, alias="grc_auth_token"),
                 authorization: Optional[str] = Header(None, alias="Authorization"),
                 db: Session = Depends(get_db)) -> None:
    """Router-level dependency for /helpdesk/*: bind the caller's scope, 403 a per-ticket route
    outside it. Unauthenticated calls bind nothing (their own gate answers 401; public webhook
    and guest routes never read the agent queue)."""
    from .common import tenant_id  # lazy: common imports auth_router
    if not (token or authorization):
        return
    tid = tenant_id(db)
    if not enabled(db, tid):
        return
    try:
        user = _caller(request, token, authorization, db)
        if user is None:
            return
        scope = for_user(db, tid, user)
    except Exception:  # noqa: BLE001 — fail closed: a broken lookup shows nothing, never everything
        logger.warning("helpdesk team scope lookup failed", exc_info=True)
        db.rollback()
        scope = Scope("", frozenset())
    bind(db, scope)
    m = _TICKET_PATH.search(request.url.path)
    if scope is None or not m:
        return
    row = (db.query(HDTicket.agent_group_id, HDTicket.assigned_agent, HDTicket.raised_by)
           .filter(HDTicket.id == int(m.group(1)), HDTicket.tenant_id == tid).first())
    own = bool(scope.email) and (row[2] or "").strip().lower() == scope.email if row else False
    # own: the requester portal opens its own request's attachments through /tickets/{id}
    if row is not None and not own and not visible(scope, row[0], row[1]):
        raise HTTPException(status_code=403,
                            detail="This ticket belongs to a team you are not in. Ask a Help Desk admin "
                                   "to add you to the team or assign the ticket to you.")
