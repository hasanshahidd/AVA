"""Round-3 reports: MIS / TAT per team / priority / agent (RFP row 35), agent utilisation +
first-contact resolution, the helpdesk_tat Report Builder dataset, first-response columns on
helpdesk_tickets, the dashboard export, and Reports access for Help Desk-only users.
In-memory SQLite (StaticPool) with only the tables touched; no network."""
import io
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-tat-reports")

from datetime import date, datetime, time, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    GRCUser, HDAgent, HDCommunication, HDHoliday, HDServiceDay, HDServiceHolidayList,
    HDServiceLevelAgreement, HDServiceLevelPriority, HDTicket, HDTicketActivity, HDTicketPriority,
    HDTicketStatus, HDTicketWorklog, Permission, Role, RolePermission, Team, Tenant, UserRole,
)
from grc.models._60_helpdesk_native_models import HDDepartment, HDTicketType
from grc.modules.helpdesk_native import agent_metrics, dashboard, tat
from grc.routers import reporting_router as rr

TODAY = datetime.utcnow().date()
FROM, TO = (TODAY - timedelta(days=6)).isoformat(), TODAY.isoformat()


def at(days_ago: int, hour: int = 9) -> datetime:
    return datetime.combine(TODAY - timedelta(days=days_ago), time.min) + timedelta(hours=hour)


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    for m in (Tenant, GRCUser, Role, Permission, RolePermission, UserRole, Team, HDTicketPriority,
              HDTicketStatus, HDTicketType, HDDepartment, HDAgent, HDTicket, HDCommunication,
              HDTicketActivity, HDTicketWorklog, HDServiceHolidayList, HDHoliday,
              HDServiceLevelAgreement, HDServiceLevelPriority, HDServiceDay):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add(Tenant(id=1, name="T", slug="t", primary_contact_email="boss@x"))
    s.add_all([HDTicketStatus(id=1, tenant_id=1, label_agent="Open", category="Open"),
               HDTicketStatus(id=2, tenant_id=1, label_agent="Resolved", category="Resolved"),
               HDTicketPriority(id=1, tenant_id=1, name="P1 – Critical", level="Urgent", rank=1),
               HDTicketPriority(id=3, tenant_id=1, name="P3 – Medium", level="Medium", rank=3),
               Team(id=1, tenant_id=1, name="Network"),
               HDAgent(tenant_id=1, user="a@x", agent_name="Alice")])
    s.commit()
    yield s
    s.close()


def _t(db, **kw):
    kw.setdefault("tenant_id", 1)
    kw.setdefault("subject", "s")
    kw.setdefault("status_id", 1)
    t = HDTicket(**kw)
    db.add(t)
    db.flush()
    return t


def _seed_tat(db):
    # Network / P1 / Alice: 2h + 4h first response (one late), 1d resolution on time
    _t(db, created_at=at(2), agent_group_id=1, priority_id=1, assigned_agent="a@x",
       first_responded_on=at(2, 11), response_by=at(2, 12), resolution_date=at(1), resolution_by=at(1, 12), status_id=2)
    _t(db, created_at=at(3), agent_group_id=1, priority_id=1, assigned_agent="a@x",
       first_responded_on=at(3, 13), response_by=at(3, 12))
    # no team / P3 / unassigned, 6h response, no SLA target
    _t(db, created_at=at(1), priority_id=3, first_responded_on=at(1, 15))
    # outside the window: never counted
    _t(db, created_at=at(20), agent_group_id=1, priority_id=1, assigned_agent="a@x")
    db.commit()


def test_figures_avg_median_and_within_sla():
    T = lambda c, fr=None, rb=None, res=None, resb=None: SimpleNamespace(  # noqa: E731
        created_at=c, first_responded_on=fr, response_by=rb, resolution_date=res, resolution_by=resb)
    base = datetime(2026, 1, 1, 9)
    rows = [T(base, base + timedelta(hours=1), base + timedelta(hours=2)),
            T(base, base + timedelta(hours=2), base + timedelta(hours=1)),
            T(base, base + timedelta(hours=9)),            # responded, no target: not judged
            T(base)]                                         # not responded yet
    f = tat.figures(rows)
    assert (f["tickets"], f["responded"]) == (4, 3)
    assert f["avg_first_response_hours"] == 4.0 and f["median_first_response_hours"] == 2.0
    assert f["first_response_sla_pct"] == 50.0
    assert f["resolved"] == 0 and f["avg_resolution_hours"] is None and f["resolution_sla_pct"] is None


