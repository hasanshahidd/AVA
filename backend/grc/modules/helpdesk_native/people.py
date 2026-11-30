"""Agents / teams / customers / contacts — native read (§A6–§A9) + write side.

READ (§A6–§A9): tenant-scoped transcription of the Frappe-proxy people handlers
onto AVA's own tables. Reads only; never 4xx on empty — a tenant with no rows gets
the documented empty shape (§E).

WRITE (`people_write_router`): native conversion of the Frappe controller write
logic the read side left out —
  * HD Agent (doctype/hd_agent/hd_agent.py): availability validate + change-stamp,
    set-active, agent_name store, update_agent_role.
  * HD Customer (doctype/hd_customer/hd_customer.py + api/customer.py): create /
    update / delete (delete-or-unlink tickets via a flag), membership via
    HDCustomerMember, primary-contact, manager flag.
Contact CRUD lives in contacts.py.

Conversions / gaps (noted, not faked):
  * agent_name <-> User sync (hd_agent.before_save) — AVA just stores agent_name;
    there is no two-way write back to a User row.
  * role grants: Help Desk access (requester / agent / admin) is granted via
    /hd-roles onto the preset RBAC roles (see the WRITE section below).
    hd_agent.update_agent_role and customer sync_contact_role write no AVA role:
    the membership `is_manager` flag IS stored; no matching role grant is made.
  * realtime availability broadcast (hd_agent.publish_availability_update) — no
    socket layer natively; omitted.
  * invites (customer.add_primary_contact / invite_contacts) — intent is honoured
    by creating the contact + membership; the external email invitation has no
    native store and is not sent.
  * ERPNext sync (hd_customer after_insert/on_update/on_trash) — N/A, skipped.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from ...models import (
    GRCUser,
    HDAgent,
    HDContact,
    HDCustomer,
    HDCustomerMember,
    HDTicket,
    Role,
    RolePermission,
    Team,
    UserRole,
    get_db,
)
from ...routers.auth_router import require_auth
from . import agent_status, vip
from .audit import hd_audit
from .common import require_settings_manage, require_settings_view, tenant_id

people_write_router = APIRouter(prefix="/helpdesk", tags=["Help Desk (native)"])

CUSTOMER_ROLES = ("HD Customer", "HD Customer Manager")


# ═══════════════════════════════════════════════════════════════════════════
# READ (§A6–§A9)
# ═══════════════════════════════════════════════════════════════════════════
def list_agents(db: Session, tid: int) -> dict:
    """§A6. availability keys the UI style map (active/away/unavailable); fall back
    to the active flag when no HD Agent Status is set — exactly as the proxy did."""
    rows = (
        db.query(HDAgent)
        .filter(HDAgent.tenant_id == tid)
        .order_by(HDAgent.agent_name.asc())
        .all()
    )
    # Each agent's team(s): AVA Administration teams whose members include their
    # login email (Team.members → m.user.email == HDAgent.user), same source as list_teams.
    email_teams: dict = {}
    for team in db.query(Team).filter(Team.tenant_id == tid).all():
        for m in team.members:
            e = (m.user.email or "").lower() if m.user else ""
            if e:
                email_teams.setdefault(e, []).append(team.name)
    from .workable import workable  # r5-ops: pickers offer only people whose role can work tickets
    able = workable(db, [a.user for a in rows if a.user])
    return {"agents": [{
        "name": a.user,
        "agent_name": a.agent_name or a.user,
        "email": a.user,
        "availability": a.availability or ("Active" if a.is_active else "Unavailable"),
        "is_active": bool(a.is_active),
        "can_work": a.user in able,
        "teams": email_teams.get((a.user or "").lower(), []),
    } for a in rows]}


def list_teams(db: Session, tid: int) -> dict:
    """§A7. SOURCE CHANGE (teams unification): Help Desk routing teams are the AVA
    Administration teams (grc_teams / Team), managed in Administration → Teams — the
    Help Desk only USES them. The response shape is unchanged so the ticket
    assign/update endpoints and the FE dropdowns need no change:
      * `name` == `team_name` == Team.name — the value the dropdown sends back and
        the assign/update endpoints resolve a team by.
      * `id` is the grc_teams PK the dropdown / department default-team key on.
      * `members` carry each member's login email (GRCUser.email == HDAgent.user).
    `assignment_rule` is always null (AVA teams have no per-team rule) and `disabled`
    mirrors the inactive flag. All teams are listed (active + inactive) with the flag,
    preserving the prior read behaviour."""
    rows = (
        db.query(Team)
        .filter(Team.tenant_id == tid)
        .order_by(Team.name.asc())
        .all()
    )
    return {"teams": [{
        "name": t.name,
        "id": t.id,
        "team_name": t.name,
        "assignment_rule": None,
        "disabled": not bool(t.is_active),
        "members": _members(db, t),
    } for t in rows]}


def _members(db: Session, team: Team) -> list:
    """Member logins + their weighted-assignment share (r3-assign; one guarded query per team)."""
    from .assignment import member_weights  # lazy: assignment is the engine, people the API layer
    emails = [m.user.email for m in team.members if m.user and m.user.email]
    weights = member_weights(db, team, emails)
    return [{"name": m.user.email, "user_id": m.user_id, "weight": weights[m.user.email]}
            for m in team.members if m.user and m.user.email]


def list_customers(db: Session, tid: int) -> dict:
    """§A8. contacts_count is COMPUTED (proxy hardcoded 0). Now that HD Customer
    Member exists it is the real membership count, one grouped query for the
    tenant (was previously derived from distinct ticket contacts)."""
    counts = dict(
        db.query(HDCustomerMember.customer_id, func.count(HDCustomerMember.id))
        .join(HDCustomer, HDCustomer.id == HDCustomerMember.customer_id)
        .filter(HDCustomer.tenant_id == tid)
        .group_by(HDCustomerMember.customer_id)
        .all()
    )
    rows = (
        db.query(HDCustomer)
        .filter(HDCustomer.tenant_id == tid)
        .order_by(HDCustomer.customer_name.asc())
        .all()
    )
    # members per customer in one query (Customers → Contacts panel)
    members: dict[int, list] = {}
    for m, ct in (
        db.query(HDCustomerMember, HDContact)
        .join(HDCustomer, HDCustomer.id == HDCustomerMember.customer_id)
        .join(HDContact, HDContact.id == HDCustomerMember.contact_id)
        .filter(HDCustomer.tenant_id == tid, HDContact.tenant_id == tid)
        .order_by(HDCustomerMember.idx.asc(), HDCustomerMember.id.asc())
        .all()
    ):
        members.setdefault(m.customer_id, []).append({
            "contact": str(ct.id),
            "full_name": " ".join(x for x in (ct.first_name, ct.last_name) if x) or ct.email_id,
            "email_id": ct.email_id,
            "is_manager": bool(m.is_manager),
        })
    return {"customers": [{
        "name": str(c.id),
        "customer_name": c.customer_name or str(c.id),
        "domain": c.domain,
        "contacts_count": counts.get(c.id, 0),
        "primary_contact": c.primary_contact,
        "contacts": members.get(c.id, []),
        "is_vip": bool(c.is_vip),  # r3-assign
    } for c in rows]}


# ═══════════════════════════════════════════════════════════════════════════
# WRITE — HD Agent (doctype/hd_agent/hd_agent.py)
# ═══════════════════════════════════════════════════════════════════════════
class AgentCreate(BaseModel):
    user: str                       # login email
    agent_name: str | None = None
    availability: str | None = None
    user_image: str | None = None
    is_active: bool = True


class AvailabilityBody(BaseModel):
    availability: str


class ActiveBody(BaseModel):
    is_active: bool


class AgentRoleBody(BaseModel):
    user: str
    new_role: str                   # "Agent" | "Manager"


def _get_agent(db: Session, tid: int, user: str) -> HDAgent | None:
    """Agents are addressed by their login email (`user`) — the §A6 `name`."""
    return (
        db.query(HDAgent)
        .filter(HDAgent.tenant_id == tid, HDAgent.user == user)
        .first()
    )


def _validate_availability(db: Session, tid: int, availability: str) -> None:
    """hd_agent.validate_availability — only an ENABLED HD Agent Status may be set."""
    from ...models import HDAgentStatus
    ok = (
        db.query(HDAgentStatus)
        .filter(
            HDAgentStatus.tenant_id == tid,
            HDAgentStatus.agent_status == availability,
            HDAgentStatus.enabled.is_(True),
        )
        .first()
    )
    if not ok:
        raise HTTPException(status_code=400, detail="Invalid availability")


def create_agent(db: Session, tid: int, payload: dict, actor: str | None) -> dict:
    """hd_agent before_insert + validate + before_save (store-only slice).

    before_insert: default availability from HD Settings when unset.
    validate: the availability must be an enabled status.
    before_save: stamp availability_changed_on/by (an insert IS a change).
    set_user_roles (grant Agent) maps to AVA RBAC — noted, not written here."""
    availability = payload.get("availability") or agent_status.get_default_agent_status(db, tid)
    _validate_availability(db, tid, availability)
    user = payload["user"]
    row = HDAgent(
        tenant_id=tid,
        user=user,
        agent_name=payload.get("agent_name") or user,
        user_image=payload.get("user_image"),
        is_active=payload.get("is_active", True),
        availability=availability,
        availability_changed_on=func.now(),
        availability_changed_by=actor,
    )
    db.add(row)
    db.commit()
    return {"ok": True, "name": row.user}


def set_agent_availability(db: Session, tid: int, user: str, availability: str,
                           actor: str | None) -> dict:
    """hd_agent validate_availability + before_save change-stamp (the field that
    changed is availability)."""
    a = _get_agent(db, tid, user)
    if not a:
        raise HTTPException(status_code=404, detail="not found")
    if a.availability != availability:
        _validate_availability(db, tid, availability)
        a.availability = availability
        a.availability_changed_on = func.now()
        a.availability_changed_by = actor
        db.commit()
    return {"ok": True}


def set_agent_active(db: Session, tid: int, user: str, is_active: bool) -> dict:
    """HD Agent.is_active toggle (the Active/Inactive dot, §A6)."""
    a = _get_agent(db, tid, user)
    if not a:
        raise HTTPException(status_code=404, detail="not found")
    a.is_active = is_active
    db.commit()
    return {"ok": True}


def update_agent_role(db: Session, tid: int, user: str, new_role: str) -> dict:
    """hd_agent.update_agent_role. Frappe granted/removed the Agent / Agent Manager
    / System Manager roles on the User. In AVA that maps to the native RBAC
    (UserRole/Role) which is NOT written from this module — see module docstring.
    This validates the request and the agent's existence; no role is granted here."""
    if new_role not in ("Agent", "Manager"):
        raise HTTPException(status_code=400, detail="Invalid role")
    if not _get_agent(db, tid, user):
        raise HTTPException(status_code=404, detail="not found")
    # NOTE: AVA RBAC grant intentionally not performed here (maps to UserRole rows).
    return {"ok": True}


