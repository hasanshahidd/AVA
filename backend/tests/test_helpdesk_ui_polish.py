"""ui-polish round 3: CMDB CI locations (picker value validated + audited, ticket
location prefilled from the affected CI, location delete guarded) and the long-text
fields that now store editor HTML (sanitized on save, old plain text untouched)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-ui-polish")

import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, GRCUser, HDConfigurationItem, HDKPI, HDLocation, HDMaintenanceSchedule, HDRequestItem, HDTicket,
    HDTicketActivity, HDTicketStatus, HDTicketTemplate, Tenant,
)
from grc.modules.helpdesk_native import (
    ai_assist, ai_assist_forms, assignment, catalogue_admin, change, cmdb_admin, governance_admin, kb_capture,
    locations as loc, maintenance, masters, sla, tickets,
)

ADMIN = SimpleNamespace(email="admin@x")
EVIL = '<p>Fix <b>it</b></p><script>alert(1)</script><img src="x" onerror="alert(2)">'


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, GRCUser, AuditLog, HDTicketStatus, HDTicket, HDTicketActivity, HDLocation, HDConfigurationItem,
              HDKPI, HDRequestItem, HDTicketTemplate, HDMaintenanceSchedule):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add(Tenant(id=1, name="Acme", slug="acme"))
    s.commit()
    monkeypatch.setattr(assignment, "auto_assign", lambda *a, **k: None)
    monkeypatch.setattr(sla, "recompute", lambda *a, **k: None)
    for fn in ("_notify", "_event", "_emit"):
        monkeypatch.setattr(tickets, fn, lambda *a, **k: None)
    yield s
    s.close()


def _loc(db, name, level="site", parent_id=None):
    return loc.create_location(loc.LocationIn(name=name, level=level, parent_id=parent_id), db=db, user=ADMIN, _=True)["id"]


def _audits(db, action):
    return [a for a in db.query(AuditLog).all() if a.action == action]


# ─── CI locations ─────────────────────────────────────────────────────────────
def test_ci_location_is_validated_and_audited(db):
    hq = _loc(db, "HQ")
    db.add(HDLocation(id=90, tenant_id=2, name="Theirs", level="site"))
    db.commit()
    ci_id = cmdb_admin.create_ci(cmdb_admin.CICreate(code="CI-1", name="Core switch", location_id=hq), db=db, user=ADMIN, _=True)["id"]
    assert db.get(HDConfigurationItem, ci_id).location_id == hq
    with pytest.raises(HTTPException) as e:  # another tenant's location
        cmdb_admin.update_ci(ci_id, cmdb_admin.CIUpdate(location_id=90), db=db, user=ADMIN, _=True)
    assert e.value.status_code == 400
    cmdb_admin.update_ci(ci_id, cmdb_admin.CIUpdate(location_id=None), db=db, user=ADMIN, _=True)
    assert db.get(HDConfigurationItem, ci_id).location_id is None
    rows = _audits(db, "ci.location")
    assert len(rows) == 2 and rows[-1].resource_id == ci_id


def test_inventory_managed_ci_location_stays_editable(db):
    hq = _loc(db, "HQ")
    ci = HDConfigurationItem(tenant_id=1, code="CI-2", name="srv", attributes={"ava": {"kind": "host"}})
    db.add(ci)
    db.commit()
    cmdb_admin.update_ci(ci.id, cmdb_admin.CIUpdate(location_id=hq), db=db, user=ADMIN, _=True)
    assert db.get(HDConfigurationItem, ci.id).location_id == hq
    with pytest.raises(HTTPException):  # sync-owned fields are still locked
        cmdb_admin.update_ci(ci.id, cmdb_admin.CIUpdate(name="renamed"), db=db, user=ADMIN, _=True)
    assert cmdb_admin._ci_row(db.get(HDConfigurationItem, ci.id))["location_id"] == hq


def test_ticket_location_prefilled_from_the_ci_only_when_it_has_none(db):
    hq, annex = _loc(db, "HQ"), _loc(db, "Annex")
    ci = HDConfigurationItem(tenant_id=1, code="CI-3", name="printer", location_id=hq)
    db.add(ci)
    db.commit()
    a = tickets.create_ticket(db, 1, {"subject": "jam", "ci_id": ci.id})["name"]
    b = tickets.create_ticket(db, 1, {"subject": "jam", "ci_id": ci.id, "location_id": annex})["name"]
    c = tickets.create_ticket(db, 1, {"subject": "later"})["name"]
    tickets.update(db, 1, c, {"ci_id": ci.id})
    d = tickets.create_ticket(db, 1, {"subject": "own", "location_id": annex})["name"]
    tickets.update(db, 1, d, {"ci_id": ci.id})
    got = {n: db.get(HDTicket, int(n)).location_id for n in (a, b, c, d)}
    assert got == {a: hq, b: annex, c: hq, d: annex}


def test_location_used_by_a_ci_cannot_be_deleted(db):
    hq = _loc(db, "HQ")
    db.add(HDConfigurationItem(tenant_id=1, code="CI-4", name="ap", location_id=hq))
    db.commit()
    with pytest.raises(HTTPException) as e:
        loc.delete_location(hq, db=db, user=ADMIN, _=True)
    assert "configuration item" in e.value.detail


# ─── rich long-text fields ─────────────────────────────────────────────────────
def _sched(**kw):
    base = dict(name="Patch", subject="Monthly patching", recurrence="daily", start_date=datetime(2026, 12, 1))
    return maintenance.ScheduleBody(**{**base, **kw})


def test_maintenance_description_is_sanitized_and_old_text_still_renders(db):
    data = maintenance._clean(db, 1, _sched(description=EVIL))
    assert "<script" not in data["description"] and "onerror" not in data["description"]
    assert "<b>it</b>" in data["description"]
    occ = datetime(2026, 12, 1, 9)
    rich = maintenance._description(SimpleNamespace(name="Patch", description=data["description"], checklist=None), occ)
    assert "<b>it</b>" in rich and "<script" not in rich
    old = maintenance._description(SimpleNamespace(name="Patch", description="a < b\nline 2", checklist="one\ntwo"), occ)
    assert "<p>a &lt; b<br>line 2</p>" in old and "<li>one</li><li>two</li>" in old  # checklist stays one per line


def test_template_kpi_and_request_item_descriptions_are_sanitized(db):
    vals = masters._clean_template(db, 1, {"template_name": "Laptop", "default_description": EVIL})
    assert "<script" not in vals["default_description"] and "<b>it</b>" in vals["default_description"]
    assert masters._clean_template(db, 1, {"template_name": "VPN", "default_description": "plain <text>"})[
        "default_description"] == "plain <text>"  # old plain text is never rewritten

    governance_admin.put_kpi(db, 1, governance_admin.KPIPut(process="incident", kpi="MTTR", definition=EVIL))
    assert "<script" not in db.query(HDKPI).one().definition

    catalogue_admin.create_request_item(db, 1, catalogue_admin.RequestItemCreate(code="RI-1", name="Monitor", description=EVIL))
    item = db.query(HDRequestItem).one()
    assert "<script" not in item.description
    catalogue_admin.update_request_item(db, 1, item.id, catalogue_admin.RequestItemUpdate(description="<p>new</p><iframe></iframe>"))
    assert db.get(HDRequestItem, item.id).description == "<p>new</p>"


def test_pir_lessons_are_sanitized(db):
    t = HDTicket(tenant_id=1, subject="chg", process="change", approval_state="review")
    db.add(t)
    db.commit()
    res = change.save_pir(db, 1, t.id, change.PirBody(outcome="successful", objectives_met=True, lessons_learned=EVIL), "a@x")
    assert "<script" not in res["pir"]["lessons_learned"]
    assert "<b>it</b>" in json.loads(db.get(HDTicket, t.id).pir)["lessons_learned"]


def test_rich_fields_have_room_for_formatting():
    big = "<p>" + "x" * 150_000 + "</p>"
    assert kb_capture.PublishBody(content=big).content == big  # was capped at 100k
    assert change.PirBody(outcome="failed", objectives_met=False, lessons_learned=big)
    with pytest.raises(ValidationError):
        governance_admin.KPIPut(process="incident", kpi="x", definition="y" * 2_000_000)


def test_ai_reads_the_text_of_rich_fields(db):
    spec = ai_assist_forms.FORMS["maintenance"]
    text, _ = ai_assist._clean(spec, {"description": "<p>Back up <b>the</b> DB</p>"}, {})
    assert text["description"] == "Back up the DB"
    db.add(HDRequestItem(tenant_id=1, code="RI-9", name="Laptop", description="<p>A <b>new</b> laptop</p>", enabled=True))
    db.commit()
    assert ai_assist_forms.portal_items(db, 1, {})[0][1] == "Laptop: A new laptop"
