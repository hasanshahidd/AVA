"""r18 (Halo gap #3): the Help Desk report library and the no-code report builder.

Library: every report is a Report Builder dataset in step with its builder, runs on an empty and a seeded
DB, and every drillable number equals the ticket list it opens (the list's filters, replayed here).
Builder: compile + validation (unknown names, injection, bad operators), values only as bind parameters,
the read-only checker, RBAC (who may save / share / see / change), tenant isolation, scheduling.
In-memory SQLite; the Postgres run itself is a fake connection (as in test_helpdesk_script_reports)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-r18-reports")

import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, Base, GRCUser, HDAgent, HDApproval, HDArticle, HDChangeFreeze, HDCommunication, HDDepartment,
    HDEscalationFiring, HDRequestItem, HDScriptReport, HDTicket, HDTicketActivity, HDTicketKBLink,
    HDTicketPriority, HDTicketStatus, HDTicketType, HDTicketWorklog, Role, Team, Tenant, UserRole, get_db,
)
from grc.models._62_helpdesk_itsm_models import HDConfigurationItem
from grc.modules.helpdesk_native import drill as D
from grc.modules.helpdesk_native import report_builder as B
from grc.modules.helpdesk_native import report_library as L
from grc.modules.helpdesk_native import script_reports as SR
from grc.modules.helpdesk_native import script_sql
from grc.modules.report_scheduler import service as S
from grc.modules.report_scheduler.models import ScheduledReport
from grc.routers import reporting_router as rr
from grc.routers.auth_router import require_auth
from grc.services.hd_report_catalog import CATALOG, LIBRARY

T = 1
NOW = datetime(2026, 11, 29, 12, 0)
_PREFIXES = ("grc_hd_", "grc_team", "grc_users", "grc_tenants", "grc_roles", "grc_permissions",
             "grc_role_permissions", "grc_user_roles", "grc_audit_logs", "grc_contracts")


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setenv("HD_SLA_TIMEZONE", "UTC")
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine, tables=[ScheduledReport.__table__] + [
        t for n, t in Base.metadata.tables.items() if n.startswith(_PREFIXES)])
    s = sessionmaker(bind=engine)()
    s.add_all([Tenant(id=T, name="Bank", slug="bank"), Tenant(id=2, name="Other", slug="other")])
    s.commit()
    yield s
    s.close()


# ─── a seeded Help Desk ─────────────────────────────────────────────────────
def _seed(db):
    st = {}
    for label, cat in (("Open", "Open"), ("On hold", "Paused"), ("Resolved", "Resolved")):
        st[label] = HDTicketStatus(tenant_id=T, label_agent=label, category=cat, process="shared", enabled=True)
    net, svc = Team(tenant_id=T, name="Network"), Team(tenant_id=T, name="Service desk")
    p1 = HDTicketPriority(tenant_id=T, name="P1 – Critical", level="Urgent", rank=1)
    p3 = HDTicketPriority(tenant_id=T, name="P3 – Medium", level="Medium", rank=3)
    hw = HDTicketType(tenant_id=T, name="Hardware")
    it = HDDepartment(tenant_id=T, name="IT")
    ci = HDConfigurationItem(tenant_id=T, code="CI-1", name="Core switch")
    item = HDRequestItem(tenant_id=T, code="REQ-1", name="New laptop")
    art = HDArticle(tenant_id=T, title="Reset VPN", status="Published", views=40)
    db.add_all([*st.values(), net, svc, p1, p3, hw, it, ci, item, art,
                HDAgent(tenant_id=T, user="a@bank", agent_name="Asha", is_active=True),
                HDTicket(tenant_id=2, subject="Other tenant", process="incident", created_at=NOW)])
    db.flush()

    def tk(**kw):
        base = dict(tenant_id=T, subject="Ticket", process="incident", status_id=st["Open"].id,
                    status_category="Open", created_at=NOW - timedelta(days=2))
        base.update(kw)
        t = HDTicket(**base)
        db.add(t)
        db.flush()
        return t

    done = dict(status_id=st["Resolved"].id, status_category="Resolved")
    breached = tk(agent_group_id=net.id, priority_id=p1.id, ticket_type_id=hw.id, department_id=it.id,
                  assigned_agent="a@bank", response_by=NOW - timedelta(days=1), ci_id=ci.id,
                  resolution_by=NOW + timedelta(days=3))
    risky = tk(agent_group_id=net.id, priority_id=p1.id, response_by=NOW + timedelta(hours=3),
               resolution_by=NOW + timedelta(days=1), created_at=NOW - timedelta(days=20))
    met = tk(agent_group_id=svc.id, priority_id=p3.id, assigned_agent="a@bank", feedback_rating=0.2,
             feedback_extra="=slow", first_responded_on=NOW - timedelta(days=1, hours=23),
             resolution_date=NOW - timedelta(days=1), response_by=NOW, resolution_by=NOW, **done)
    reopened = tk(agent_group_id=svc.id, priority_id=p3.id, resolution_date=NOW - timedelta(hours=5),
                  feedback_rating=1.0, ticket_type_id=hw.id, resolution_code="fixed", **done)
    tk(created_at=NOW - timedelta(days=40), is_major=True, major_declared_at=NOW - timedelta(days=40))
    tk(process="service_request", request_item_id=item.id, resolution_date=NOW - timedelta(days=1),
       resolution_by=NOW, **done)
    tk(process="problem", known_error=True, workaround="<p>Restart the <b>router</b></p>", linked_incident_ids="[1,2]",
       priority_id=p1.id)
    chg = tk(process="change", change_type="emergency", approval_state="closed", planned_start=NOW - timedelta(days=3),
             planned_end=NOW - timedelta(days=2), resolution_date=NOW - timedelta(days=2, hours=12),
             pir=json.dumps({"outcome": "rolled_back", "lessons_learned": "<p>Test first</p>", "reviewed_at": "2026-11-28"}),
             **done)
    tk(process="change", change_type="normal", planned_start=NOW + timedelta(days=1), planned_end=NOW + timedelta(days=2))
    db.add_all([
        HDTicketActivity(tenant_id=T, ticket_id=reopened.id, action="changed status to Resolved"),
        HDTicketActivity(tenant_id=T, ticket_id=reopened.id, action="changed status to Open"),
        HDTicketActivity(tenant_id=T, ticket_id=reopened.id, action="changed status to Resolved"),
        HDCommunication(tenant_id=T, reference_ticket_id=met.id, sent_or_received="Sent"),
        HDTicketWorklog(tenant_id=T, ticket_id=breached.id, agent="a@bank", minutes=90, work_date=NOW.date(),
                        billable=True),
        HDTicketKBLink(tenant_id=T, ticket_id=met.id, article_id=art.id),
        HDApproval(tenant_id=T, ticket_id=chg.id, kind="cab", state="approved", opened_at=NOW - timedelta(days=4),
                   decided_at=NOW - timedelta(days=3)),
        HDEscalationFiring(tenant_id=T, ticket_id=breached.id, key="breach", created_at=NOW),
        HDEscalationFiring(tenant_id=T, ticket_id=risky.id, key="warn1:response", created_at=NOW),
        HDChangeFreeze(tenant_id=T, name="Year end", start_at=NOW + timedelta(hours=30), end_at=NOW + timedelta(days=5)),
    ])
    db.commit()
    return SimpleNamespace(net=net, svc=svc, p1=p1, it=it)


def _rows(db):
    return db.query(HDTicket).filter(HDTicket.tenant_id == T).all()


# ─── the ticket list's filters, replayed (tickets/_list.tsx + drill.apply) ───────────────────────
_AGE = {b[0]: (b[2], b[3]) for b in L.AGE_BUCKETS}


def list_count(db, rows, f: dict, now: datetime) -> int:
    out = D.apply(db, T, rows, D.parse({k: v for k, v in f.items() if k in D.KEYS}))

    def ok(t):
        if "team" in f and (t.team.name if t.team else D.NONE) != f["team"]:
            return False
        if "priority" in f and ((t.priority.name or t.priority.level) if t.priority else D.NONE) != f["priority"]:
            return False
        if "agent" in f and (t.assigned_agent or D.NONE) != f["agent"]:
            return False
        if f.get("status") == "__open" and D.status_category(t) == "Resolved":
            return False
        if "process" in f and (t.process or "incident") != f["process"]:
            return False
        if "sla" in f and D.sla_state(t, now) not in f["sla"].split(","):
            return False
        if f.get("major") == "major" and not t.is_major:
            return False
        if "age" in f:
            lo, hi = _AGE[f["age"]]
            if not t.created_at or not lo <= (now - t.created_at).total_seconds() / 86400 < hi:
                return False
        return True
    return sum(1 for t in out if ok(t))


# ─── library ─────────────────────────────────────────────────────────────────
def test_the_library_adds_thirty_plus_reports_in_step_with_their_datasets():
    assert set(L.BUILDERS) == set(LIBRARY) and len(LIBRARY) >= 30
    for key, c in CATALOG.items():
        spec = rr.SERVER_DATASETS[key]
        assert key in rr.AVA_DATASET_ALLOWLIST and spec.summary_builder is not None
        assert c["chart"] in ("table", "bar", "line", "pie") and c["purpose"] and c["title"]
        if key != "hd_std_contract_expiry":
            assert {"created_at", "agent_group_id", "department_id", "priority_id", "process"} <= set(spec.filterable)
        if key in LIBRARY:
            assert rr.DATASET_LABELS[key] == f"Help Desk: {c['title']}"
            assert spec.fields == [col for col, _ in c["columns"]]
            assert all(y in spec.fields for y in c["y"]) and (c["x"] is None or c["x"] in spec.fields)


def test_every_library_report_runs_on_an_empty_db(db):
    for key, build in L.BUILDERS.items():
        assert build(db, [], NOW) in ([], [{"age": b[1], "open": 0, "unassigned": 0, "breached": 0,
                                            "_drill": {"open": {"status": "__open", "age": b[0]},
                                                       "unassigned": {"status": "__open", "age": b[0], "agent": "__none"},
                                                       "breached": {"status": "__open", "age": b[0], "sla": "breached"}}}
                                           for b in L.AGE_BUCKETS]), key


def test_every_library_report_runs_on_a_seeded_db_and_every_drill_equals_its_list(db):
    _seed(db)
    rows = _rows(db)
    checked = 0
    for key, build in L.BUILDERS.items():
        cols = [c for c, _ in LIBRARY[key]["columns"]]
        out = build(db, rows, NOW)
        for r in out:
            assert [k for k in r if k != "_drill"] == cols, key
            for col, f in r.get("_drill", {}).items():
                assert list_count(db, rows, f, NOW) == r[col], (key, r, col)
                checked += 1
        if LIBRARY[key]["drill"]:
            assert list_count(db, rows, LIBRARY[key]["drill"], NOW) == len(out), key
    assert checked > 100


def test_seeded_figures(db):
    _seed(db)
    rows = _rows(db)
    team = {r["team"]: r for r in L.sla_by_team(db, rows, NOW)}
    assert (team["Network"]["met"], team["Network"]["breached"]) == (0, 1)
    assert team["Service desk"]["met"] == 1 and team["Service desk"]["met_pct"] == 100.0
    assert {r["team"]: r["reopened"] for r in L.reopen_rate(db, rows, NOW)}["Service desk"] == 1
    assert [r["subject"] for r in L.at_risk(db, rows, NOW)] == ["Ticket"]
    low = L.csat_low(db, rows, NOW)
    assert len(low) == 1 and low[0]["comment"] == "'=slow"  # no spreadsheet formula injection
    assert L.failed_changes(db, rows, NOW)[0]["lessons_learned"] == "Test first"
    cal = {r["month"]: r for r in L.change_calendar(db, rows, NOW)}
    assert cal["2026-11"]["in_window"] == 1 and cal["2026-11"]["in_freeze"] == 1
    assert L.known_errors(db, rows, NOW)[0]["workaround"] == "Restart the router"
    assert L.top_cis(db, rows, NOW)[0]["ci"] == "Core switch"
    assert L.kb_usage(db, rows, NOW)[0]["views_per_ticket"] == 40.0
    ful = L.fulfilment(db, rows, NOW)[0]
    assert (ful["item"], ful["fulfilled"]) == ("New laptop", 1)
    assert L.approvals(db, rows, NOW)[0]["avg_hours"] == 24.0
    assert [r["level"] for r in L.escalations(db, rows, NOW)] == ["Level 1: first SLA warning", "Level 3: SLA breached"]
    assert L.worklog_hours(db, rows, NOW)[0]["billable_hours"] == 1.5
    assert all(r["subject"] != "Other tenant" for r in L.unassigned_open(db, rows, NOW))


def test_parameters_are_engine_filters_and_narrow_the_rows(db):
    ids = _seed(db)
    spec = rr.SERVER_DATASETS["hd_std_sla_by_team"]
    flt = [rr.FilterSpec(col="agent_group_id", op="eq", value=ids.net.id),
           rr.FilterSpec(col="created_at", op="after", value=(NOW - timedelta(days=4)).date().isoformat())]
    q, skipped = rr._apply_query_filters(db.query(HDTicket).filter(HDTicket.tenant_id == T), HDTicket, spec, flt,
                                        "AND", None)
    assert skipped == []
    out = spec.summary_builder(db, q.all())
    assert [r["team"] for r in out] == ["Network"] and out[0]["tickets"] == 1  # the 20-day-old one is outside


# ─── builder: compile and validation ───────────────────────────────────────
VIEWS = set(script_sql.VIEWS)


def _spec(**kw):
    return B.BuilderSpec(**{"dataset": "rpt_hd_tickets", "columns": ["ticket_id", "subject"], **kw})


def test_compile_groups_aggregates_sorts_and_passes_the_read_only_check():
    checked, params, cols = B.compile_spec(_spec(
        group_by=["team"], aggregate={"fn": "avg", "column": "resolution_seconds"},
        filters=[{"column": "process", "op": "eq", "value": "incident"},
                 {"column": "created_at", "op": "last_days", "value": 30}],
        sort={"column": "avg_resolution_seconds", "dir": "desc"}), now=NOW)
    assert checked.sql == ('SELECT "team", avg("resolution_seconds") AS "avg_resolution_seconds" FROM rpt_hd_tickets '
                           'WHERE ("process" = :p0) AND ("created_at" >= :p1) GROUP BY "team" '
                           'ORDER BY "avg_resolution_seconds" DESC NULLS LAST LIMIT :lim')
    assert params == {"p0": "incident", "p1": datetime(2026, 10, 30), "lim": 1000}
    assert cols == ["team", "avg_resolution_seconds"] and checked.views == ["rpt_hd_tickets"]
    script_sql.check(checked.sql, VIEWS)


@pytest.mark.parametrize("fn,col", [("count", None), ("sum", "hold_seconds"), ("min", "created_at"),
                                    ("max", "resolution_due"), ("median", "hold_seconds"), ("count", "team")])
def test_every_aggregate_compiles(fn, col):
    checked, _, cols = B.compile_spec(_spec(dataset="rpt_hd_sla", columns=[], group_by=["priority"],
                                            aggregate={"fn": fn, "column": col}))
    script_sql.check(checked.sql, VIEWS)
    assert cols[-1] == ("count" if col is None else f"{fn}_{col}")


@pytest.mark.parametrize("view", sorted(VIEWS))
def test_every_column_and_condition_compiles(view):
    for col, kind in B.catalog()[view].items():
        for op in B.OPS[kind]:
            value = None if op in B.NO_VALUE else {
                "text": "x", "number": 3}.get(kind, "2026-11-01")
            if op == "in":
                value = ["a", "b"]
            elif op == "between":
                value = [1, 5] if kind == "number" else ["2026-11-01", "2026-11-30"]
            elif op == "last_days":
                value = 7
            checked, _, _ = B.compile_spec(B.BuilderSpec(dataset=view, columns=[col],
                                                         filters=[{"column": col, "op": op, "value": value}]))
            script_sql.check(checked.sql, VIEWS)


def test_user_values_never_reach_the_sql_text():
    evil = "x'); DROP TABLE grc_users; --"
    checked, params, _ = B.compile_spec(_spec(filters=[{"column": "subject", "op": "contains", "value": evil},
                                                       {"column": "team", "op": "in", "value": [evil, "$1"]}]))
    assert "DROP" not in checked.sql and "$" not in checked.sql and "--" not in checked.sql
    assert params["p0"] == "%x'); DROP TABLE grc!_users; --%" and params["p2"] == "$1"


@pytest.mark.parametrize("kw,msg", [
    ({"dataset": "grc_users"}, "not a report dataset"),
    ({"dataset": 'rpt_hd_tickets"; DROP TABLE x; --'}, "not a report dataset"),
    ({"columns": ["password"]}, "not a column"),
    ({"columns": ['subject" FROM grc_users --']}, "not a column"),
    ({"group_by": ["pg_sleep(10)"]}, "not a column"),
    ({"filters": [{"column": "subject", "op": "gt", "value": "a"}]}, "not a valid condition"),
    ({"filters": [{"column": "created_at", "op": "contains", "value": "a"}]}, "not a valid condition"),
    ({"filters": [{"column": "subject", "op": "eq OR 1=1", "value": "a"}]}, "not a valid condition"),
    ({"filters": [{"column": "ticket_id", "op": "gt", "value": "1 OR 1=1"}]}, "needs a number"),
    ({"filters": [{"column": "ticket_id", "op": "gt", "value": "nan"}]}, "needs a number"),
    ({"filters": [{"column": "created_at", "op": "on", "value": "yesterday"}]}, "needs a date"),
    ({"filters": [{"column": "created_at", "op": "last_days", "value": 99999}]}, "whole number of days"),
    ({"filters": [{"column": "created_at", "op": "between", "value": ["2026-12-01", "2026-11-01"]}]}, "on or before"),
    ({"filters": [{"column": "subject", "op": "eq", "value": ""}]}, "has no value"),
    ({"filters": [{"column": "subject", "op": "eq", "value": {"a": 1}}]}, "needs a text value"),
    ({"filters": [{"column": "team", "op": "in", "value": ["x"] * 51}]}, "1 to 50"),
    ({"group_by": ["team"], "aggregate": {"fn": "sum", "column": "subject"}}, "cannot take the sum"),
    ({"group_by": ["team"], "aggregate": {"fn": "avg"}}, "Pick the column"),
    ({"sort": {"column": "priority"}}, "Sort by one of"),
    ({"columns": []}, "at least one column"),
])
def test_bad_specs_are_refused_in_plain_words(kw, msg):
    with pytest.raises(B.BuildError, match=msg):
        B.compile_spec(_spec(**kw))


@pytest.mark.parametrize("kw", [{"limit": 10001}, {"limit": 0}, {"chart": "radar"},
                                {"aggregate": {"fn": "stddev", "column": "ticket_id"}},
                                {"sort": {"column": "ticket_id", "dir": "sideways"}}, {"group_by": ["a", "b", "c", "d"]}])
def test_the_spec_shape_is_validated(kw):
    with pytest.raises(ValidationError):
        _spec(**kw)


def test_a_builder_run_binds_its_values_inside_the_read_only_walls(db, monkeypatch):
    monkeypatch.setattr(SR, "ensure_views", lambda db, force=False: {"views": list(VIEWS), "role": True})
    seen = []

    class Conn:
        def begin(self):
            return SimpleNamespace(rollback=lambda: seen.append("rollback"), commit=lambda: seen.append("commit"))

        def exec_driver_sql(self, sql):
            seen.append(sql)

        def execute(self, stmt, params=None):
            seen.append((str(stmt), params))
            return SimpleNamespace(keys=lambda: ["team", "count"], fetchall=lambda: [("Network", 2)])

    checked, params, _ = B.compile_spec(_spec(group_by=["team"], filters=[{"column": "team", "op": "eq", "value": "Net"}]))
    out = SR.execute(db, checked, conn=Conn(), params=params)
    assert seen[:5] == ["SET TRANSACTION READ ONLY", "SET LOCAL statement_timeout = '15s'",
                        "SET LOCAL standard_conforming_strings = on", "SET LOCAL search_path = public",
                        "SET LOCAL ROLE ava_hd_report"]
    sql, bound = seen[5]
    assert sql.startswith("SELECT * FROM (SELECT") and "Net" not in sql and bound == {"p0": "Net", "lim": 1000}
    assert seen[-1] == "rollback" and "commit" not in seen and out["rows"] == [["Network", 2]]


# ─── builder API: RBAC, sharing, isolation, scheduling ─────────────────────────
@pytest.fixture
def api(db, monkeypatch):
    analysts = Role(id=7, tenant_id=T, name="Analysts")
    db.add_all([analysts, Role(id=8, tenant_id=2, name="Elsewhere"),
                GRCUser(id=1, username="admin", email="admin@bank.test", is_active=True),
                GRCUser(id=2, username="viewer", email="viewer@bank.test", is_active=True),
                GRCUser(id=3, username="analyst", email="analyst@bank.test", is_active=True)])
    db.flush()
    db.add(UserRole(user_id=3, role_id=7, tenant_id=T))
    db.commit()
    who = {"user": db.get(GRCUser, 2)}
    perms = {1: {SR.PERM_SCRIPT, SR.PERM_VIEW}, 2: {SR.PERM_VIEW}, 3: {SR.PERM_VIEW}}
    tid = {"v": T}
    monkeypatch.setattr(SR, "_can", lambda db, user, perm: perm in perms.get(user.id, set()))
    monkeypatch.setattr(SR, "tenant_id", lambda db: tid["v"])
    monkeypatch.setattr(B, "tenant_id", lambda db: tid["v"])
    monkeypatch.setattr(SR, "catalog", lambda db: [{"name": n, "label": v[0], "columns": [
        {"name": c, "description": d} for c, d in v[1]]} for n, v in script_sql.VIEWS.items()])
    ran = []

    def fake_execute(db, checked, conn=None, params=None):
        ran.append((checked.sql, params))
        return {"columns": ["team", "count"], "rows": [["Network", 3]], "truncated": False, "row_count": 1,
                "read_only_role": True}

    monkeypatch.setattr(SR, "execute", fake_execute)
    app = FastAPI()
    app.include_router(SR.router)
    app.include_router(B.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_auth] = lambda: who["user"]
    return SimpleNamespace(client=TestClient(app), ran=ran, tid=tid,
                           be=lambda uid: who.update(user=db.get(GRCUser, uid)))


SPEC = {"dataset": "rpt_hd_tickets", "group_by": ["team"], "aggregate": {"fn": "count"}, "chart": "bar",
        "filters": [{"column": "created_at", "op": "last_days", "value": 30}]}


def _actions(db):
    return [a.action for a in db.query(AuditLog).order_by(AuditLog.id).all()]


def test_a_viewer_previews_saves_a_private_report_and_runs_exports_it(db, api):
    cat = api.client.get("/helpdesk/report-builder/catalog").json()
    assert cat["can_share"] is False and cat["roles"] == [] and "median" in cat["aggregates"]
    tickets = next(d for d in cat["datasets"] if d["name"] == "rpt_hd_tickets")
    assert {"name": "is_major", "description": "Major incident (true/false)", "type": "bool"} in tickets["columns"]
    r = api.client.post("/helpdesk/report-builder/preview", json={"spec": SPEC})
    assert r.status_code == 200 and r.json()["rows"] == [["Network", 3]]
    assert set(api.ran[-1][1]) == {"p0", "lim"}  # values bound, not typed into the SQL
    r = api.client.post("/helpdesk/report-builder", json={"name": "My tickets per team", "spec": SPEC})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["builder"] and body["visibility"] == "private" and body["spec"]["group_by"] == ["team"]
    rid = body["id"]
    assert api.client.post(f"/helpdesk/script-reports/{rid}/run").status_code == 200
    exp = api.client.get(f"/helpdesk/script-reports/{rid}/export?format=csv")
    assert exp.status_code == 200 and b"Network" in exp.content
    assert api.client.post("/helpdesk/report-builder/export", json={"spec": SPEC, "format": "xlsx"}).content[:2] == b"PK"
    assert _actions(db) == ["report_builder.run", "report_builder.create", "script_report.run",
                            "script_report.export", "report_builder.export"]
    audit = db.query(AuditLog).filter(AuditLog.action == "report_builder.create").one()
    assert "SELECT" not in str(audit.changes)


def test_private_reports_stay_private_and_only_admins_share_with_a_role(db, api):
    rid = api.client.post("/helpdesk/report-builder", json={"name": "Mine", "spec": SPEC}).json()["id"]
    r = api.client.put(f"/helpdesk/report-builder/{rid}",
                       json={"name": "Mine", "spec": SPEC, "visibility": "role", "shared_role_id": 7})
    assert r.status_code == 403 and "administrator" in r.json()["detail"]
    api.be(3)  # the analyst cannot see the viewer's private report
    assert [x["id"] for x in api.client.get("/helpdesk/script-reports").json()["reports"]] == []
    assert api.client.post(f"/helpdesk/script-reports/{rid}/run").status_code == 404
    assert api.client.delete(f"/helpdesk/script-reports/{rid}").status_code == 404
    api.be(1)  # the admin cannot see it either (private means private) ...
    assert api.client.put(f"/helpdesk/report-builder/{rid}", json={"name": "x", "spec": SPEC}).status_code == 404
    # ... but shares their own with a role of this workspace
    bad = api.client.post("/helpdesk/report-builder", json={"name": "Team", "spec": SPEC, "visibility": "role",
                                                            "shared_role_id": 8})
    assert bad.status_code == 400
    shared = api.client.post("/helpdesk/report-builder", json={"name": "Team", "spec": SPEC, "visibility": "role",
                                                               "shared_role_id": 7}).json()
    api.be(3)
    listed = api.client.get("/helpdesk/script-reports").json()["reports"]
    assert [(x["id"], x["can_edit"]) for x in listed] == [(shared["id"], False)]
    assert api.client.post(f"/helpdesk/script-reports/{shared['id']}/run").status_code == 200
    assert api.client.put(f"/helpdesk/report-builder/{shared['id']}", json={"name": "x", "spec": SPEC}).status_code == 403
    assert api.client.delete(f"/helpdesk/script-reports/{shared['id']}").status_code == 403
    api.be(2)  # no role, no access
    assert api.client.post(f"/helpdesk/script-reports/{shared['id']}/run").status_code == 404
    assert api.client.delete(f"/helpdesk/script-reports/{rid}").status_code == 200  # the owner deletes their own


def test_builder_reports_are_changed_only_in_the_builder_and_bad_input_is_refused(db, api):
    api.be(1)
    rid = api.client.post("/helpdesk/report-builder", json={"name": "B", "spec": SPEC}).json()["id"]
    r = api.client.put(f"/helpdesk/script-reports/{rid}", json={"name": "B", "sql": "SELECT 1 FROM rpt_hd_tickets"})
    assert r.status_code == 409
    sql_id = api.client.post("/helpdesk/script-reports", json={"name": "S", "sql": "SELECT 1 FROM rpt_hd_tickets"}).json()["id"]
    assert api.client.put(f"/helpdesk/report-builder/{sql_id}", json={"name": "S", "spec": SPEC}).status_code == 409
    for spec in ({**SPEC, "dataset": "grc_users"}, {**SPEC, "group_by": ["team; DROP TABLE x"]},
                 {**SPEC, "filters": [{"column": "team", "op": "regex", "value": ".*"}]}):
        r = api.client.post("/helpdesk/report-builder/preview", json={"spec": spec})
        assert r.status_code == 400, spec
    assert api.client.post("/helpdesk/report-builder/preview", json={"spec": {**SPEC, "limit": 50000}}).status_code == 422
    assert api.client.post("/helpdesk/report-builder", json={"name": "B", "spec": SPEC}).status_code == 409
    assert len(api.ran) == 0


def test_no_report_access_no_builder(db, api, monkeypatch):
    monkeypatch.setattr(SR, "_can", lambda db, user, perm: False)
    for call in (lambda: api.client.get("/helpdesk/report-builder/catalog"),
                 lambda: api.client.post("/helpdesk/report-builder/preview", json={"spec": SPEC}),
                 lambda: api.client.post("/helpdesk/report-builder", json={"name": "x", "spec": SPEC})):
        assert call().status_code == 403


def test_another_tenants_report_is_invisible(db, api):
    rid = api.client.post("/helpdesk/report-builder", json={"name": "Mine", "spec": SPEC}).json()["id"]
    api.tid["v"] = 2
    assert api.client.post(f"/helpdesk/script-reports/{rid}/run").status_code == 404
    assert api.client.get("/helpdesk/script-reports").json()["reports"] == []


def test_a_builder_report_is_scheduled_by_its_owner_only(db, api, monkeypatch):
    rid = api.client.post("/helpdesk/report-builder", json={"name": "Weekly team", "spec": SPEC}).json()["id"]
    viewer, analyst = db.get(GRCUser, 2), db.get(GRCUser, 3)
    monkeypatch.setattr(S, "_utcnow", lambda: NOW)
    S._ENSURED.clear()
    with pytest.raises(S.ScheduleError, match="not found"):
        S.create_schedule(db, analyst, T, {"name": "x", "dataset": f"hd_script:{rid}", "recipients": ["o@bank.test"]})
    db.rollback()
    row = S.create_schedule(db, viewer, T, {"name": "Weekly team", "dataset": f"hd_script:{rid}", "format": "xlsx",
                                            "recipients": ["ops@bank.test"]})
    assert row.next_run is not None
    gen = S.generate_report_file(db, viewer, S.resolve_run_spec(db, row), "xlsx", name=row.name, now=NOW)
    assert gen.data[:2] == b"PK" and gen.rows_total == 1
    assert set(api.ran[-1][1]) == {"p0", "lim"}  # compiled again at run time, values bound
    with pytest.raises(S.ScheduleError, match="can no longer see"):
        S.generate_report_file(db, analyst, S.resolve_run_spec(db, row), "xlsx", name=row.name, now=NOW)


def test_a_library_report_is_scheduled_with_its_parameters(db, monkeypatch):
    ids = _seed(db)
    user = GRCUser(id=9, username="mis", email="mis@bank.test", is_active=True)
    db.add(user)
    db.commit()
    monkeypatch.setattr(rr, "_user_perm_names", lambda user, db: {"helpdesk:reports:view"})
    monkeypatch.setattr(S, "_utcnow", lambda: NOW)
    S._ENSURED.clear()
    row = S.create_schedule(db, user, T, {
        "name": "Monthly SLA by team", "dataset": "hd_std_sla_by_team", "format": "pdf", "frequency": "monthly",
        "recipients": ["mis@bank.test"],
        "filters": [{"col": "agent_group_id", "op": "eq", "value": ids.net.id},
                    {"col": "created_at", "op": "after", "value": "-30d"}]})
    assert row.dataset == "hd_std_sla_by_team" and len(row.filters) == 2
    with pytest.raises(S.ScheduleError, match="cannot be filtered"):
        S.create_schedule(db, user, T, {"name": "x", "dataset": "hd_std_sla_by_team", "recipients": ["a@bank.test"],
                                        "filters": [{"col": "raised_by", "op": "eq", "value": "x"}]})


def test_the_library_endpoint_lists_reports_and_this_workspaces_choices(db, monkeypatch):
    _seed(db)
    db.add(Team(tenant_id=2, name="Other tenant team"))
    user = GRCUser(id=9, username="mis", email="mis@bank.test", is_active=True)
    db.add(user)
    db.commit()
    granted = {"v": {"helpdesk:reports:view"}}
    monkeypatch.setattr(rr, "_user_perm_names", lambda user, db: granted["v"])
    monkeypatch.setattr(L, "tenant_id", lambda db: T)
    app = FastAPI()
    app.include_router(L.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_auth] = lambda: user
    c = TestClient(app)
    body = c.get("/helpdesk/report-library").json()
    assert len(body["reports"]) == len(CATALOG) >= 38
    sla = next(r for r in body["reports"] if r["key"] == "hd_std_sla_by_team")
    assert sla["chart"] == "bar" and sla["columns"][0] == {"key": "team", "label": "Team"}
    assert [t["name"] for t in body["options"]["teams"]] == ["Network", "Service desk"]
    assert body["options"]["priorities"][0]["name"] == "P1 – Critical"
    granted["v"] = set()
    assert c.get("/helpdesk/report-library").status_code == 403