# ═══════════════════════════════════════════════════════════════════════════
# WRITE — HD Customer (doctype/hd_customer/hd_customer.py + api/customer.py)
# ═══════════════════════════════════════════════════════════════════════════
class PrimaryContact(BaseModel):
    first_name: str | None = None
    last_name: str | None = None
    email: str | None = None
    mobile_no: str | None = None


class CustomerCreate(BaseModel):
    customer_name: str | None = None
    customer_type: str | None = None
    domain: str | None = None
    image: str | None = None
    country: str | None = None
    primary_contact: PrimaryContact | None = None
    is_vip: bool | None = None  # r3-assign


class CustomerUpdate(BaseModel):
    customer_name: str | None = None
    customer_type: str | None = None
    domain: str | None = None
    image: str | None = None
    country: str | None = None
    is_vip: bool | None = None  # r3-assign


class AddContacts(BaseModel):
    contacts: list[str] = Field(max_length=200)  # HDContact ids (§A9 `name`)
    role: str = "HD Customer"       # "HD Customer" | "HD Customer Manager"


class PrimaryBody(BaseModel):
    contact: str                    # HDContact id


def _get_customer(db: Session, tid: int, name: str) -> HDCustomer | None:
    try:
        pk = int(name)
    except (TypeError, ValueError):
        return None
    return (
        db.query(HDCustomer)
        .filter(HDCustomer.id == pk, HDCustomer.tenant_id == tid)
        .first()
    )