def test_tat_by_team_priority_agent_over_the_window(db):
    _seed_tat(db)
    r = tat.tat(db, 1, FROM, TO)
    assert r["overall"]["tickets"] == 3
    team = {x["group"]: x for x in r["by_team"]}
    assert set(team) == {"Network", tat.NO_TEAM} and team["Network"]["tickets"] == 2
    assert team["Network"]["avg_first_response_hours"] == 3.0
    assert team["Network"]["first_response_sla_pct"] == 50.0
    assert team["Network"]["avg_resolution_hours"] == 24.0 and team["Network"]["resolution_sla_pct"] == 100.0
    assert [x["group"] for x in r["by_priority"]] == ["P1 – Critical", "P3 – Medium"]   # by rank, names from the DB
    assert r["by_agent"] == [dict(group="Alice", agent="a@x", **tat.figures(
        db.query(HDTicket).filter(HDTicket.assigned_agent == "a@x", HDTicket.created_at >= at(6, 0)).all()))]
    # a non-manager's own scope narrows only the agent rows
    mine = tat.tat(db, 1, FROM, TO, agent="b@x")
    assert mine["by_agent"] == [] and len(mine["by_team"]) == 2


def test_report_rows_flatten_with_dimension(db):
    _seed_tat(db)
    rows = tat.report_rows(db, db.query(HDTicket).all())
    assert {r["dimension"] for r in rows} == {"Team", "Priority", "Agent"}
    assert all(list(r) == tat.FIELDS for r in rows)
    assert tat.report_rows(db, []) == []
    # the reporting registry keeps the same columns (copied to keep its import light)
    assert rr._HD_TAT_FIELDS == tat.FIELDS


