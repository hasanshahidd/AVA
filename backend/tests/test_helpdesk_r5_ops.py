"""Round-5 "ops" bank-RFP gaps: NMS recovery resolves its ticket (system resolution through a
state machine that forbids New -> Resolved), API keys route NMS tickets to a team; named public
holidays push SLA deadlines; assignment only picks people whose role can work tickets; the
routing-setup checklist; the eight Help Desk standard reports (in step with their datasets,
team-scoped). In-memory SQLite, real Help Desk code; mail / outbound events / AI are stubbed."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-r5-ops")

import json
from datetime import datetime, time, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, Base, GRCUser, HDAgent, HDAgentStatus, HDDepartment, HDServiceDay, HDServiceHolidayList,
    HDServiceLevelAgreement, HDServiceLevelPriority, HDSettings, HDStateTransition, HDSupportGroupMap, HDTicket,
    HDTicketActivity, HDTicketComment, HDTicketPriority, HDTicketStatus, ITAsset, Role, Team, TeamMember, Tenant,
    UserRole,
)
from grc.modules.contracts.models import Contract
from grc.modules.helpdesk_native import (
    assignment, holidays, people, routing_setup, std_reports, team_scope, tickets, workable,
)
from grc.modules.itsm_integrations import service as S
from grc.routers import reporting_router as rr

from hd_roles import grant_ticket_role, ticket_role

T = 1
_PREFIXES = ("grc_hd_", "grc_team", "grc_users", "grc_tenants", "grc_roles", "grc_permissions",
             "grc_role_permissions", "grc_user_roles", "grc_workflow_notifications", "grc_audit_logs",
             "grc_itsm_", "wf_", "grc_contracts")
_STATUSES = [("New", "shared", "Open", 0), ("Assigned", "incident", "Open", 1), ("In Progress", "incident", "Open", 2),
             ("Resolved", "shared", "Resolved", 5), ("Closed", "shared", "Resolved", 6)]
_MOVES = [("New", "Assigned"), ("Assigned", "In Progress"), ("In Progress", "Resolved"), ("Resolved", "Closed")]

SW_DOWN = {"tool": "solarwinds", "node": "core-sw01", "ip": "10.0.0.1", "alert": "Node down", "alert_id": "77",
           "severity": "Critical", "status": "Down", "event": "trigger", "message": "Node core-sw01 is Down"}
SW_UP = {"tool": "solarwinds", "node": "core-sw01", "ip": "10.0.0.1", "alert": "Node down", "alert_id": "77",
         "status": "Up", "event": "reset"}


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setenv("HD_SLA_TIMEZONE", "UTC")
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine, tables=[ITAsset.__table__] + [
        t for n, t in Base.metadata.tables.items() if n.startswith(_PREFIXES)])
    s = sessionmaker(bind=engine)()
    s.add(Tenant(id=T, name="Bank", slug="bank"))
    s.commit()
    ids = {}
    for label, proc, cat, order in _STATUSES:
        st = HDTicketStatus(tenant_id=T, label_agent=label, category=cat, process=proc, order=order, enabled=True)
        s.add(st)
        s.flush()
        ids[label] = st.id
    for a, b in _MOVES:
        s.add(HDStateTransition(tenant_id=T, process="incident", from_status_id=ids[a], to_status_id=ids[b]))
    s.commit()
    s.ids = ids
    monkeypatch.setattr(tickets, "_emit", lambda *a, **k: None)
    monkeypatch.setattr("grc.modules.helpdesk_native.mail.send", lambda *a, **k: None)
    monkeypatch.setattr("grc.modules.helpdesk_native.ai_assist.suggest_in_background", lambda *a, **k: None)
    yield s
    s.close()


def _agent(db, email, *, role=True, active_user=True, name=None):
    u = db.query(GRCUser).filter(GRCUser.email == email).first() or GRCUser(username=email, email=email,
                                                                             is_active=active_user)
    db.add(u)
    db.flush()
    if role:
        grant_ticket_role(db, u)
    db.add(HDAgent(tenant_id=T, user=email, agent_name=name or email, is_active=True))
    db.commit()
    return u


def _team(db, name, *emails):
    t = Team(tenant_id=T, name=name)
    db.add(t)
    db.flush()
    for e in emails:
        db.add(TeamMember(team_id=t.id, user_id=db.query(GRCUser).filter(GRCUser.email == e).one().id))
    db.commit()
    return t


def _acts(db, t):
    return [a for (a,) in db.query(HDTicketActivity.action).filter(HDTicketActivity.ticket_id == t.id)]


# ═══ 1. NMS: trigger -> repeat -> recovery resolves; key routing ═══════════════
def test_solarwinds_trigger_repeat_recovery_resolves_and_routes_to_the_team(db):
    _agent(db, "noc@bank", name="NOC Agent")
    team = _team(db, "Network Ops", "noc@bank")
    dept = HDDepartment(tenant_id=T, name="Network", default_team_id=team.id, enabled=True)
    db.add(dept)
    db.commit()
    key = S.create_key(db, T, "SolarWinds", ["alerts:ingest", S.AUTO_RESOLVE], "admin@bank",
                       department_id=dept.id)[0]

    created = S.ingest_alert(db, T, key, SW_DOWN)
    t = db.get(HDTicket, created["ticket_id"])
    assert created["action"] == "created" and t.status.label_agent == "Assigned"  # r9: owned on create
    assert (t.department_id, t.agent_group_id, t.assigned_agent) == (dept.id, team.id, "noc@bank")

    again = S.ingest_alert(db, T, key, SW_DOWN)
    assert again == {"action": "updated", "ticket_id": t.id, "occurrences": 2}

    up = S.ingest_alert(db, T, key, SW_UP)
    db.refresh(t)
    assert up["action"] == "resolved" and t.status.label_agent == "Resolved" and t.status_category == "Resolved"
    assert t.resolution_code == "Solved (permanently)" and t.resolution_date is not None
    assert db.query(AuditLog).filter(AuditLog.action == "ticket.system_resolve").count() == 1
    assert "changed status to Resolved" in _acts(db, t)
    notes = [c for (c,) in db.query(HDTicketComment.content).filter(HDTicketComment.reference_ticket_id == t.id)]
    assert any("Recovery received from solarwinds" in n for n in notes)
    assert any("fired again (2 times" in n for n in notes)


def test_a_person_still_cannot_skip_new_to_resolved(db):
    t = HDTicket(tenant_id=T, subject="x", process="incident", status_id=db.ids["New"], status_category="Open")
    db.add(t)
    db.commit()
    res = tickets.set_status(db, T, str(t.id), "Resolved")
    assert res["ok"] is False and "can't go from New to Resolved" in res["error"]


def test_recovery_without_auto_resolve_only_notes(db):
    key = S.create_key(db, T, "SolarWinds", ["alerts:ingest"], "admin@bank")[0]
    tid = S.ingest_alert(db, T, key, SW_DOWN)["ticket_id"]
    assert S.ingest_alert(db, T, key, SW_UP)["action"] == "updated"
    assert db.get(HDTicket, tid).status_category == "Open"


def test_key_routing_is_validated_tenant_scoped_and_editable(db):
    other = Team(tenant_id=2, name="Other bank")
    db.add(other)
    db.commit()
    with pytest.raises(ValueError, match="team no longer exists"):
        S.create_key(db, T, "PRTG", ["alerts:ingest"], "a@x", team_id=other.id)
    key = S.create_key(db, T, "PRTG", ["alerts:ingest"], "a@x")[0]
    mine = _team(db, "NOC")
    S.set_key_routing(db, T, key.id, None, mine.id)
    db.commit()
    row = S.list_keys(db, T)[0]
    assert (row["default_team_id"], row["default_team"]) == (mine.id, "NOC")
    assert S.routing(db, T, key) == {"agent_group_id": mine.id}
    feed = S.create_key(db, T, "PowerBI", ["reporting:read"], "a@x")[0]
    with pytest.raises(ValueError, match="read-only"):
        S.set_key_routing(db, T, feed.id, None, mine.id)


# ═══ 2. holidays push the SLA deadline ════════════════════════════════════════
def _sla_with_list(db):
    prio = HDTicketPriority(tenant_id=T, name="P3 – Medium", level="Medium")
    hl = HDServiceHolidayList(tenant_id=T, holiday_list_name="2026 Pakistan", from_date=datetime(2026, 1, 1).date(),
                              to_date=datetime(2026, 12, 31).date())
    db.add_all([prio, hl])
    db.flush()
    pol = HDServiceLevelAgreement(tenant_id=T, service_level="Default", enabled=True, default_sla=True,
                                  apply_sla_for_resolution=True, holiday_list_id=hl.id)
    pol.priorities = [HDServiceLevelPriority(priority_id=prio.id, default_priority=True,
                                             response_time=3600.0, resolution_time=4 * 3600.0)]
    pol.service_days = [HDServiceDay(workday=d, start_time=time(9), end_time=time(17))
                        for d in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")]
    db.add(pol)
    db.commit()
    start = datetime(2026, 8, 13, 15, 0)  # Thursday 15:00; 4 working hours -> Friday 14 Aug 11:00
    t = HDTicket(tenant_id=T, subject="Branch link down", process="incident", status_category="Open",
                 priority_id=prio.id, service_level_agreement_creation=start, created_at=start)
    db.add(t)
    db.flush()
    from grc.modules.helpdesk_native import sla
    sla.recompute(db, t)
    db.commit()
    return hl, t


def test_independence_day_pushes_an_open_ticket_past_the_holiday(db):
    hl, t = _sla_with_list(db)
    admin = GRCUser(username="admin", email="admin@bank")
    db.add(admin)
    db.commit()
    assert t.resolution_by == datetime(2026, 8, 14, 11, 0)

    body = holidays.HolidayBody(holiday_date="2026-08-14", description="Independence Day")
    assert holidays.add_holiday(db, T, str(hl.id), body, admin)["total_holidays"] == 1
    db.refresh(t)
    assert t.resolution_by == datetime(2026, 8, 17, 11, 0)  # Fri holiday + weekend skipped -> Mon 11:00
    assert db.query(AuditLog).filter(AuditLog.action == "holiday_list.holiday_add").count() == 1

    with pytest.raises(HTTPException) as dup:
        holidays.add_holiday(db, T, str(hl.id), body, admin)
    assert dup.value.status_code == 409 and "Independence Day" in dup.value.detail

    hid = hl.holidays[0].id
    holidays.delete_holiday(db, T, str(hl.id), hid, admin)
    db.refresh(t)
    assert t.resolution_by == datetime(2026, 8, 14, 11, 0)  # removed -> deadline comes back


def test_multi_day_eid_edit_and_validation(db):
    hl, _ = _sla_with_list(db)
    admin = GRCUser(username="admin", email="admin@bank")
    db.add(admin)
    db.commit()
    eid = holidays.HolidayBody(holiday_date="2027-03-20", end_date="2027-03-22", description="Eid ul Fitr")
    holidays.add_holiday(db, T, str(hl.id), eid, admin)
    db.refresh(hl)
    assert [h.holiday_date.isoformat() for h in hl.holidays] == ["2027-03-20", "2027-03-21", "2027-03-22"]
    assert hl.to_date.isoformat() == "2027-03-22"  # the list's range widened to hold the new dates
    first = hl.holidays[0]
    holidays.update_holiday(db, T, str(hl.id), first.id,
                            holidays.HolidayBody(holiday_date="2027-03-19", description="Eid ul Fitr"), admin)
    assert first.holiday_date.isoformat() == "2027-03-19"
    for bad, msg in ((dict(holiday_date="2027-01-05", end_date="2027-01-01", description="x"), "before the first"),
                     (dict(holiday_date="2027-01-01", end_date="2027-02-01", description="x"), "at most"),
                     (dict(holiday_date="2027-01-01", description="  "), "name"),
                     (dict(holiday_date="31-12-2027", description="x"), "valid date")):
        with pytest.raises(HTTPException) as e:
            holidays.add_holiday(db, T, str(hl.id), holidays.HolidayBody(**bad), admin)
        assert e.value.status_code == 400 and msg in e.value.detail
    with pytest.raises(HTTPException) as e:
        holidays.add_holiday(db, 2, str(hl.id), eid, admin)  # another tenant can't touch this list
    assert e.value.status_code == 404


# ═══ 4. assignment only offers people who can work tickets ════════════════════
def test_auto_assign_skips_an_agent_whose_role_cannot_view_tickets(db):
    _agent(db, "l2@bank")
    _agent(db, "hdadmin@bank", role=False, name="Test HD Admin")
    team = _team(db, "Network L2", "hdadmin@bank", "l2@bank")
    picks = set()
    for _ in range(4):
        t = HDTicket(tenant_id=T, subject="x", process="incident", status_id=db.ids["New"],
                     status_category="Open", agent_group_id=team.id)
        db.add(t)
        db.flush()
        assignment.auto_assign(db, t)
        db.commit()
        picks.add(t.assigned_agent)
    assert picks == {"l2@bank"}

    reason = tickets._unassignable_reason(db, T, "hdadmin@bank")
    assert "Test HD Admin can't work tickets" in reason and "Help Desk Agent role" in reason
    assert tickets._unassignable_reason(db, T, "l2@bank") is None
    rows = {a["email"]: a["can_work"] for a in people.list_agents(db, T)["agents"]}
    assert rows == {"l2@bank": True, "hdadmin@bank": False}


def test_resolve_assignee_falls_back_to_auto_assign_for_a_non_workable_pick(db):
    _agent(db, "ok@bank")
    _agent(db, "viewer@bank", role=False)
    team = _team(db, "Desk", "ok@bank", "viewer@bank")
    t = HDTicket(tenant_id=T, subject="x", process="incident", status_id=db.ids["New"],
                 status_category="Open", agent_group_id=team.id)
    db.add(t)
    db.flush()
    assert tickets.resolve_assignee(db, T, t, "viewer@bank") == "ok@bank"
    assert any("has no Help Desk ticket access" in a for a in _acts(db, t))


def test_workable_rules(db):
    _agent(db, "plain@bank")
    _agent(db, "gone@bank", active_user=False)
    _agent(db, "viewonly@bank", role=False)
    viewer = ticket_role(db, name="Viewer", perms=("helpdesk:tickets:view",))
    db.add(UserRole(user_id=db.query(GRCUser).filter_by(email="viewonly@bank").one().id, role_id=viewer.id,
                    tenant_id=T))
    boss = _agent(db, "boss@bank", role=False)
    adm = Role(name="Administrator", tenant_id=T)
    db.add(adm)
    db.flush()
    db.add(UserRole(user_id=boss.id, role_id=adm.id, tenant_id=T))
    _agent(db, "owner@bank", role=False)
    db.query(Tenant).get(T).primary_contact_email = "Owner@Bank"
    db.commit()
    assert workable.workable(db, ["plain@bank", "gone@bank", "viewonly@bank", "boss@bank", "owner@bank", ""]) \
        == {"plain@bank", "boss@bank", "owner@bank"}


# ═══ 5. routing setup checklist ═══════════════════════════════════════════════
def test_routing_checklist_reports_each_gap_then_ready(db):
    db.add_all([HDDepartment(tenant_id=T, name="Finance", enabled=True),
                HDDepartment(tenant_id=T, name="Old", enabled=False)])
    empty = Team(tenant_id=T, name="Empty team")
    db.add(empty)
    db.commit()
    out = routing_setup.checklist(db, T)
    items = {i["key"]: i for i in out["items"]}
    assert out["ready"] is False
    assert items["departments"]["missing"] == ["Finance"]  # a disabled department isn't a gap
    assert items["departments"]["link"] == "/helpdesk/settings/people?tab=departments"
    assert items["support_groups"]["missing"] == ["No support groups yet"]
    assert items["agent_statuses"]["ok"] is False
    assert items["team_members"]["missing"] == ["Empty team"]

    db.add(HDSupportGroupMap(tenant_id=T, code="GRP-NET-L1", name="Network L1", team_id=empty.id))
    db.commit()
    gaps = {i["key"]: i for i in routing_setup.checklist(db, T)["items"]}["support_groups"]["missing"]
    assert gaps == ["Network L1 has no L2 group (GRP-NET-L2)", "Network L1 has no L3 group (GRP-NET-L3)"]

    _agent(db, "a@bank")
    db.add(TeamMember(team_id=empty.id, user_id=db.query(GRCUser).filter_by(email="a@bank").one().id))
    db.add_all([HDSupportGroupMap(tenant_id=T, code="GRP-NET-L2", name="Network L2", team_id=empty.id),
                HDSupportGroupMap(tenant_id=T, code="GRP-NET-L3", name="Network L3", team_id=empty.id),
                HDAgentStatus(tenant_id=T, agent_status="Available", category="Active", enabled=True)])
    db.query(HDDepartment).filter_by(name="Finance").one().default_team_id = empty.id
    db.commit()
    assert routing_setup.checklist(db, T)["ready"] is True


# ═══ 3. Help Desk standard reports ════════════════════════════════════════════
NOW = datetime(2026, 11, 29, 12, 0)


def _tk(db, **kw):
    base = dict(tenant_id=T, subject="Ticket", process="incident", status_category="Open",
                created_at=NOW - timedelta(days=2))
    base.update(kw)
    t = HDTicket(**base)
    db.add(t)
    db.commit()
    return t


def test_every_standard_report_is_a_scheduled_capable_dataset_in_step_with_its_builder(db):
    assert set(std_reports.BUILDERS) == set(rr._HD_STD)
    for key in rr._HD_STD:
        spec = rr.SERVER_DATASETS[key]
        assert key in rr.AVA_DATASET_ALLOWLIST and rr.DATASET_LABELS[key].startswith("Help Desk:")
        assert "helpdesk:reports:view" in spec.permissions and spec.summary_builder is not None


def test_report_rows_and_columns(db):
    team = Team(tenant_id=T, name="Network")
    p1 = HDTicketPriority(tenant_id=T, name="P1 – Critical", level="Urgent", rank=1)
    db.add_all([team, p1])
    db.commit()
    late = _tk(db, agent_group_id=team.id, priority_id=p1.id, assigned_agent="a@bank",
               response_by=NOW - timedelta(days=1), resolution_by=NOW + timedelta(days=1))
    _tk(db)  # open, no team, unassigned
    done = _tk(db, status_category="Resolved", resolution_date=NOW - timedelta(days=1), feedback_rating=1.0,
               assigned_agent="a@bank", agent_group_id=team.id)
    _tk(db, status_category="Resolved", resolution_date=NOW - timedelta(days=1), feedback_rating=0.4)
    _tk(db, process="change", approval_state="closed",
        pir=json.dumps({"outcome": "successful", "reviewed_at": "2026-11-20T10:00:00"}))
    _tk(db, process="change", approval_state="closed",
        pir=json.dumps({"outcome": "rolled_back", "reviewed_at": "2026-11-21T10:00:00"}))
    _tk(db, process="problem", known_error=True, root_cause="<p>Bad <b>firmware</b></p>",
        workaround="=HYPERLINK(1)", linked_incident_ids="[1, 2]")
    rows = db.query(HDTicket).all()

    open_rows = std_reports.open_by_team_priority(db, rows, NOW)
    net = next(r for r in open_rows if r["team"] == "Network")
    assert (net["priority"], net["open"], net["breached"]) == ("P1 – Critical", 1, 1)
    assert open_rows[-1]["team"] == "No team" and open_rows[-1]["unassigned"] >= 1

    breaches = std_reports.sla_breaches_month(db, rows, NOW)
    assert [(b["ticket"], b["missed"]) for b in breaches] == [(late.id, "First response")]

    daily = std_reports.created_resolved_daily(db, rows, NOW)
    assert len(daily) == 30 and daily[-1]["day"] == "2026-11-29"
    day = next(d for d in daily if d["day"] == "2026-11-28")
    assert (day["created"], day["resolved"]) == (0, 2)

    change = std_reports.change_success(db, rows, NOW)
    assert change[-1] == {"month": "All months", "reviewed": 2, "successful": 1, "successful_with_issues": 0,
                          "failed": 0, "rolled_back": 1, "closed_without_review": 0, "success_rate_pct": 50.0}

    prob = std_reports.problem_register(db, rows, NOW)[0]
    assert prob["known_error"] is True and prob["root_cause"] == "Bad firmware" and prob["linked_incidents"] == 2
    assert prob["workaround"].startswith("'=")  # no spreadsheet formula injection

    csat = std_reports.csat_summary(db, rows, NOW)
    assert csat[0] == {"breakdown": "Overall", "group": "All tickets", "responses": 2, "avg_rating": 3.5,
                       "satisfied_pct": 50.0, "dissatisfied": 1}

    perf = std_reports.agent_performance(db, rows, NOW)
    assert perf[0]["agent"] == "a@bank" and perf[0]["resolved"] == 1 and perf[0]["open_now"] == 1
    assert done.id

    for key, build in std_reports.BUILDERS.items():
        if key == "hd_std_contract_expiry":
            continue
        cols = [c for c, _ in rr._HD_STD[key][1]]
        for r in build(db, rows):
            assert list(r) == cols, key


def test_contract_expiry_next_90_days(db):
    # a fixed midday: utcnow() near local midnight put the workspace-local date a day ahead (29 vs 30 days)
    today = datetime(2026, 6, 15, 12, 0)
    db.add_all([Contract(tenant_id=T, reference="C-1", title="Core switch AMC", supplier_name="Cisco",
                         end_date=today + timedelta(days=30), status="active"),
                Contract(tenant_id=T, reference="C-2", title="Later", end_date=today + timedelta(days=200)),
                Contract(tenant_id=T, reference="C-3", title="Gone", end_date=today + timedelta(days=5),
                         status="terminated")])
    db.commit()
    out = std_reports.contract_expiry(db, db.query(Contract).all(), today)
    assert [(r["reference"], r["party"], r["days_left"]) for r in out] == [("C-1", "Cisco", 30)]
    assert list(out[0]) == [c for c, _ in rr._HD_STD["hd_std_contract_expiry"][1]]


def test_reports_respect_restrict_tickets_to_own_team(db):
    mine, theirs = Team(tenant_id=T, name="Mine"), Team(tenant_id=T, name="Theirs")
    db.add_all([mine, theirs, HDSettings(tenant_id=T, restrict_tickets_by_agent_group=True)])
    db.commit()
    me = _agent(db, "me@bank")
    db.add(TeamMember(team_id=mine.id, user_id=me.id))
    db.commit()
    _tk(db, agent_group_id=mine.id)
    _tk(db, agent_group_id=theirs.id)
    q = rr._tenant_scope(db.query(HDTicket), HDTicket, me, db)
    out = std_reports.open_by_team_priority(db, q.all(), NOW)
    assert [r["team"] for r in out] == ["Mine"]