def _member(customer: HDCustomer, contact_id: int) -> HDCustomerMember | None:
    return next((m for m in customer.contacts if m.contact_id == contact_id), None)


def _add_member(db: Session, customer: HDCustomer, contact_id: int, is_manager: bool) -> bool:
    """hd_customer.add_contact — append membership; False if already a member."""
    existing = _member(customer, contact_id)
    if existing:
        if is_manager and not existing.is_manager:
            existing.is_manager = True
        return False
    db.add(HDCustomerMember(
        customer_id=customer.id, contact_id=contact_id,
        is_manager=is_manager, idx=len(customer.contacts) + 1,
    ))
    return True


def _set_primary(db: Session, customer: HDCustomer, contact_id: int) -> None:
    """hd_customer.set_primary — member-as-manager + primary pointer + fetched
    email/mobile (ensure_primary_contact_is_manager)."""
    _add_member(db, customer, contact_id, is_manager=True)
    customer.primary_contact = str(contact_id)
    c = db.query(HDContact).filter(
        HDContact.id == contact_id, HDContact.tenant_id == customer.tenant_id
    ).first()
    if c:
        customer.email_id = c.email_id
        customer.mobile_no = c.mobile_no or c.phone


def create_customer(db: Session, tid: int, payload: dict, actor: str | None) -> dict:
    """api/customer.create_customer (+ add_primary_contact). Creates the customer,
    then — when a primary contact with an email is supplied — reuses an existing
    contact for that email or creates one, adds it as manager and sets it primary.
    The external email invitation is noted, not sent (no invite store)."""
    row = HDCustomer(
        tenant_id=tid,
        customer_name=payload.get("customer_name"),
        customer_type=payload.get("customer_type"),
        domain=payload.get("domain"),
        image=payload.get("image"),
        country=payload.get("country"),
    )
    db.add(row)
    db.flush()                      # need row.id for membership
    vip.set_flag(db, tid, row, payload.get("is_vip"), entity="customer", actor=actor)  # r3-assign

    pc = payload.get("primary_contact")
    if pc and pc.get("email"):
        contact = (
            db.query(HDContact)
            .filter(HDContact.tenant_id == tid, HDContact.email_id == pc["email"])
            .first()
        )
        if not contact:
            contact = HDContact(
                tenant_id=tid,
                first_name=pc.get("first_name"),
                last_name=pc.get("last_name"),
                email_id=pc["email"],
                mobile_no=pc.get("mobile_no"),
            )
            db.add(contact)
            db.flush()
        _set_primary(db, row, contact.id)

    db.commit()
    return {"ok": True, "name": str(row.id)}