def _calendar(db, holiday=None):
    hl = HDServiceHolidayList(tenant_id=1, holiday_list_name="PK")
    if holiday:
        hl.holidays = [HDHoliday(holiday_date=holiday, description="Holiday")]
    sla = HDServiceLevelAgreement(tenant_id=1, service_level="Default", enabled=True, default_sla=True,
                                  holiday_list=hl)
    sla.service_days = [HDServiceDay(workday=d, start_time=time(9), end_time=time(17))
                        for d in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")]
    db.add(sla)
    db.commit()
    return sla


def test_working_minutes_follow_the_sla_calendar(db):
    mon = date(2026, 11, 23)                      # a Monday
    sla = _calendar(db, holiday=mon + timedelta(days=2))
    # Mon..Sun = 5 workdays minus the Wednesday holiday = 4 x 8h
    assert agent_metrics.working_minutes(sla, mon, mon + timedelta(days=6)) == 4 * 8 * 60
    assert agent_metrics.working_minutes(None, mon, mon) is None


def test_utilisation_and_fcr_on_agent_performance(db):
    _calendar(db)
    one = _t(db, created_at=at(3), assigned_agent="a@x", status_id=2, resolution_date=at(2))
    two = _t(db, created_at=at(3), assigned_agent="a@x", status_id=2, resolution_date=at(2))
    reo = _t(db, created_at=at(3), assigned_agent="a@x", status_id=2, resolution_date=at(1))
    for t, n in ((one, 1), (two, 2), (reo, 1)):
        db.add_all(HDCommunication(tenant_id=1, reference_ticket_id=t.id, sent_or_received="Sent", sender="a@x")
                   for _ in range(n))
    db.add(HDCommunication(tenant_id=1, reference_ticket_id=one.id, sent_or_received="Received", sender="c@x"))
    for i, label in enumerate(("Resolved", "Open", "Resolved")):    # reopened once
        db.add(HDTicketActivity(tenant_id=1, ticket_id=reo.id, action=f"changed status to {label}",
                                created_at=at(2, 10 + i)))
    db.add(HDTicketActivity(tenant_id=1, ticket_id=one.id, action="changed status to Resolved", created_at=at(2)))
    db.add_all([HDTicketWorklog(tenant_id=1, ticket_id=one.id, agent="a@x", minutes=120, work_date=TODAY - timedelta(days=2)),
                HDTicketWorklog(tenant_id=1, ticket_id=one.id, agent="a@x", minutes=60, work_date=TODAY - timedelta(days=40))])
    db.commit()

    a = {r["agent"]: r for r in dashboard.agent_performance(db, 1, FROM, TO)["agents"]}["a@x"]
    assert (a["fcr_count"], a["resolved"], a["fcr_pct"]) == (1, 3, 33.3)
    work = agent_metrics.working_minutes(db.query(HDServiceLevelAgreement).first(),
                                         date.fromisoformat(FROM), date.fromisoformat(TO))
    assert a["logged_hours"] == 2.0 and a["working_hours"] == round(work / 60, 2)
    assert a["utilisation_pct"] == round(120 / work * 100, 1)


def test_utilisation_is_blank_without_working_hours(db):
    _t(db, created_at=at(1), assigned_agent="a@x")
    db.commit()
    a = dashboard.agent_performance(db, 1, FROM, TO)["agents"][0]
    assert a["utilisation_pct"] is None and a["working_hours"] is None and a["fcr_pct"] is None


# ── Report Builder ──────────────────────────────────────────────────────────

def _user(db, email, perms=()):
    u = GRCUser(username=email, email=email, is_active=True)
    db.add(u)
    db.flush()
    if perms:
        role = Role(tenant_id=1, name=f"r-{email}")
        db.add(role)
        db.flush()
        db.add(UserRole(user_id=u.id, role_id=role.id, tenant_id=1))
        for p in perms:
            perm = db.query(Permission).filter_by(name=p).first() or Permission(name=p, resource=p.split(":")[0], action=p.split(":")[-1])
            db.add(perm)
            db.flush()
            db.add(RolePermission(role_id=role.id, permission_id=perm.id))
    db.commit()
    return u


def test_helpdesk_reporting_user_sees_only_help_desk_datasets(db):
    hd = _user(db, "hd@x", ["helpdesk:reports:view"])
    keys = {d["key"] for d in rr.list_server_datasets(db=db, user=hd)["datasets"]}
    assert keys == {"helpdesk_tickets", "helpdesk_tat", *rr._HD_STD, *rr._HD_LIB}  # + standard reports + r18 library
    assert rr.list_server_datasets(db=db, user=_user(db, "nobody@x"))["datasets"] == []
    boss = db.query(GRCUser).filter_by(email="boss@x").first() or _user(db, "boss@x")
    assert {"assets", "helpdesk_tat"} <= {d["key"] for d in rr.list_server_datasets(db=db, user=boss)["datasets"]}
    with pytest.raises(rr.HTTPException) as e:          # and the asset dataset itself stays closed
        rr.query_dataset(rr.QueryBody(dataset="assets"), db=db, user=hd)
    assert e.value.status_code == 403


def test_tat_dataset_query_pages_groups_and_rolls_the_window(db):
    _seed_tat(db)
    hd = _user(db, "hd@x", ["helpdesk:reports:view"])
    body = rr.QueryBody(dataset="helpdesk_tat", filters=[rr.FilterSpec(col="created_at", op="after", value="-7d")])
    out = rr.query_dataset(body, db=db, user=hd)
    assert out["total"] == len(out["rows"]) == 5          # 2 teams + 2 priorities + 1 agent
    assert {r["dimension"] for r in out["rows"]} == {"Team", "Priority", "Agent"}
    assert sum(r["tickets"] for r in out["rows"] if r["dimension"] == "Team") == 3   # the day-20 ticket is out
    page = rr.query_dataset(rr.QueryBody(dataset="helpdesk_tat", skip=4, limit=2), db=db, user=hd)
    assert page["total"] == 5 and len(page["rows"]) == 1
    assert rr.timeline_dataset(rr.TimelineBody(dataset="helpdesk_tat"), db=db, user=hd)["column"] is None


def test_relative_date_filter_value():
    assert rr._parse_dt("-30d") == datetime.combine(datetime.utcnow().date() - timedelta(days=30), time.min)
    assert rr._parse_dt("-30x") is None and rr._parse_dt("2026-01-02") == datetime(2026, 1, 2)


def test_tickets_dataset_has_first_response_columns(db):
    _seed_tat(db)
    hd = _user(db, "hd@x", ["helpdesk:reports:view"])
    rows = rr.query_dataset(rr.QueryBody(dataset="helpdesk_tickets", limit=10), db=db, user=hd)["rows"]
    sla = sorted((r["first_response_sla"] or "") for r in rows)
    assert sla == ["", "", "Breached", "Met"]
    assert all("first_responded_on" in r and "first_response_time" in r for r in rows)
    flt = rr.QueryBody(dataset="helpdesk_tickets",
                       filters=[rr.FilterSpec(col="first_responded_on", op="after", value="-2d")])
    assert rr.query_dataset(flt, db=db, user=hd)["total"] == 1


def test_tat_export_xlsx_carries_kpis_and_agent_metrics(db, monkeypatch):
    openpyxl = pytest.importorskip("openpyxl")
    _seed_tat(db)
    db.add(Team(id=2, tenant_id=1, name="=HYPERLINK(1)"))
    _t(db, created_at=at(1), agent_group_id=2)
    db.commit()
    boss = _user(db, "boss@x")
    resp = tat.dashboard_tat_export(format="xlsx", from_date=FROM, to_date=TO, db=db, current_user=boss, _=True)
    wb = openpyxl.load_workbook(io.BytesIO(resp.body))
    data = [ws for ws in wb.worksheets if ws.cell(1, 1).value == "Breakdown"][0]
    head = [c.value for c in data[1]]
    assert head[-2:] == ["Utilisation %", "First-contact resolution %"]
    groups = [r[1].value for r in data.iter_rows(min_row=2)]
    assert "Alice" in groups and "'=HYPERLINK(1)" in groups            # formula-looking names are defused
    csv = tat.dashboard_tat_export(format="csv", from_date=FROM, to_date=TO, db=db, current_user=boss, _=True)
    assert b"Breakdown" in csv.body


def test_help_desk_reports_permission_is_grantable_and_in_agent_roles():
    from grc.modules.helpdesk_native import itsm_seed
    from grc.permissions import get_all_permissions
    assert "helpdesk:reports:view" in {p["name"] for p in get_all_permissions()}
    assert "helpdesk:reports:view" in itsm_seed._HD_ROLES["Help Desk Agent"]["permissions"]
    assert "helpdesk:reports:view" in itsm_seed._HD_ROLES["Help Desk Admin"]["permissions"]
    assert "helpdesk:reports:view" not in itsm_seed._HD_ROLES["Help Desk Requester"]["permissions"]
