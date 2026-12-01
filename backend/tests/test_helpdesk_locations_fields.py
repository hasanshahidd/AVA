"""Help Desk wave E: location tree + ticket location validation, typed custom fields
(required at create, type/option checks), change-freeze refusal (+ emergency bypass)
and change-calendar clash detection."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-wave-e")

import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, GRCUser, HDChangeFreeze, HDCIRelationship, HDCIRelationshipType, HDRelease, HDReleaseChange, HDCustomField, HDLocation, HDTicket, HDTicketCI, HDTicketStatus, HDTicketWorklog, Tenant,
    HDConfigurationItem,
)
from grc.modules.helpdesk_native import (
    approvals, assignment, change, change_calendar as cc, custom_fields as cf, locations as loc, sla, tickets,
)

ADMIN = SimpleNamespace(email="admin@x")
T0 = datetime(2026, 12, 1, 9, 0)
H = timedelta(hours=1)


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, GRCUser, HDTicketStatus, HDTicket, AuditLog, HDLocation, HDCustomField,
              HDChangeFreeze, HDTicketCI, HDTicketWorklog, HDRelease, HDReleaseChange,
              HDConfigurationItem,  # delete_location also checks CIs (ui-polish)
              HDCIRelationshipType, HDCIRelationship):  # the calendar walks the CMDB graph (r18)
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add(Tenant(id=1, name="Acme", slug="acme"))
    s.commit()
    # heavy collaborators of create_ticket: routing, SLA, mail, bells, integrations
    monkeypatch.setattr(assignment, "auto_assign", lambda *a, **k: None)
    monkeypatch.setattr(sla, "recompute", lambda *a, **k: None)
    monkeypatch.setattr(tickets, "_notify", lambda *a, **k: None)
    monkeypatch.setattr(tickets, "_event", lambda *a, **k: None)
    monkeypatch.setattr(tickets, "_emit", lambda *a, **k: None)
    yield s
    s.close()


def _new_loc(db, name, level, parent_id=None):
    return loc.create_location(loc.LocationIn(name=name, level=level, parent_id=parent_id),
                               db=db, user=ADMIN, _=True)["id"]


def _field(db, label, field_type, **kw):
    return cf.create_field(cf.FieldIn(label=label, field_type=field_type, **kw), db=db, user=ADMIN, _=True)["id"]


# ─── locations ───────────────────────────────────────────────────────────────
def test_location_tree_levels_and_path(db):
    hq = _new_loc(db, "HQ", "site")
    tower = _new_loc(db, "Tower B", "building", hq)
    floor = _new_loc(db, "Floor 3", "floor", tower)
    paths = {r["id"]: r["path"] for r in loc.list_locations(db=db, _=True)["locations"]}
    assert paths[floor] == "HQ › Tower B › Floor 3"

    for name, level, parent in [("X", "site", hq),          # a site has no parent
                                ("X", "building", None),    # a building needs a site
                                ("X", "building", tower),   # building under a building
                                ("X", "floor", hq),         # floor under a site
                                ("X", "floor", floor)]:     # floor under a floor
        with pytest.raises(HTTPException) as e:
            _new_loc(db, name, level, parent)
        assert e.value.status_code == 400
    with pytest.raises(HTTPException):  # duplicate sibling name
        _new_loc(db, "tower b", "building", hq)


def test_location_from_another_tenant_is_refused(db):
    db.add(HDLocation(id=50, tenant_id=2, name="Their HQ", level="site"))
    db.commit()
    with pytest.raises(HTTPException) as e:
        loc.validate_location(db, 1, 50)
    assert e.value.status_code == 400
    with pytest.raises(HTTPException):  # parent from another tenant
        _new_loc(db, "B", "building", 50)
    with pytest.raises(HTTPException):  # and at ticket create
        tickets.create_ticket(db, 1, {"subject": "x", "location_id": 50})
    assert db.query(HDTicket).count() == 0


def test_ticket_carries_location_path_and_delete_is_guarded(db, monkeypatch):
    hq = _new_loc(db, "HQ", "site")
    tower = _new_loc(db, "Tower B", "building", hq)
    name = tickets.create_ticket(db, 1, {"subject": "Printer", "location_id": tower})["name"]
    monkeypatch.setattr(tickets, "_origin_fields", lambda *a: {})        # vuln/integration lookups
    monkeypatch.setattr(tickets.sla_watch, "at_risk_ids", lambda *a: set())
    row = tickets.list_tickets(db, 1)["tickets"][0]
    assert (row["location_id"], row["location"]) == (tower, "HQ › Tower B")
    with pytest.raises(HTTPException):  # used by a ticket
        loc.delete_location(tower, db=db, user=ADMIN, _=True)
    with pytest.raises(HTTPException):  # has children
        loc.delete_location(hq, db=db, user=ADMIN, _=True)
    loc.set_ticket_location(name, loc.TicketLocationIn(location_id=None), db=db, user=ADMIN, _=True)
    assert loc.delete_location(tower, db=db, user=ADMIN, _=True)["ok"]


# ─── custom fields ───────────────────────────────────────────────────────────
def test_required_custom_fields_enforced_at_agent_create_only(db):
    ref = _field(db, "Asset tag", "text", required=True)
    agree = _field(db, "Confirmed", "checkbox", required=True)
    _field(db, "CAB note", "text", required=True, process="change")  # doesn't apply to incidents

    with pytest.raises(HTTPException) as e:
        tickets.create_ticket(db, 1, {"subject": "x"}, enforce_required_fields=True)
    assert "Asset tag" in e.value.detail and "Confirmed" in e.value.detail and "CAB note" not in e.value.detail
    with pytest.raises(HTTPException):  # an unticked required checkbox is still missing
        tickets.create_ticket(db, 1, {"subject": "x", "custom_fields": {str(ref): "A-1", str(agree): False}},
                              enforce_required_fields=True)

    name = tickets.create_ticket(db, 1, {"subject": "x", "custom_fields": {str(ref): " A-1 ", str(agree): True}},
                                 enforce_required_fields=True)["name"]
    assert json.loads(tickets._get_ticket(db, 1, name).custom_fields) == {str(ref): "A-1", str(agree): True}
    # portal / email intake don't render these fields, so they don't enforce
    assert tickets.create_ticket(db, 1, {"subject": "from portal"})["ok"]


def test_custom_field_type_and_option_validation(db):
    n = _field(db, "Units", "number")
    s = _field(db, "Site", "select", options=["Karachi", "Lahore"])
    d = _field(db, "Due", "date")
    c = _field(db, "VIP", "checkbox")
    t = _field(db, "Note", "text")
    chg = _field(db, "Window", "text", process="change")

    ok = cf.clean_values(db, 1, "incident", {str(n): "3", s: "Lahore", str(d): "2026-12-01", str(c): True})
    assert ok == {str(n): 3, str(s): "Lahore", str(d): "2026-12-01", str(c): True}
    assert cf.clean_values(db, 1, "incident", {str(n): 2.5, str(t): "  "}) == {str(n): 2.5}  # blank text dropped

    for bad in ({str(n): "abc"}, {str(n): True}, {str(s): "Quetta"}, {str(d): "01/12/2026"},
                {str(c): "yes"}, {str(t): 5}, {str(t): "x" * 2001}, {"999": "x"}, {str(chg): "x"}, ["x"]):
        with pytest.raises(HTTPException) as e:
            cf.clean_values(db, 1, "incident", bad)
        assert e.value.status_code == 400, bad

    with pytest.raises(HTTPException):  # a select needs options
        _field(db, "Empty", "select", options=[" "])


def test_ticket_custom_field_update_merges_and_keeps_required(db):
    req = _field(db, "Asset tag", "text", required=True)
    opt = _field(db, "Note", "text")
    name = tickets.create_ticket(db, 1, {"subject": "x", "custom_fields": {str(req): "A-1"}},
                                 enforce_required_fields=True)["name"]
    cf.set_ticket_values(name, cf.TicketValuesIn(values={str(opt): "hi"}), db=db, user=ADMIN, _=True)
    assert cf.detail_block(db, 1, tickets._get_ticket(db, 1, name))["values"] == {str(req): "A-1", str(opt): "hi"}
    with pytest.raises(HTTPException):
        cf.set_ticket_values(name, cf.TicketValuesIn(values={str(req): ""}), db=db, user=ADMIN, _=True)


# ─── change freeze ───────────────────────────────────────────────────────────
def _change(db, change_type="normal", state="draft", start=T0, end=T0 + 2 * H, ci_id=None, bs_id=None):
    t = HDTicket(tenant_id=1, subject=f"chg {change_type}", process="change", change_type=change_type,
                 approval_state=state, planned_start=start, planned_end=end, ci_id=ci_id,
                 business_service_id=bs_id, raised_by="dev@x",
                 implementation_plan="<p>patch</p>", backout_plan="<p>restore</p>")  # submit needs both
    db.add(t)
    db.commit()
    return t


def _freeze(db, start=T0 + H, end=T0 + 30 * H):
    cc.create_freeze(cc.FreezeIn(name="Year-end", start_at=start, end_at=end), db=db, user=ADMIN, _=True)


def test_submit_and_schedule_refused_inside_a_freeze(db):
    _freeze(db)
    draft = _change(db)
    with pytest.raises(HTTPException) as e:
        change.submit_and_route(db, 1, draft.id, "dev@x")
    assert e.value.status_code == 400 and "Year-end" in e.value.detail
    db.refresh(draft)
    assert draft.approval_state == "draft"

    approved = _change(db, state="approved", start=None, end=None)
    with pytest.raises(HTTPException):
        change.schedule_change(approved.id, change.ScheduleBody(planned_start=T0 + 5 * H, planned_end=T0 + 6 * H),
                               db=db, current_user=ADMIN, _=True)
    # outside the freeze: fine; touching its edge is not an overlap
    r = change.schedule_change(approved.id, change.ScheduleBody(planned_start=T0 - 3 * H, planned_end=T0 + H),
                               db=db, current_user=ADMIN, _=True)
    assert r["ok"]
    db.refresh(approved)
    assert approved.approval_state == "scheduled"


def test_emergency_change_bypasses_the_freeze(db, monkeypatch):
    _freeze(db)
    monkeypatch.setattr(approvals, "requirements_for_change", lambda *a, **k: None)  # auto-approve path
    em = _change(db, change_type="Emergency")
    assert change.submit_and_route(db, 1, em.id, "dev@x")["approval_state"] == "approved"
    cc.check_freeze(db, 1, em, T0 + 2 * H, T0 + 3 * H)  # no raise


# ─── clash detection ─────────────────────────────────────────────────────────
def test_calendar_flags_overlapping_changes_on_the_same_ci_or_service(db):
    a = _change(db, ci_id=7)
    b = _change(db, start=T0 + H, end=T0 + 3 * H, ci_id=7)              # overlaps a, same CI
    c = _change(db, start=T0 + H, end=T0 + 3 * H, ci_id=8)              # overlaps, other CI
    d = _change(db, start=T0 + 2 * H, end=T0 + 4 * H, ci_id=7)          # touches a's end only, overlaps b
    e = _change(db, state="cancelled", ci_id=7)                          # cancelled never clashes
    f = _change(db, start=T0 + 10 * H, end=T0 + 11 * H, bs_id=3)
    g = _change(db, start=T0 + 10 * H, end=T0 + 12 * H, ci_id=9)
    db.add(HDTicketCI(tenant_id=1, ticket_id=f.id, ci_id=9))             # impacted CI shared with g
    db.add(HDTicket(tenant_id=2, subject="other tenant", process="change", planned_start=T0,
                    planned_end=T0 + 2 * H, ci_id=7))
    db.commit()

    out = cc.calendar(db, 1, T0 - 24 * H, T0 + 48 * H)
    got = {r["name"]: r["clashes_with"] for r in out["changes"]}
    assert len(got) == 7  # tenant 2 excluded
    assert got[str(a.id)] == [str(b.id)]
    assert sorted(got[str(b.id)]) == sorted([str(a.id), str(d.id)])
    assert got[str(c.id)] == [] and got[str(e.id)] == []
    assert got[str(f.id)] == [str(g.id)] and got[str(g.id)] == [str(f.id)]
    # a range that ends before the later changes leaves them out
    assert {r["name"] for r in cc.calendar(db, 1, T0 - 24 * H, T0 + 5 * H)["changes"]} == \
        {str(x.id) for x in (a, b, c, d, e)}