def update_customer(db: Session, tid: int, name: str, payload: dict, actor: str | None = None) -> dict:
    c = _get_customer(db, tid, name)
    if not c:
        raise HTTPException(status_code=404, detail="not found")
    for field in ("customer_name", "customer_type", "domain", "image", "country"):
        if payload.get(field) is not None:
            setattr(c, field, payload[field])
    vip.set_flag(db, tid, c, payload.get("is_vip"), entity="customer", actor=actor)  # r3-assign
    db.commit()
    return {"ok": True}


def delete_customer(db: Session, tid: int, name: str, delete_tickets: bool = False) -> dict:
    """api/customer.delete_customer + hd_customer.on_trash(unlink_tickets). Tickets
    are deleted when the flag is set, otherwise their customer link is cleared;
    membership rows cascade with the customer. ERPNext/invitation unlink skipped."""
    c = _get_customer(db, tid, name)
    if not c:
        raise HTTPException(status_code=404, detail="not found")
    tq = db.query(HDTicket).filter(HDTicket.tenant_id == tid, HDTicket.customer_id == c.id)
    if delete_tickets:
        tq.delete(synchronize_session=False)
    else:
        tq.update({HDTicket.customer_id: None}, synchronize_session=False)
    db.delete(c)
    db.commit()
    return {"ok": True}


