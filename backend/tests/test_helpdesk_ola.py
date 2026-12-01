"""r18 (Halo row 42): OLA targets and OLA / underpinning-contract legs. Legs start, pause, answer and stop
with the ticket (through the real before_flush listener), use the SLA engine's business hours and holidays,
UC legs come from supplier contracts, the pre-breach warning bells the team once per level, the reports
equal their drill list, the admin endpoints are settings-gated, audited and tenant-isolated.
In-memory SQLite, a fake clock for the listener."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-ola")

from datetime import date, datetime, time, timedelta

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    Base, GRCUser, HDDepartment, HDHoliday, HDOLALeg, HDOLATarget, HDServiceDay, HDServiceHolidayList,
    HDServiceLevelAgreement, HDTicket, HDTicketActivity, HDTicketPriority, Team, Tenant,
)
from grc.modules.contracts import service as contracts
from grc.modules.contracts.models import Contract
from grc.modules.helpdesk_native import common, itsm_seed, ola, sla, std_reports
from grc.modules.helpdesk_native import router as hd_router
from grc.routers import reporting_router as rr

T = 1
MON = datetime(2026, 11, 30, 10, 0)  # a Monday
_PREFIXES = ("grc_hd_", "grc_team", "grc_users", "grc_tenants", "grc_roles", "grc_permissions",
             "grc_role_permissions", "grc_user_roles", "grc_workflow_notifications", "grc_audit_logs",
             "grc_contract")  # grc_contracts + grc_contract_assets


class Clock:
    now = MON

    @classmethod
    def utcnow(cls):
        return cls.now


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setenv("HD_SLA_TIMEZONE", "UTC")
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine, tables=[t for n, t in Base.metadata.tables.items() if n.startswith(_PREFIXES)])
    s = sessionmaker(bind=engine)()
    s.add_all([Tenant(id=T, name="Bank", slug="bank"), Tenant(id=2, name="Other", slug="other")])
    s.add(GRCUser(id=7, username="lead", email="lead@bank", password_hash="x"))
    s.commit()
    Clock.now = MON
    monkeypatch.setattr(ola, "datetime", Clock)
    monkeypatch.setattr(ola, "tenant_id", lambda _db: T)
    s.audits = []
    monkeypatch.setattr(ola, "hd_audit", lambda *a, **k: s.audits.append(k["action"]))
    yield s
    s.close()


def _setup(db, *, calendar=None):
    desk = Team(tenant_id=T, name="Service Desk", lead_user_id=7)
    net = Team(tenant_id=T, name="Network")
    p2 = HDTicketPriority(tenant_id=T, name="P2 – High", level="High", code="P2", rank=2)
    db.add_all([desk, net, p2])
    db.flush()
    db.add(HDOLATarget(tenant_id=T, team_id=desk.id, priority_id=p2.id, response_minutes=60, resolve_minutes=240,
                       calendar_sla_id=calendar))
    db.commit()
    return desk, net, p2


def _ticket(db, **kw):
    t = HDTicket(**{"tenant_id": T, "subject": "VPN down", "process": "incident", "status_category": "Open", **kw})
    db.add(t)
    db.commit()
    return t


def _at(db, minutes, **changes):
    """Move the clock to MON + minutes, change the ticket, commit (the listener runs on the flush)."""
    Clock.now = MON + timedelta(minutes=minutes)
    t = changes.pop("t")
    for k, v in changes.items():
        setattr(t, k, v)
    db.commit()


def _legs(db, t):
    return db.query(HDOLALeg).filter(HDOLALeg.ticket_id == t.id).order_by(HDOLALeg.id).all()


# ─── the clock ───────────────────────────────────────────────────────────────
def test_leg_starts_pauses_answers_and_stops_on_reassign(db):
    desk, net, p2 = _setup(db)
    t = _ticket(db, agent_group_id=desk.id, priority_id=p2.id)
    (leg,) = _legs(db, t)
    assert (leg.kind, leg.team_id, leg.started_at) == ("ola", desk.id, MON)
    assert (leg.response_due, leg.resolve_due) == (MON + timedelta(hours=1), MON + timedelta(hours=4))
    assert ola.state(leg, MON) == "running"

    _at(db, 30, t=t, status_category="Paused")  # the SLA's hold rule
    assert leg.paused_since == MON + timedelta(minutes=30) and ola.state(leg, MON + timedelta(hours=9)) == "paused"
    _at(db, 90, t=t, status_category="Open")
    assert leg.paused_since is None and leg.paused_secs == 3600
    assert leg.resolve_due == MON + timedelta(hours=5) and leg.response_due == MON + timedelta(hours=2)

    _at(db, 100, t=t, last_agent_response=MON + timedelta(minutes=100))
    assert leg.responded_at == MON + timedelta(minutes=100)

    _at(db, 120, t=t, agent_group_id=net.id)  # Network has no target: the desk's leg stops, none starts
    assert (leg.stopped_at, leg.stop_reason, leg.result) == (MON + timedelta(hours=2), "reassigned", "met")
    assert len(_legs(db, t)) == 1

    db.add(HDOLATarget(tenant_id=T, team_id=net.id, resolve_minutes=30))  # any priority
    db.commit()
    _at(db, 130, t=t, agent_group_id=desk.id)
    _at(db, 140, t=t, agent_group_id=net.id)
    legs = _legs(db, t)
    assert [(x.team_id, x.stop_reason) for x in legs] == [(desk.id, "reassigned"), (desk.id, "reassigned"),
                                                          (net.id, None)]
    _at(db, 200, t=t, status_category="Resolved")
    assert (legs[-1].stop_reason, legs[-1].result) == ("resolved", "breached")  # 60 min against a 30 min target


def test_a_late_leg_is_breached_and_an_escalation_says_so(db):
    desk, net, p2 = _setup(db)
    db.add(HDOLATarget(tenant_id=T, team_id=net.id, resolve_minutes=600))
    db.commit()
    t = _ticket(db, agent_group_id=desk.id, priority_id=p2.id)
    (leg,) = _legs(db, t)
    assert ola.state(leg, MON + timedelta(minutes=61)) == "breached"  # no reply inside the hour
    Clock.now = MON + timedelta(hours=5)
    t.agent_group_id = net.id
    db.add(HDTicketActivity(tenant_id=T, ticket_id=t.id, action="SLA escalation L2: resolution SLA breached"))
    db.commit()
    assert (leg.stop_reason, leg.result) == ("escalated", "breached")
    assert _legs(db, t)[-1].team_id == net.id and _legs(db, t)[-1].stopped_at is None


def test_pending_approval_pauses_and_merge_stops(db):
    desk, _net, p2 = _setup(db)
    t = _ticket(db, agent_group_id=desk.id, priority_id=p2.id)
    _at(db, 10, t=t, approval_state="pending_approval")
    (leg,) = _legs(db, t)
    assert leg.paused_since == MON + timedelta(minutes=10)
    _at(db, 20, t=t, is_merged=True)
    assert (leg.stop_reason, leg.paused_since, leg.paused_secs) == ("merged", None, 600)


def test_business_hours_and_holidays_are_the_sla_engines(db, monkeypatch):
    hl = HDServiceHolidayList(tenant_id=T, holiday_list_name="PK 2026")
    hl.holidays = [HDHoliday(holiday_date=date(2026, 12, 1), description="Bank holiday")]  # the Tuesday
    pol = HDServiceLevelAgreement(tenant_id=T, service_level="Office hours", enabled=True, holiday_list=hl)
    pol.service_days = [HDServiceDay(workday=d, start_time=time(9), end_time=time(17))
                        for d in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")]
    db.add(pol)
    db.commit()
    calls = []
    real = sla._calc_time
    monkeypatch.setattr(sla, "_calc_time", lambda *a, **k: calls.append(a) or real(*a, **k))
    desk, _net, p2 = _setup(db, calendar=pol.id)
    Clock.now = datetime(2026, 11, 30, 16, 0)
    t = _ticket(db, agent_group_id=desk.id, priority_id=p2.id)
    (leg,) = _legs(db, t)
    # 4h: Mon 16-17, Tue is a holiday, Wed 09-12
    assert leg.resolve_due == datetime(2026, 12, 2, 12, 0)
    assert leg.response_due == datetime(2026, 11, 30, 17, 0)
    assert calls, "the dues come from sla._calc_time"
    # paused Mon 16:30 -> Tue 16:00 holds only Monday's last half hour (Tuesday is the holiday)
    Clock.now = datetime(2026, 11, 30, 16, 30)
    t.status_category = "Paused"
    db.commit()
    Clock.now = datetime(2026, 12, 1, 16, 0)
    t.status_category = "Open"
    db.commit()
    assert leg.paused_secs == 1800 and leg.resolve_due == datetime(2026, 12, 2, 12, 30)


def test_uc_leg_runs_while_a_supplier_contract_covers_the_ticket(db):
    desk, _net, p2 = _setup(db)
    dept = HDDepartment(tenant_id=T, name="Treasury")
    db.add(dept)
    db.flush()
    c = contracts.build_contract(db, T, {"reference": "AMC-1", "title": "Core switch AMC", "kind": "supplier",
                                         "supplier_name": "Cisco", "uc_response_minutes": "30",
                                         "uc_resolve_minutes": "480"})
    c.department_id = dept.id  # covers Treasury's tickets
    db.commit()
    t = _ticket(db, agent_group_id=desk.id, priority_id=p2.id, department_id=dept.id)
    uc = next(x for x in _legs(db, t) if x.kind == "uc")
    assert (uc.contract_id, uc.resolve_due) == (c.id, MON + timedelta(hours=8))
    view = {v["kind"]: v for v in sla.compute_sla_block(db, t)["legs"]}
    assert view["uc"]["party"] == "Cisco (AMC-1)" and view["ola"]["party"] == "Service Desk"
    assert view["uc"]["due_label"] == "Respond by" and view["uc"]["state"] == "running"
    _at(db, 60, t=t, department_id=None)
    assert uc.stop_reason == "coverage_ended"


def test_uc_targets_are_validated_on_the_contract(db):
    with pytest.raises(ValueError, match="Only a supplier"):
        contracts.build_contract(db, T, {"reference": "C-9", "title": "x", "kind": "customer", "customer_id": None,
                                         "uc_resolve_minutes": 60})
    with pytest.raises(ValueError, match="1 to"):
        contracts.build_contract(db, T, {"reference": "C-8", "title": "x", "kind": "supplier",
                                         "supplier_name": "Dell", "uc_resolve_minutes": 0})
    other = HDServiceLevelAgreement(tenant_id=2, service_level="Theirs")
    db.add(other)
    db.flush()
    with pytest.raises(ValueError, match="working hours"):
        contracts.build_contract(db, T, {"reference": "C-7", "title": "x", "kind": "supplier",
                                         "supplier_name": "Dell", "uc_resolve_minutes": 60,
                                         "uc_calendar_sla_id": other.id})


# ─── warnings ────────────────────────────────────────────────────────────────
def test_breach_warning_bells_the_team_once_per_level(db, monkeypatch):
    desk, _net, p2 = _setup(db)
    sent = []
    monkeypatch.setattr("grc.modules.helpdesk_native.notify.notify_users", lambda *a, **k: sent.append(k))
    t = _ticket(db, agent_group_id=desk.id, priority_id=p2.id, assigned_agent="a@bank")
    assert ola.send_warnings(db, T, MON + timedelta(minutes=30)) == 0
    assert ola.send_warnings(db, T, MON + timedelta(minutes=46)) == 1  # 76% of the hour to respond
    assert sent[0]["user_ids"] == [7] and sent[0]["emails"] == ["a@bank"] and sent[0]["event"] == "sla_warning"
    assert "Service Desk" in sent[0]["message"] and sent[0]["ticket_id"] == t.id
    assert ola.send_warnings(db, T, MON + timedelta(minutes=50)) == 0  # level 1 already sent
    assert ola.send_warnings(db, T, MON + timedelta(minutes=55)) == 1  # level 2
    _at(db, 56, t=t, status_category="Paused")
    assert ola.send_warnings(db, T, MON + timedelta(minutes=200)) == 0  # a paused leg doesn't warn


# ─── reports ─────────────────────────────────────────────────────────────────
def test_reports_equal_their_drill_list(db):
    desk, net, p2 = _setup(db)
    db.add(HDOLATarget(tenant_id=T, team_id=net.id, resolve_minutes=30))
    db.commit()
    a = _ticket(db, agent_group_id=desk.id, priority_id=p2.id)
    _at(db, 300, t=a, agent_group_id=net.id)  # desk breached (no reply in an hour)
    _at(db, 310, t=a, status_category="Resolved", resolution_date=MON + timedelta(minutes=310),
        resolution_by=MON + timedelta(minutes=100), agreement_status="Failed")  # the SLA breached too
    Clock.now = MON
    b = _ticket(db, agent_group_id=desk.id, priority_id=p2.id)
    _at(db, 5, t=b, last_agent_response=MON + timedelta(minutes=5))
    _at(db, 10, t=b, status_category="Resolved", resolution_date=MON + timedelta(minutes=10))
    rows = db.query(HDTicket).all()
    now = MON + timedelta(hours=8)
    legs = std_reports.ola_legs(db, rows, now)
    summary = std_reports.ola_by_team_month(db, rows, now)
    for r in summary:
        drill = [x for x in legs if (x["month"], x["kind"], x["party"]) == (r["month"], r["kind"], r["party"])]
        assert r["legs"] == len(drill)
        assert r["met"] == sum(x["result"] == "Met" for x in drill)
        assert r["breached"] == sum(x["result"] == "Breached" for x in drill)
        assert r["caused_sla_breach"] == sum(x["caused_sla_breach"] for x in drill)
    by = {r["party"]: r for r in summary}
    assert (by["Service Desk"]["met"], by["Service Desk"]["breached"], by["Service Desk"]["caused_sla_breach"]) == (1, 1, 1)
    assert by["Service Desk"]["met_pct"] == 50.0 and by["Network"]["breached"] == 0
    for key, out in (("hd_std_ola", summary), ("hd_std_ola_legs", legs)):
        assert all(list(r) == [c for c, _ in rr._HD_STD[key][1]] for r in out)
    assert set(std_reports.BUILDERS) == set(rr._HD_STD)


# ─── admin: CRUD, validation, RBAC, tenant isolation ─────────────────────────
def _body(**kw):
    return ola.OLATargetIn(**kw)


def test_admin_crud_validation_and_audit(db):
    desk, net, p2 = _setup(db)
    user = db.get(GRCUser, 7)
    got = ola.list_targets(db=db, _=True)
    assert got["targets"][0]["team"] == "Service Desk" and got["targets"][0]["calendar"] == "Round the clock"
    assert {x["name"] for x in got["teams"]} == {"Service Desk", "Network"} and got["priorities"][0]["name"] == "P2 – High"
    oid = ola.create_target(_body(team_id=net.id, resolve_minutes=120), db=db, user=user, _=True)["id"]
    ola.update_target(oid, _body(team_id=net.id, response_minutes=15, resolve_minutes=90), db=db, user=user, _=True)
    row = next(x for x in ola.list_targets(db=db, _=True)["targets"] if x["id"] == oid)
    assert (row["priority"], row["response_minutes"], row["resolve_minutes"]) == ("Any priority", 15, 90)
    ola.delete_target(oid, db=db, user=user, _=True)
    assert db.query(HDOLATarget).count() == 1
    assert db.audits == ["ola_target.create", "ola_target.update", "ola_target.delete"]


@pytest.mark.parametrize("bad, code", [
    ({"resolve_minutes": None}, 400),
    ({"response_minutes": 300, "resolve_minutes": 60}, 400),
    ({"priority_id": "same"}, 409),
])
def test_bad_input_is_refused(db, bad, code):
    desk, _net, p2 = _setup(db)
    body = {"team_id": desk.id, "resolve_minutes": 60, **bad}
    if body.get("priority_id") == "same":
        body["priority_id"] = p2.id
    with pytest.raises(HTTPException) as e:
        ola.create_target(_body(**body), db=db, user=db.get(GRCUser, 7), _=True)
    assert e.value.status_code == code


def test_out_of_range_minutes_fail_validation():
    for v in (0, ola.MAX_MINUTES + 1):
        with pytest.raises(ValidationError):
            ola.OLATargetIn(team_id=1, resolve_minutes=v)


def test_settings_permissions_gate_the_admin_endpoints():
    def deps(path, method):
        for r in hd_router.helpdesk_native_router.routes:
            if r.path == path and method in r.methods:
                return {d.call for d in r.dependant.dependencies}
        raise AssertionError(f"no route {method} {path}")
    assert common.require_settings_view in deps("/helpdesk/ola-targets", "GET")
    for path, method in (("/helpdesk/ola-targets", "POST"), ("/helpdesk/ola-targets/{oid}", "PUT"),
                         ("/helpdesk/ola-targets/{oid}", "DELETE")):
        d = deps(path, method)
        assert common.require_settings_manage in d and common.require_view not in d


def test_tenant_isolation(db):
    desk, _net, p2 = _setup(db)
    theirs = Team(tenant_id=2, name="Their team")
    db.add(theirs)
    db.flush()
    other = HDOLATarget(tenant_id=2, team_id=theirs.id, resolve_minutes=5)
    db.add(other)
    db.commit()
    user = db.get(GRCUser, 7)
    assert [x["team"] for x in ola.list_targets(db=db, _=True)["targets"]] == ["Service Desk"]
    assert "Their team" not in {x["name"] for x in ola.list_targets(db=db, _=True)["teams"]}
    for call in (lambda: ola.update_target(other.id, _body(team_id=desk.id, resolve_minutes=9), db=db, user=user, _=True),
                 lambda: ola.delete_target(other.id, db=db, user=user, _=True)):
        with pytest.raises(HTTPException) as e:
            call()
        assert e.value.status_code == 404
    with pytest.raises(HTTPException) as e:  # another tenant's team can't be given a target
        ola.create_target(_body(team_id=theirs.id, resolve_minutes=9), db=db, user=user, _=True)
    assert e.value.status_code == 400
    # a target only ever times its own tenant's tickets
    assert ola.target_for(db, T, theirs.id, None) is None
    mine = _ticket(db, agent_group_id=desk.id, priority_id=p2.id)
    _ticket(db, tenant_id=2, agent_group_id=theirs.id)
    assert std_reports.ola_legs(db, [mine], MON)[0]["party"] == "Service Desk"
    assert len(std_reports.ola_legs(db, [mine], MON)) == 1


def test_boot_heal_creates_the_tables_and_contract_columns():
    assert {"grc_hd_ola_target", "grc_hd_ola_leg"} <= {m.__tablename__ for m in itsm_seed._ITSM_MODELS}
    assert {"uc_response_minutes", "uc_resolve_minutes", "uc_calendar_sla_id"} <= {
        c for c, _ in itsm_seed._CONTRACT_ALTER_COLUMNS}
    assert {"uc_response_minutes", "uc_resolve_minutes", "uc_calendar_sla_id"} <= set(Contract.__table__.c.keys())


def test_a_db_without_the_leg_table_is_left_alone():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    HDTicket.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add(HDTicket(tenant_id=T, subject="x", agent_group_id=1, status_category="Open"))
    s.commit()  # no OLA table: the listener stays out of the way
    assert s.query(HDTicket).count() == 1
