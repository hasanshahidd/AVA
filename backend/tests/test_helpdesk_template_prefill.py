"""Help Desk ticket templates: every New-ticket pre-fill value is editable in Settings,
validated against this tenant (department, team, catalogue category), audited, and
round-trips through GET /helpdesk/request-templates (what the New ticket form reads)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-template-prefill")

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, GRCUser, HDDepartment, HDTicketTemplate, HDTicketTemplateField, Team, Tenant,
)
from grc.modules.helpdesk_native import masters, request_templates

ADMIN = SimpleNamespace(email="admin@x")
FULL = dict(
    template_name="VPN access", process="service_request", default_subject="Need VPN access",
    default_description="Please grant VPN.", default_category="Network", default_subcategory="VPN",
    default_impact="low", default_urgency="high", icon="shield", about="for remote staff",
)


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, GRCUser, Team, HDDepartment, HDTicketTemplate, HDTicketTemplateField, AuditLog):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([Tenant(id=1, name="Acme", slug="acme"), Tenant(id=2, name="Other", slug="other")])
    s.add_all([
        Team(id=10, tenant_id=1, name="Network Ops", is_active=True),
        Team(id=11, tenant_id=1, name="Retired", is_active=False),
        Team(id=20, tenant_id=2, name="Their team", is_active=True),
        HDDepartment(id=5, tenant_id=1, name="IT"),
        HDDepartment(id=6, tenant_id=2, name="Their IT"),
    ])
    s.commit()
    yield s
    s.close()


def _create(db, **kw):
    return masters.create_ticket_template(masters.TemplateBody(**kw), db=db, user=ADMIN, _=True)["id"]


def _update(db, tpid, **kw):
    return masters.update_ticket_template(tpid, masters.TemplateBody(**kw), db=db, user=ADMIN, _=True)


def _new_ticket_view(db):
    # the exact read the New ticket form (and the portal fallback) uses
    return {t["id"]: t for t in request_templates.list_request_templates(None, None, db, True)["templates"]}


def _actions(db):
    return [a.action for a in db.query(AuditLog).order_by(AuditLog.id).all()]


def test_create_with_full_prefill_round_trips_to_new_ticket(db):
    tpid = _create(db, **FULL, department_id=5, default_team_id=10)
    t = _new_ticket_view(db)[tpid]
    for k, v in FULL.items():
        if k != "about":  # admin note: Settings list only
            assert t[k] == v, k
    assert (t["department_id"], t["department"]) == (5, "IT")
    assert (t["default_team_id"], t["default_team"]) == (10, "Network Ops")

    row = next(r for r in masters.list_ticket_templates(db=db, _=True)["ticket_templates"] if r["id"] == tpid)
    assert row["name"] == str(tpid) and row["about"] == "for remote staff" and row["enabled"] is True

    assert _actions(db) == ["ticket_template.create"]
    snap = db.query(AuditLog).one().changes["snapshot"]["after"]
    assert snap["default_team_id"] == 10 and snap["default_description_chars"] == len("Please grant VPN.")


def test_update_is_partial_null_clears_and_is_audited(db):
    tpid = _create(db, **FULL, department_id=5, default_team_id=10)
    _update(db, tpid, default_team_id=None, default_impact="high", default_subject="  VPN please  ")
    t = _new_ticket_view(db)[tpid]
    assert t["default_team_id"] is None and t["default_team"] is None
    assert t["default_impact"] == "high" and t["default_subject"] == "VPN please"
    assert t["default_category"] == "Network" and t["department_id"] == 5  # untouched

    assert _actions(db) == ["ticket_template.create", "ticket_template.update"]
    snap = db.query(AuditLog).order_by(AuditLog.id.desc()).first().changes["snapshot"]
    assert set(snap["changed_fields"]) == {"default_team_id", "default_impact", "default_subject"}


def test_disabled_template_leaves_new_ticket_but_stays_in_settings(db):
    tpid = _create(db, **FULL)
    _update(db, tpid, enabled=False)
    assert tpid not in _new_ticket_view(db)
    assert any(r["id"] == tpid for r in masters.list_ticket_templates(db=db, _=True)["ticket_templates"])


@pytest.mark.parametrize("kw, msg", [
    ({"default_team_id": 20}, "Team not found"),             # another tenant's team
    ({"default_team_id": 999}, "Team not found"),
    ({"default_team_id": 11}, "Team is inactive"),
    ({"department_id": 6}, "Department not found"),          # another tenant's department
    ({"default_category": "Plumbing"}, "Unknown category"),
    ({"default_category": "Network", "default_subcategory": "Laptop"}, "is not under"),
    ({"default_category": None, "default_subcategory": "VPN"}, "is not under"),
    ({"template_name": "   "}, "Template name is required"),
])
def test_create_rejects_bad_references(db, kw, msg):
    with pytest.raises(HTTPException) as e:
        _create(db, **{**FULL, **kw})
    assert e.value.status_code == 400 and msg in e.value.detail
    assert db.query(HDTicketTemplate).count() == 0 and _actions(db) == []


def test_update_validates_the_merged_values(db):
    tpid = _create(db, **FULL)
    with pytest.raises(HTTPException):  # VPN stays, so the new category no longer fits it
        _update(db, tpid, default_category="Hardware")
    with pytest.raises(HTTPException):
        _update(db, tpid, default_team_id=20)
    _create(db, template_name="Second")
    with pytest.raises(HTTPException) as e:
        _update(db, tpid, template_name="Second")
    assert "already exists" in e.value.detail


@pytest.mark.parametrize("kw", [
    {"default_subject": "x" * 256},
    {"template_name": "x" * 141},
    {"default_impact": "critical"},
    {"process": "bogus"},
    {"process": "question"},  # the New ticket form has no question form
    {"icon": "<script>"},
])
def test_schema_rejects_oversized_or_unknown_values(kw):
    with pytest.raises(ValidationError):
        masters.TemplateBody(**kw)


def test_tenant_isolation(db):
    db.add(HDTicketTemplate(id=77, tenant_id=2, template_name="Theirs", default_subject="secret"))
    db.commit()
    assert 77 not in _new_ticket_view(db)
    assert all(r["id"] != 77 for r in masters.list_ticket_templates(db=db, _=True)["ticket_templates"])
    for call in (lambda: _update(db, 77, default_subject="mine"),
                 lambda: masters.delete_ticket_template(77, db=db, user=ADMIN, _=True)):
        with pytest.raises(HTTPException) as e:
            call()
        assert e.value.status_code == 404
    assert db.get(HDTicketTemplate, 77).default_subject == "secret"


def test_delete_is_audited_and_default_is_protected(db):
    tpid = _create(db, **FULL)
    masters.delete_ticket_template(tpid, db=db, user=ADMIN, _=True)
    assert db.query(HDTicketTemplate).count() == 0
    assert _actions(db)[-1] == "ticket_template.delete"
    did = _create(db, template_name="Default")
    with pytest.raises(HTTPException):
        masters.delete_ticket_template(did, db=db, user=ADMIN, _=True)