def add_customer_contacts(db: Session, tid: int, name: str, contact_ids: list[str],
                          role: str = "HD Customer") -> dict:
    """hd_customer.add_contacts. Entries that resolve to a known contact are added
    directly; the manager flag follows the role. Email-only invites are noted, not
    sent. validate_contact_update_permission's role check is kept."""
    if role not in CUSTOMER_ROLES:
        raise HTTPException(status_code=400, detail=f"Invalid role {role}")
    c = _get_customer(db, tid, name)
    if not c:
        raise HTTPException(status_code=404, detail="not found")
    is_manager = role == "HD Customer Manager"
    added = []
    for raw in dict.fromkeys(contact_ids):     # dedup within the batch (pending adds aren't in customer.contacts yet)
        try:
            cid = int(raw)
        except (TypeError, ValueError):
            continue
        contact = db.query(HDContact).filter(
            HDContact.id == cid, HDContact.tenant_id == tid
        ).first()
        if contact and _add_member(db, c, cid, is_manager):
            added.append(str(cid))
    db.commit()
    return {"ok": True, "added": added}


def remove_customer_contact(db: Session, tid: int, name: str, contact: str) -> dict:
    """hd_customer.remove_contact — drop membership; clear primary state if it was
    the primary contact (clear_primary)."""
    c = _get_customer(db, tid, name)
    if not c:
        raise HTTPException(status_code=404, detail="not found")
    try:
        cid = int(contact)
    except (TypeError, ValueError):
        raise HTTPException(status_code=404, detail="not found")
    m = _member(c, cid)
    if m:
        db.delete(m)
    if c.primary_contact == str(cid):
        c.primary_contact = None
        c.email_id = None
        c.mobile_no = None
    db.commit()
    return {"ok": True}


def set_customer_primary_contact(db: Session, tid: int, name: str, contact: str) -> dict:
    c = _get_customer(db, tid, name)
    if not c:
        raise HTTPException(status_code=404, detail="not found")
    try:
        cid = int(contact)
    except (TypeError, ValueError):
        raise HTTPException(status_code=404, detail="not found")
    # the contact must be this tenant's: _set_primary also adds the membership
    if not db.query(HDContact.id).filter(HDContact.id == cid, HDContact.tenant_id == tid).first():
        raise HTTPException(status_code=404, detail="contact not found")
    _set_primary(db, c, cid)
    db.commit()
    return {"ok": True}


# ═══════════════════════════════════════════════════════════════════════════
# endpoints (people_write_router, mounted in router.py)
# ═══════════════════════════════════════════════════════════════════════════
@people_write_router.post("/agents")
def agent_create(body: AgentCreate, db: Session = Depends(get_db),
                 current_user: GRCUser = Depends(require_auth), _: bool = Depends(require_settings_manage)):
    return create_agent(db, tenant_id(db), body.model_dump(), actor=current_user.email)


