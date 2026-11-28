"""Orphan-route audit (night-d): routes that had no frontend caller were either given
a screen (KPI targets, Help Desk access, customer primary contact, holiday-list
weekly offs / clear, KB bulk move, asset contracts card) or deleted. These tests
cover the backend half of each: the audit rows, the RBAC-role mapping, the
tenant checks, and that the deleted routes are really gone."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-orphans")

from datetime import date
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, GRCUser, HDAgent, HDArticle, HDArticleCategory, HDContact, HDCustomer,
    HDCustomerMember, HDHoliday, HDKPI, HDServiceHolidayList, Permission, Role, RolePermission, UserRole,
)
from grc.modules.contracts import service as contracts_service
from grc.modules.contracts.models import Contract, ContractAsset
from grc.modules.helpdesk_native import governance_admin as ga
from grc.modules.helpdesk_native import kb, people, sla

T, OTHER = 1, 2
ADMIN = SimpleNamespace(email="admin@x", id=99)


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (GRCUser, Role, UserRole, Permission, RolePermission, HDAgent, HDContact, HDCustomer, HDCustomerMember, HDKPI,
              HDServiceHolidayList, HDHoliday, HDArticleCategory, HDArticle, AuditLog,
              Contract, ContractAsset):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


@pytest.fixture(autouse=True)
def _tenant(monkeypatch):
    # route wrappers resolve the tenant from grc_tenants; pin it instead
    for mod in (ga, people, sla, kb):
        monkeypatch.setattr(mod, "tenant_id", lambda db: T)


def _actions(db):
    return [a.action for a in db.query(AuditLog).order_by(AuditLog.id).all()]


def _raises(code, fn, *a, **k):
    with pytest.raises(HTTPException) as e:
        fn(*a, **k)
    assert e.value.status_code == code
    return e.value


# ─── removed routes ──────────────────────────────────────────────────────────
def test_removed_routes_are_not_mounted():
    from grc.modules.helpdesk_native import analytics, dashboard, router, tickets
    paths = {getattr(r, "path", "") for rt in (router.router, router.helpdesk_native_router,
                                               dashboard.dashboard_router, analytics.router,
                                               kb.kb_write_router, tickets.extra_router)
             for r in rt.routes}
    for gone in ("/helpdesk/dashboard-analytics", "/helpdesk/analytics/ticket-stats",
                 "/helpdesk/analytics/avg-first-response", "/helpdesk/analytics/avg-resolution",
                 "/helpdesk/analytics/sla-violations", "/helpdesk/kb/general-category",
                 "/helpdesk/tickets/{name}/assign-agent", "/helpdesk/tickets/{name}/customer-reply"):
        assert gone not in paths, gone
    # the dashboard's own endpoints stay
    for kept in ("/helpdesk/dashboard-overview", "/helpdesk/analytics/sla-violations-overview",
                 "/helpdesk/analytics/feedback-overview", "/helpdesk/kb/categories/move"):
        assert kept in paths, kept


# ─── KPI targets ─────────────────────────────────────────────────────────────
def test_kpi_routes_write_audit_rows_that_survive_the_request_rollback(db):
    res = ga.r_put_kpi(ga.KPIPut(process="incident", kpi="MTTR", target="P1 < 4h"), db=db, current_user=ADMIN)
    ga.r_put_kpi(ga.KPIPut(process="incident", kpi="MTTR", target="P1 < 2h"), db=db, current_user=ADMIN)
    ga.r_delete_kpi(res["kpi"]["id"], db=db, current_user=ADMIN)
    db.rollback()  # what the request teardown does
    assert _actions(db) == ["kpi.create", "kpi.update", "kpi.delete"]
    assert db.query(HDKPI).count() == 0


# ─── Help Desk access (requester / agent / admin) ────────────────────────────
def _user(db, email, **kw):
    u = GRCUser(username=email.split("@")[0], email=email, is_active=True, **kw)
    db.add(u)
    db.flush()
    return u


def _presets(db, tid=T):
    for name in people.HD_ROLES.values():
        db.add(Role(tenant_id=tid, name=name))
    db.flush()


def test_agent_grant_uses_the_preset_role_and_registers_an_hd_agent(db):
    _presets(db)
    u = _user(db, "ann@x", display_name="Ann")
    people.grant_hd_role(db, T, u.id, "agent", actor_id=ADMIN.id)
    people.grant_hd_role(db, T, u.id, "agent", actor_id=ADMIN.id)  # idempotent
    role = db.query(Role).filter(Role.name == "Help Desk Agent").one()
    assert db.query(UserRole).filter(UserRole.user_id == u.id, UserRole.role_id == role.id).count() == 1
    agent = db.query(HDAgent).filter(HDAgent.user == "ann@x").one()
    assert agent.is_active and agent.agent_name == "Ann" and agent.tenant_id == T

    people.revoke_hd_role(db, T, u.id, "agent")
    assert db.query(UserRole).count() == 0
    assert db.query(HDAgent).one().is_active is False  # kept for history, not assignable
    people.grant_hd_role(db, T, u.id, "agent", actor_id=None)
    assert db.query(HDAgent).one().is_active is True    # reactivated, not duplicated


def test_requester_and_admin_grants_do_not_create_an_agent(db):
    _presets(db)
    u = _user(db, "bob@x")
    people.grant_hd_role(db, T, u.id, "requester", actor_id=None)
    people.grant_hd_role(db, T, u.id, "admin", actor_id=None)
    assert db.query(HDAgent).count() == 0
    row = next(x for x in people.list_hd_roles(db, T)["users"] if x["id"] == u.id)
    assert row["roles"] == ["admin", "requester"] and row["platform_admin"] is False
    assert [r["key"] for r in people.list_hd_roles(db, T)["roles"]] == ["requester", "agent", "admin"]


def test_grant_seeds_missing_presets_instead_of_a_permissionless_role(db, monkeypatch):
    from grc.modules.helpdesk_native import itsm_seed
    seeded = []
    monkeypatch.setattr(itsm_seed, "seed_hd_roles", lambda d, tid: (seeded.append(tid), _presets(d, tid)))
    u = _user(db, "cy@x")
    people.grant_hd_role(db, T, u.id, "requester", actor_id=None)
    assert seeded == [T]
    assert db.query(Role).filter(Role.name == "Help Desk Requester").count() == 1


def test_grant_rejects_unknown_role_and_user(db):
    _presets(db)
    _raises(400, people.grant_hd_role, db, T, 1, "superuser", actor_id=None)
    _raises(404, people.grant_hd_role, db, T, 12345, "agent", actor_id=None)


def test_list_flags_platform_admins_and_ignores_other_tenants_grants(db):
    _presets(db)
    db.add(Role(tenant_id=T, name="Administrator"))
    other_agent = Role(tenant_id=OTHER, name="Help Desk Agent")
    db.add(other_agent)
    db.flush()
    u = _user(db, "root@x")
    admin_role = db.query(Role).filter(Role.name == "Administrator").one()
    db.add_all([UserRole(tenant_id=T, user_id=u.id, role_id=admin_role.id),
                UserRole(tenant_id=OTHER, user_id=u.id, role_id=other_agent.id)])
    db.flush()
    row = people.list_hd_roles(db, T)["users"][0]
    assert row["platform_admin"] is True and row["roles"] == []


def test_hd_role_grant_route_audits(db):
    _presets(db)
    u = _user(db, "dee@x")
    people.hd_role_grant(people.HdRoleBody(user_id=u.id, role="agent"), request=None, db=db,
                         current_user=SimpleNamespace(email="admin@x", id=None))
    db.rollback()
    assert _actions(db) == ["helpdesk.hd_role.grant"]


def test_grant_refuses_a_deactivated_user(db):
    _presets(db)
    u = _user(db, "gone@x")
    u.is_active = False
    db.flush()
    _raises(400, people.grant_hd_role, db, T, u.id, "agent", actor_id=None)
    assert db.query(UserRole).count() == 0 and db.query(HDAgent).count() == 0


def test_last_help_desk_admin_cannot_be_revoked(db):
    _presets(db)
    a, b, c = _user(db, "a@x"), _user(db, "b@x"), _user(db, "c@x")
    people.grant_hd_role(db, T, a.id, "admin", actor_id=None)
    _raises(409, people.revoke_hd_role, db, T, a.id, "admin")
    people.grant_hd_role(db, T, b.id, "admin", actor_id=None)
    people.grant_hd_role(db, T, c.id, "admin", actor_id=None)
    people.revoke_hd_role(db, T, a.id, "admin")          # b and c still hold it
    c.is_active = False                                  # a deactivated holder doesn't count
    db.flush()
    _raises(409, people.revoke_hd_role, db, T, b.id, "admin")
    people.revoke_hd_role(db, T, a.id, "agent")          # other levels are unaffected


def test_grant_reasserts_the_presets_permission_set(db):
    from grc.modules.helpdesk_native.itsm_seed import _HD_ROLES
    _presets(db)
    role = db.query(Role).filter(Role.name == "Help Desk Requester").one()
    extra = Permission(name="admin:users:manage", resource="admin:users", action="manage")
    db.add(extra)
    db.flush()
    db.add(RolePermission(role_id=role.id, permission_id=extra.id))  # someone widened the preset
    db.flush()
    people.grant_hd_role(db, T, _user(db, "r@x").id, "requester", actor_id=None)
    names = {p.name for p in db.query(Permission).join(RolePermission, RolePermission.permission_id == Permission.id)
             .filter(RolePermission.role_id == role.id)}
    assert names == set(_HD_ROLES["Help Desk Requester"]["permissions"])


# ─── customer primary contact ────────────────────────────────────────────────
def _customer_with_contacts(db):
    c = HDCustomer(tenant_id=T, customer_name="Acme")
    mine = HDContact(tenant_id=T, first_name="Pat", email_id="pat@acme", mobile_no="0300")
    theirs = HDContact(tenant_id=OTHER, first_name="Eve", email_id="eve@other")
    db.add_all([c, mine, theirs])
    db.commit()
    return c, mine, theirs


def test_make_primary_sets_contact_membership_and_audits(db):
    c, mine, _ = _customer_with_contacts(db)
    people.customer_primary_contact(str(c.id), people.PrimaryBody(contact=str(mine.id)), db=db,
                                    current_user=ADMIN)
    db.rollback()
    row = people.list_customers(db, T)["customers"][0]
    assert row["primary_contact"] == str(mine.id)
    assert row["contacts"] == [{"contact": str(mine.id), "full_name": "Pat",
                                "email_id": "pat@acme", "is_manager": True}]
    assert db.query(HDCustomer).one().email_id == "pat@acme"
    assert _actions(db) == ["customer.primary_contact"]


def test_make_primary_refuses_another_tenants_contact(db):
    c, _, theirs = _customer_with_contacts(db)
    _raises(404, people.set_customer_primary_contact, db, T, str(c.id), str(theirs.id))
    assert db.query(HDCustomerMember).count() == 0


def test_customer_contact_add_and_remove_routes_audit(db):
    c, mine, _ = _customer_with_contacts(db)
    people.customer_add_contacts(str(c.id), people.AddContacts(contacts=[str(mine.id)]), db=db,
                                 current_user=ADMIN)
    people.customer_remove_contact(str(c.id), str(mine.id), db=db, current_user=ADMIN)
    db.rollback()
    assert _actions(db) == ["customer.contacts_add", "customer.contact_remove"]
    assert db.query(HDCustomerMember).count() == 0


# ─── holiday list: weekly offs + clear ───────────────────────────────────────
def test_weekly_off_and_clear_routes_fill_empty_and_audit(db, monkeypatch):
    monkeypatch.setattr(sla, "_recalculate_sla", lambda *a, **k: None)
    hl = HDServiceHolidayList(tenant_id=T, holiday_list_name="2024", weekly_off="Sunday",
                              from_date=date(2024, 1, 1), to_date=date(2024, 1, 31))
    db.add(hl)
    db.commit()
    res = sla.generate_weekly_off_ep(str(hl.id), db=db, current_user=ADMIN)
    assert res["total_holidays"] == 4  # Sundays 7, 14, 21, 28
    sla.clear_holidays_ep(str(hl.id), db=db, current_user=ADMIN)
    db.rollback()
    assert db.query(HDHoliday).count() == 0
    assert _actions(db) == ["holiday_list.weekly_off", "holiday_list.clear"]
    # another tenant's list is invisible
    _raises(404, sla.generate_weekly_off, db, OTHER, str(hl.id))


def test_weekly_off_needs_a_day_and_a_date_range(db):
    hl = HDServiceHolidayList(tenant_id=T, holiday_list_name="Bare")
    db.add(hl)
    db.commit()
    _raises(400, sla.generate_weekly_off, db, T, str(hl.id))


# ─── KB: move articles between categories ────────────────────────────────────
def _kb(db):
    a, b = HDArticleCategory(tenant_id=T, category_name="VPN"), HDArticleCategory(tenant_id=T, category_name="Email")
    db.add_all([a, b])
    db.flush()
    arts = [HDArticle(tenant_id=T, title=t, category_id=a.id) for t in ("Reset VPN", "VPN on Mac")]
    arts.append(HDArticle(tenant_id=T, title="Outlook", category_id=b.id))
    db.add_all(arts)
    db.commit()
    return a, b, arts


def test_move_reparents_skips_same_category_and_audits(db):
    a, b, (vpn1, _vpn2, outlook) = _kb(db)
    kb.r_move_to_category(kb.MoveBody(category=str(b.id), articles=[str(vpn1.id), str(outlook.id)]),
                          db=db, user=ADMIN)
    db.rollback()
    assert db.get(HDArticle, vpn1.id).category_id == b.id
    assert db.get(HDArticle, outlook.id).category_id == b.id  # already there: no "last article" error
    assert _actions(db) == ["kb.articles_move"]


def test_move_refuses_to_empty_a_category_and_names_it(db):
    a, b, (vpn1, vpn2, _) = _kb(db)
    err = _raises(400, kb.move_to_category, db, T, str(b.id), [str(vpn1.id), str(vpn2.id)])
    assert "VPN" in err.detail and "at least one" in err.detail


def test_move_ignores_other_tenants_articles(db):
    a, b, (vpn1, _, _) = _kb(db)
    foreign = HDArticle(tenant_id=OTHER, title="x", category_id=a.id)
    db.add(foreign)
    db.commit()
    kb.move_to_category(db, T, str(b.id), [str(foreign.id)])
    assert db.get(HDArticle, foreign.id).category_id == a.id
    _raises(404, kb.move_to_category, db, OTHER, str(b.id), [str(vpn1.id)])


# ─── contracts card on the asset page ────────────────────────────────────────
def test_contracts_for_asset_lists_only_this_tenants_contracts(db):
    asset = SimpleNamespace(id=7)  # sqlite does not enforce the grc_it_assets FK
    mine = Contract(tenant_id=T, reference="C-1", title="Switch support", kind="supplier")
    theirs = Contract(tenant_id=OTHER, reference="C-9", title="Other", kind="supplier")
    db.add_all([mine, theirs])
    db.flush()
    db.add_all([ContractAsset(tenant_id=T, contract_id=mine.id, asset_id=asset.id),
                ContractAsset(tenant_id=OTHER, contract_id=theirs.id, asset_id=asset.id)])
    db.commit()
    rows = contracts_service.contracts_for_asset(db, T, asset.id)
    assert [r["reference"] for r in rows] == ["C-1"]
    assert contracts_service.contracts_for_asset(db, T, asset.id + 1) == []


def test_categories_include_empty_only_on_request(db):
    a, b, _ = _kb(db)
    db.add(HDArticleCategory(tenant_id=T, category_name="Drafts only"))
    db.commit()
    assert kb.get_categories(db, T)["categories"] == []  # nothing published yet
    names = {c["category_name"] for c in kb.get_categories(db, T, include_empty=True)["categories"]}
    assert names == {"VPN", "Email", "Drafts only"}
    assert kb.get_categories(db, OTHER, include_empty=True)["categories"] == []
