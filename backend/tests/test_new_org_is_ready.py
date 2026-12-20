"""A new organization works right after registration, with no backend restart: its first user is an
Administrator and its Help Desk is filled (bank fresh-install test 2026-12-20)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-new-org-is-ready")

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import grc.main  # noqa: F401 - registers every module's tables
from grc import tenant_manager as tm
from grc.models import GRCUser, HDServiceCategory, Role, Tenant, UserRole
from grc.modules.helpdesk_native import itsm_seed
from grc.modules.platform_backup import router as backups
from grc.routers import admin_router


def _engine():
    return create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})


@pytest.fixture
def org(monkeypatch):
    """The real provisioning on two in-memory databases; only the (slow) framework/CIS seed is left out."""
    master, tenant = _engine(), _engine()
    Tenant.__table__.create(master)
    sessions = sessionmaker(bind=tenant)
    monkeypatch.setattr(tm, "MasterSession", sessionmaker(bind=master))
    monkeypatch.setattr(tm, "create_tenant_database", lambda slug: "cyber_" + slug)
    monkeypatch.setattr(tm, "drop_tenant_database", lambda slug: None)
    monkeypatch.setattr(tm, "get_tenant_engine", lambda slug: tenant)
    monkeypatch.setattr(tm, "open_tenant_session", lambda slug: sessions())
    monkeypatch.setattr(tm, "_seed_tenant_database", lambda session: None)

    def register():
        return tm.full_tenant_provisioning(
            slug="newbank", subdomain="newbank", org_name="New Bank", admin_username="first",
            admin_email="first@newbank.test", admin_password_hash="x", admin_display_name="First Admin")
    db = sessions()
    yield SimpleNamespace(register=register, db=db)
    db.close()


def test_first_user_is_an_administrator_and_may_open_backups(org):
    made = org.register()
    db = org.db
    link = db.query(UserRole).filter(UserRole.user_id == made["admin_user_id"]).one()
    role = db.get(Role, link.role_id)
    assert (role.name, role.is_system_role, role.tenant_id) == ("Administrator", True, made["tenant_id"])
    assert (link.tenant_id, link.source) == (made["tenant_id"], "registration")

    request = SimpleNamespace(state=SimpleNamespace(tenant_slug="newbank"))
    first = db.get(GRCUser, made["admin_user_id"])
    assert backups.require_tenant_admin(request, first, db) == "newbank"
    second = GRCUser(username="second", email="second@newbank.test", password_hash="x", is_active=True)
    db.add(second)
    db.commit()
    with pytest.raises(HTTPException) as denied:   # only the first user gets the role
        backups.require_tenant_admin(request, second, db)
    assert denied.value.status_code == 403

    admin_router._ensure_default_roles(db)         # opening Administration > Roles adds no second one
    assert db.query(Role).filter(Role.name == "Administrator").count() == 1


def test_help_desk_is_filled_without_a_restart(org):
    made = org.register()
    assert org.db.query(HDServiceCategory).filter(HDServiceCategory.tenant_id == made["tenant_id"]).count() > 0


def test_a_failing_help_desk_seed_does_not_undo_the_organization(org, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("seed broke")
    monkeypatch.setattr(itsm_seed, "seed_if_empty", boom)
    made = org.register()
    assert org.db.get(GRCUser, made["admin_user_id"]) is not None


def test_the_boot_switch_also_holds_for_a_new_organization(org, monkeypatch):
    monkeypatch.setenv("DISABLE_HELPDESK_DATA_SEED", "1")
    made = org.register()
    assert org.db.query(HDServiceCategory).filter(HDServiceCategory.tenant_id == made["tenant_id"]).count() == 0