@people_write_router.post("/agents/{user}/availability")
def agent_availability(user: str, body: AvailabilityBody, db: Session = Depends(get_db),
                       current_user: GRCUser = Depends(require_auth), _: bool = Depends(require_settings_manage)):
    return set_agent_availability(db, tenant_id(db), user, body.availability, actor=current_user.email)


@people_write_router.post("/agents/{user}/active")
def agent_active(user: str, body: ActiveBody, db: Session = Depends(get_db),
                 _: bool = Depends(require_settings_manage)):
    return set_agent_active(db, tenant_id(db), user, body.is_active)


@people_write_router.post("/agents/role")
def agent_role(body: AgentRoleBody, db: Session = Depends(get_db), _: bool = Depends(require_settings_manage)):
    return update_agent_role(db, tenant_id(db), body.user, body.new_role)


@people_write_router.post("/customers")
def customer_create(body: CustomerCreate, db: Session = Depends(get_db),
                    current_user: GRCUser = Depends(require_auth), _: bool = Depends(require_settings_manage)):
    return create_customer(db, tenant_id(db), body.model_dump(), actor=current_user.email)


@people_write_router.post("/customers/{name}/update")
def customer_update(name: str, body: CustomerUpdate, db: Session = Depends(get_db),
                    current_user: GRCUser = Depends(require_auth), _: bool = Depends(require_settings_manage)):
    return update_customer(db, tenant_id(db), name, body.model_dump(exclude_unset=True), actor=current_user.email)


@people_write_router.delete("/customers/{name}")
def customer_delete(name: str, delete_tickets: bool = False, db: Session = Depends(get_db),
                    _: bool = Depends(require_settings_manage)):
    return delete_customer(db, tenant_id(db), name, delete_tickets)


@people_write_router.post("/customers/{name}/contacts")
def customer_add_contacts(name: str, body: AddContacts, db: Session = Depends(get_db),
                          current_user: GRCUser = Depends(require_auth),
                          _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    res = add_customer_contacts(db, tid, name, body.contacts, body.role)
    hd_audit(db, tenant_id=tid, actor_email=current_user.email, action="customer.contacts_add",
             entity="customer", entity_id=name, after={"contacts": res["added"], "role": body.role})
    db.commit()  # the request session rolls back after the endpoint: persist the audit row
    return res


@people_write_router.delete("/customers/{name}/contacts/{contact}")
def customer_remove_contact(name: str, contact: str, db: Session = Depends(get_db),
                            current_user: GRCUser = Depends(require_auth),
                            _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    res = remove_customer_contact(db, tid, name, contact)
    hd_audit(db, tenant_id=tid, actor_email=current_user.email, action="customer.contact_remove",
             entity="customer", entity_id=name, before={"contact": contact})
    db.commit()
    return res


@people_write_router.post("/customers/{name}/primary-contact")
def customer_primary_contact(name: str, body: PrimaryBody, db: Session = Depends(get_db),
                             current_user: GRCUser = Depends(require_auth),
                             _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    before = getattr(_get_customer(db, tid, name), "primary_contact", None)
    res = set_customer_primary_contact(db, tid, name, body.contact)
    hd_audit(db, tenant_id=tid, actor_email=current_user.email, action="customer.primary_contact",
             entity="customer", entity_id=name, before={"primary_contact": before},
             after={"primary_contact": body.contact})
    db.commit()
    return res


# ═══════════════════════════════════════════════════════════════════════════
# WRITE — Help Desk access (requester / agent / admin) ↔ AVA RBAC
#
# The three Help Desk access levels ARE the preset RBAC roles seeded by
# itsm_seed.seed_hd_roles (Role + RolePermission rows carrying the helpdesk:*
# permissions), so a grant here gives real access — it is the same Role/UserRole
# link Administration → Users writes, narrowed to these three roles. Granting
# Agent also registers the user as an HDAgent (assignable) and reactivates a
# previously revoked one; revoking Agent deactivates the HDAgent row (history and
# assignments are kept). Every Role/UserRole query is tenant-filtered; the
# per-tenant DB means any grc_users row belongs to this tenant.
# ═══════════════════════════════════════════════════════════════════════════
HD_ROLES = {
    "requester": "Help Desk Requester",
    "agent": "Help Desk Agent",
    "admin": "Help Desk Admin",
}
PLATFORM_ADMIN_ROLE = "Administrator"


class HdRoleBody(BaseModel):
    user_id: int
    role: str                                  # one of HD_ROLES keys


def _hd_role_label(role: str) -> str:
    label = HD_ROLES.get((role or "").strip().lower())
    if not label:
        raise HTTPException(status_code=400, detail=f"Unknown Help Desk role '{role}'")
    return label


def _preset_role(db: Session, tid: int, label: str) -> Role:
    """The seeded preset role; seeds the presets (idempotent) when it is missing,
    so a grant never creates a permission-less look-alike role."""
    q = db.query(Role).filter(Role.tenant_id == tid, Role.name == label)
    row = q.first()
    if not row:
        from .itsm_seed import seed_hd_roles  # lazy: itsm_seed is the boot seeder
        seed_hd_roles(db, tid)
        row = q.first()
    if not row:
        raise HTTPException(status_code=409, detail=f"The '{label}' role could not be set up")
    return row


def list_hd_roles(db: Session, tid: int) -> dict:
    """Every active tenant user with the Help Desk access levels they hold, plus
    whether they are a platform Administrator (who has every level implicitly)."""
    names = list(HD_ROLES.values()) + [PLATFORM_ADMIN_ROLE]
    label_to_key = {v: k for k, v in HD_ROLES.items()}
    grants: dict[int, set] = {}
    admins: set = set()
    rows = (
        db.query(UserRole.user_id, Role.name)
        .join(Role, Role.id == UserRole.role_id)
        .filter(UserRole.tenant_id == tid, Role.tenant_id == tid, Role.name.in_(names))
        .all()
    )
    for uid, rname in rows:
        if rname == PLATFORM_ADMIN_ROLE:
            admins.add(uid)
        elif rname in label_to_key:
            grants.setdefault(uid, set()).add(label_to_key[rname])
    users = (
        db.query(GRCUser)
        .filter(GRCUser.is_active.is_(True))
        .order_by(GRCUser.display_name.asc(), GRCUser.email.asc())
        .all()
    )
    return {
        "roles": [{"key": k, "label": v} for k, v in HD_ROLES.items()],
        "users": [{
            "id": u.id,
            "email": u.email,
            "display_name": u.display_name or u.username or u.email,
            "roles": sorted(grants.get(u.id, set())),
            "platform_admin": u.id in admins,
        } for u in users],
    }


def _sync_agent(db: Session, tid: int, user: GRCUser, active: bool) -> None:
    """Agent grant ⇒ an active HDAgent row (create or reactivate); revoke ⇒ inactive."""
    if not user.email:
        return
    agent = _get_agent(db, tid, user.email)
    if agent:
        agent.is_active = active
    elif active:
        db.add(HDAgent(tenant_id=tid, user=user.email,
                       agent_name=user.display_name or user.email, is_active=True))


def _reassert_preset(db: Session, role_row: Role, label: str) -> None:
    """Put the preset back to exactly its seeded permissions before handing it out, so an
    extra permission someone added to the preset role can't be granted through it."""
    from ...routers.admin_router import _get_or_create_permission  # lazy: avoid import cycle
    from .itsm_seed import _HD_ROLES
    wanted = {p.id for p in (_get_or_create_permission(db, n) for n in _HD_ROLES[label]["permissions"]) if p}
    have = {pid for (pid,) in db.query(RolePermission.permission_id).filter(RolePermission.role_id == role_row.id)}
    if have - wanted:
        db.query(RolePermission).filter(RolePermission.role_id == role_row.id,
                                        RolePermission.permission_id.in_(have - wanted)).delete(synchronize_session=False)
    for pid in wanted - have:
        db.add(RolePermission(role_id=role_row.id, permission_id=pid))


def grant_hd_role(db: Session, tid: int, user_id: int, role: str, actor_id: int | None) -> dict:
    label = _hd_role_label(role)
    user = db.query(GRCUser).filter(GRCUser.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if not user.is_active:
        raise HTTPException(status_code=400, detail="This user account is deactivated; reactivate it first.")
    role_row = _preset_role(db, tid, label)
    _reassert_preset(db, role_row, label)
    existing = (
        db.query(UserRole)
        .filter(UserRole.tenant_id == tid, UserRole.user_id == user_id,
                UserRole.role_id == role_row.id)
        .first()
    )
    if not existing:
        db.add(UserRole(user_id=user_id, role_id=role_row.id, tenant_id=tid,
                        assigned_by=actor_id))
    if label == HD_ROLES["agent"]:
        _sync_agent(db, tid, user, active=True)
    db.commit()
    return {"ok": True}


def revoke_hd_role(db: Session, tid: int, user_id: int, role: str) -> dict:
    label = _hd_role_label(role)
    role_row = (
        db.query(Role).filter(Role.tenant_id == tid, Role.name == label).first()
    )
    if role_row and label == HD_ROLES["admin"]:
        others = (db.query(UserRole.id).join(GRCUser, GRCUser.id == UserRole.user_id)
                  .filter(UserRole.tenant_id == tid, UserRole.role_id == role_row.id,
                          UserRole.user_id != user_id, GRCUser.is_active.is_(True)).count())
        held = db.query(UserRole.id).filter(UserRole.tenant_id == tid, UserRole.role_id == role_row.id,
                                            UserRole.user_id == user_id).first()
        if held and not others:
            raise HTTPException(status_code=409, detail="This is the last Help Desk Admin. Grant the role to someone else first.")
    if role_row:
        db.query(UserRole).filter(
            UserRole.tenant_id == tid, UserRole.user_id == user_id,
            UserRole.role_id == role_row.id,
        ).delete(synchronize_session=False)
    if label == HD_ROLES["agent"]:
        user = db.query(GRCUser).filter(GRCUser.id == user_id).first()
        if user:
            _sync_agent(db, tid, user, active=False)
    db.commit()
    return {"ok": True}


@people_write_router.get("/hd-roles")
def hd_roles_list(db: Session = Depends(get_db), _: bool = Depends(require_settings_view)):
    return list_hd_roles(db, tenant_id(db))


@people_write_router.post("/hd-roles/grant")
def hd_role_grant(body: HdRoleBody, request: Request, db: Session = Depends(get_db),
                  current_user: GRCUser = Depends(require_auth), _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    res = grant_hd_role(db, tid, body.user_id, body.role, actor_id=current_user.id)
    # audit (H3): a role grant is a security-critical entitlement change
    hd_audit(
        db, tenant_id=tid, actor_email=current_user.email,
        action="helpdesk.hd_role.grant", entity="hd_user_role",
        entity_id=body.user_id, after={"user_id": body.user_id, "role": body.role},
        request=request,
    )
    db.commit()  # the request session rolls back after the endpoint: persist the audit row
    return res


@people_write_router.post("/hd-roles/revoke")
def hd_role_revoke(body: HdRoleBody, request: Request, db: Session = Depends(get_db),
                   current_user: GRCUser = Depends(require_auth),
                   _: bool = Depends(require_settings_manage)):
    tid = tenant_id(db)
    res = revoke_hd_role(db, tid, body.user_id, body.role)
    # audit (H3): a role revoke is a security-critical entitlement change
    hd_audit(
        db, tenant_id=tid, actor_email=current_user.email,
        action="helpdesk.hd_role.revoke", entity="hd_user_role",
        entity_id=body.user_id, before={"user_id": body.user_id, "role": body.role},
        request=request,
    )
    db.commit()  # the request session rolls back after the endpoint: persist the audit row
    return res
