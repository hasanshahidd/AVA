"""Help Desk script reports: the read-only SQL check (every allowed and forbidden pattern), what a run executes
(READ ONLY, 15 s statement timeout, the read-only role, the row cap, always rolled back), friendly errors, the
API's permission split (admins write, viewers run saved reports only), the audit trail, and scheduling through
report_scheduler. The DB is sqlite + StaticPool; Postgres-only parts run against a fake connection."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-script-reports")

from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import grc.models as m
from grc.models import AuditLog, GRCUser, HDScriptReport, Tenant, get_db
from grc.modules.helpdesk_native import script_reports as SR
from grc.modules.helpdesk_native import script_sql
from grc.modules.helpdesk_native.script_sql import ScriptSqlError, check
from grc.modules.report_scheduler import service as S
from grc.modules.report_scheduler.models import ScheduledReport
from grc.routers.auth_router import require_auth

VIEWS = set(script_sql.VIEWS)


# --- the check: allowed -------------------------------------------------------------------------------------
@pytest.mark.parametrize("sql", [
    "SELECT * FROM rpt_hd_tickets",
    "select ticket_id, subject from rpt_hd_tickets where status_category = 'Open' order by created_at desc limit 50;",
    "SELECT team, count(*) AS n, avg(resolution_seconds) / 3600 AS hours FROM rpt_hd_tickets GROUP BY team HAVING count(*) > 5",
    "SELECT t.ticket_id, s.sla_name FROM rpt_hd_tickets t JOIN rpt_hd_sla s ON s.ticket_id = t.ticket_id",
    "SELECT a.agent_name FROM rpt_hd_agents a LEFT OUTER JOIN rpt_hd_tickets t ON t.assigned_agent = a.agent_email",
    "SELECT * FROM rpt_hd_tickets t, rpt_hd_sla s WHERE s.ticket_id = t.ticket_id",
    "WITH open_t AS (SELECT * FROM rpt_hd_tickets WHERE status_category <> 'Resolved') SELECT count(*) FROM open_t",
    "WITH RECURSIVE x (n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM x WHERE n < 3) SELECT * FROM x",
    "SELECT date_trunc('month', created_at) AS m, count(*) FROM rpt_hd_changes GROUP BY 1 ORDER BY 1",
    "SELECT extract(epoch FROM resolved_at - created_at) / 3600 FROM rpt_hd_tickets",
    "SELECT substring(subject FROM 1 FOR 20), trim(both ' ' FROM subject) FROM rpt_hd_tickets",
    "SELECT * FROM rpt_hd_tickets WHERE team IS DISTINCT FROM 'Network'",
    "SELECT ticket_id::text, cast(feedback_rating AS numeric(4, 2)) FROM rpt_hd_tickets",
    "SELECT * FROM (SELECT ticket_id FROM rpt_hd_problems) p",
    "SELECT * FROM rpt_hd_tickets WHERE subject ILIKE '%drop table%' OR subject = 'it''s ; -- not a comment'",
    'SELECT ticket_id AS "Ticket #", subject AS "Subject" FROM "rpt_hd_tickets"',
    "SELECT rank() OVER (PARTITION BY team ORDER BY created_at) FROM rpt_hd_tickets",
    "SELECT count(*) FILTER (WHERE is_major) FROM rpt_hd_tickets",
    "SELECT created_at::timestamp with time zone FROM rpt_hd_tickets",
    "SELECT reference, end_date FROM rpt_hd_contracts WHERE end_date < now() + interval '90 days'",
])
def test_allowed_selects_pass(sql):
    out = check(sql, VIEWS)
    assert not out.sql.endswith(";")
    assert all(v in VIEWS for v in out.views)


def test_the_check_reports_the_views_and_ctes_it_read():
    out = check("WITH o AS (SELECT * FROM rpt_hd_tickets) SELECT * FROM o JOIN rpt_hd_sla s ON true", VIEWS)
    assert out.views == ["rpt_hd_tickets", "rpt_hd_sla"] and out.ctes == ["o"]


# --- the check: forbidden -----------------------------------------------------------------------------------
@pytest.mark.parametrize("sql", [
    "INSERT INTO rpt_hd_tickets VALUES (1)",
    "UPDATE rpt_hd_tickets SET subject = 'x'",
    "DELETE FROM rpt_hd_tickets",
    "DROP VIEW rpt_hd_tickets",
    "ALTER TABLE grc_hd_ticket ADD x int",
    "CREATE TABLE t AS SELECT 1",
    "GRANT ALL ON rpt_hd_tickets TO public",
    "COPY (SELECT 1) TO '/tmp/x'",
    "CALL something()",
    "DO 'BEGIN END'",
    "EXECUTE plan1",
    "EXPLAIN SELECT 1",
    "TABLE rpt_hd_tickets",
    "VALUES (1)",
    "SET statement_timeout = 0",
    # write keywords hidden inside a SELECT
    "WITH d AS (DELETE FROM rpt_hd_tickets RETURNING *) SELECT * FROM d",
    "SELECT * INTO copy_t FROM rpt_hd_tickets",
    "SELECT * FROM rpt_hd_tickets FOR UPDATE",
    "SELECT 1; DROP TABLE grc_users",
    "SELECT 1; SELECT 2",
    "SELECT 1;;",
    # comments and quoting tricks
    "SELECT 1 -- hide the rest",
    "SELECT /* x */ 1",
    "SELECT $$x$$",
    "SELECT $1",
    "SELECT E'\\x27' FROM rpt_hd_tickets",
    "SELECT U&'\\0041'",
    "SELECT 1 \\g",
    "SELECT 'unterminated FROM rpt_hd_tickets",
    # functions and names
    "SELECT pg_sleep(30)",
    "SELECT * FROM pg_catalog.pg_user",
    "SELECT * FROM pg_shadow",
    "SELECT lo_import('/etc/passwd')",
    "SELECT * FROM dblink('host=x', 'select 1') AS t(a int)",
    "SELECT set_config('role', 'postgres', true)",
    "SELECT current_setting('server_version')",
    "SELECT query_to_xml('select * from grc_users', true, true, '')",
    "SELECT * FROM ts_stat('select 1')",
    "SELECT \"pg_sleep\"(1)",
    "SELECT nextval('seq')",
    # tables outside the allowlist, however they are written
    "SELECT * FROM grc_users",
    "SELECT * FROM secrets",
    "SELECT * FROM public.rpt_hd_tickets",
    "SELECT * FROM information_schema.tables",
    "SELECT * FROM generate_series(1, 10)",
    "SELECT * FROM rpt_hd_tickets t, secrets s",
    "SELECT * FROM rpt_hd_tickets t JOIN rpt_hd_sla s ON s.ticket_id = t.ticket_id, secrets x",
    "SELECT * FROM (secrets s JOIN rpt_hd_tickets t ON true)",
    "SELECT * FROM \"Secrets\"",
    "SELECT * FROM rpt_hd_tickets UNION SELECT * FROM secrets",
    "SELECT (SELECT count(*) FROM secrets) FROM rpt_hd_tickets",
    "SELECT * FROM rpt_hd_tickets WHERE ticket_id IN (SELECT id FROM secrets)",
    "SELECT * FROM LATERAL secrets",
    "SELECT * FROM rpt_hd_tickets WHERE ticket_id IN (TABLE secrets)",
    "SELECT * FROM rpt_hd_tickets, LATERAL secrets",
    "SELECT * FROM rpt_hd_tickets NATURAL JOIN ONLY secrets",
    "SELECT * FROM ROWS FROM (generate_series(1, 3))",
    "SELECT loread(0, 10)",
    # shape
    "",
    "   ",
    "SELECT 1" + " " * script_sql.MAX_SQL,
    "SELECT '\x00'",
])
def test_forbidden_patterns_are_refused(sql):
    with pytest.raises(ScriptSqlError):
        check(sql, VIEWS)


def test_refusals_explain_themselves_in_plain_words():
    def why(sql):
        with pytest.raises(ScriptSqlError) as e:
            check(sql, VIEWS)
        return str(e.value)
    assert "start with SELECT or WITH" in why("DELETE FROM rpt_hd_tickets")
    assert "'DROP' is not allowed" in why("SELECT 1 FROM rpt_hd_tickets WHERE drop = 1")
    assert "Comments" in why("SELECT 1 -- x")
    assert "not a report view" in why("SELECT * FROM secrets")
    assert "function query_to_xml() is not allowed" in why("SELECT query_to_xml('x', true, true, '')")
    assert "Only one statement" in why("SELECT 1; SELECT 2")


# --- what a run executes --------------------------------------------------------------------------------------
class FakeResult:
    def __init__(self, cols, rows):
        self.cols, self.rows = cols, rows

    def keys(self):
        return self.cols

    def fetchall(self):
        return self.rows

    def first(self):
        return self.rows[0] if self.rows else None


class FakeConn:
    def __init__(self, rows=(), cols=("ticket_id", "created_at"), fail=None, clash=None):
        self.executed, self.rolled_back, self.committed = [], False, False
        self._rows, self._cols, self._fail, self._clash = list(rows), list(cols), fail, clash

    def begin(self):
        conn = self
        return SimpleNamespace(rollback=lambda: setattr(conn, "rolled_back", True),
                               commit=lambda: setattr(conn, "committed", True))

    def execute(self, stmt, params=None):  # the CTE name lookup
        self.executed.append(str(stmt))
        return FakeResult(["table_name"], [(self._clash,)] if self._clash else [])

    def exec_driver_sql(self, sql):
        self.executed.append(sql)
        if sql.startswith("SELECT * FROM (") and self._fail:
            raise self._fail
        return FakeResult(self._cols, self._rows)


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for t in (Tenant, GRCUser, AuditLog, HDScriptReport, m.Role, m.UserRole, m.Permission, m.RolePermission,
              m.HDSettings, ScheduledReport):
        t.__table__.create(engine, checkfirst=True)
    s = sessionmaker(bind=engine)()
    s.add(Tenant(id=1, name="Bank A", slug="bank-a"))
    s.add_all([GRCUser(id=1, username="admin", email="admin@bank.test", is_active=True),
               GRCUser(id=2, username="viewer", email="viewer@bank.test", is_active=True)])
    s.commit()
    yield s
    s.close()


def test_a_run_is_read_only_with_a_15_second_timeout_and_always_rolled_back(db, monkeypatch):
    monkeypatch.setattr(SR, "ensure_views", lambda db, force=False: {"views": list(VIEWS), "role": True})
    conn = FakeConn(rows=[(7, datetime(2026, 11, 1, 9, 30))])
    out = SR.execute(db, check("SELECT ticket_id, created_at FROM rpt_hd_tickets;", VIEWS), conn=conn)
    assert conn.executed[:5] == ["SET TRANSACTION READ ONLY", "SET LOCAL statement_timeout = '15s'",
                                 "SET LOCAL standard_conforming_strings = on", "SET LOCAL search_path = public",
                                 "SET LOCAL ROLE ava_hd_report"]
    assert conn.executed[5] == ("SELECT * FROM (SELECT ticket_id, created_at FROM rpt_hd_tickets\n) AS hd_script_q "
                                f"LIMIT {SR.MAX_ROWS + 1}")
    assert conn.rolled_back and not conn.committed
    assert out["columns"] == ["ticket_id", "created_at"] and out["rows"] == [[7, "2026-11-01T09:30:00Z"]]
    assert out["read_only_role"] is True


def test_without_the_role_the_other_walls_still_apply(db, monkeypatch):
    monkeypatch.setattr(SR, "ensure_views", lambda db, force=False: {"views": list(VIEWS), "role": False})
    conn = FakeConn()
    SR.execute(db, check("SELECT 1 FROM rpt_hd_tickets", VIEWS), conn=conn)
    assert "SET TRANSACTION READ ONLY" in conn.executed and not any("ROLE" in s for s in conn.executed)


def test_rows_are_capped(db, monkeypatch):
    monkeypatch.setattr(SR, "ensure_views", lambda db, force=False: {"views": list(VIEWS), "role": True})
    monkeypatch.setattr(SR, "MAX_ROWS", 3)
    out = SR.execute(db, check("SELECT ticket_id FROM rpt_hd_tickets", VIEWS),
                     conn=FakeConn(rows=[(i, None) for i in range(4)]))
    assert out["truncated"] is True and out["row_count"] == 3 and len(out["rows"]) == 3


def test_a_timeout_comes_back_as_a_plain_message(db, monkeypatch):
    monkeypatch.setattr(SR, "ensure_views", lambda db, force=False: {"views": list(VIEWS), "role": True})
    cancelled = Exception("canceling statement due to statement timeout")
    cancelled.pgcode = "57014"
    conn = FakeConn(fail=cancelled)
    with pytest.raises(ScriptSqlError, match="longer than 15 seconds"):
        SR.execute(db, check("SELECT * FROM rpt_hd_tickets", VIEWS), conn=conn)
    assert conn.rolled_back


def test_an_sql_mistake_shows_the_database_reason_but_nothing_internal(db, monkeypatch):
    monkeypatch.setattr(SR, "ensure_views", lambda db, force=False: {"views": list(VIEWS), "role": True})
    bad = Exception("raw driver text with internals")
    bad.pgcode, bad.diag = "42703", SimpleNamespace(message_primary='column "nope" does not exist')
    with pytest.raises(ScriptSqlError) as e:
        SR.execute(db, check("SELECT nope FROM rpt_hd_tickets", VIEWS), conn=FakeConn(fail=bad))
    assert str(e.value) == 'The query has an error: column "nope" does not exist.'
    other = Exception("permission denied for table grc_users")
    other.pgcode = "42501"
    with pytest.raises(ScriptSqlError, match="outside the report views"):
        SR.execute(db, check("SELECT * FROM rpt_hd_tickets", VIEWS), conn=FakeConn(fail=other))


def test_a_cte_may_not_borrow_a_real_table_name(db, monkeypatch):
    monkeypatch.setattr(SR, "ensure_views", lambda db, force=False: {"views": list(VIEWS), "role": True})
    conn = FakeConn(clash="alembic_version")
    with pytest.raises(ScriptSqlError, match="name of a database table"):
        SR.execute(db, check("WITH alembic_version AS (SELECT 1) SELECT * FROM alembic_version", VIEWS), conn=conn)
    assert not any(s.startswith("SELECT * FROM (") for s in conn.executed)


def test_views_carry_the_tenant_filter_and_no_unsafe_columns():
    for name, (_, cols, _) in script_sql.VIEWS.items():
        body = script_sql.view_sql(name, 42).lower()
        assert "tenant_id = 42" in body, name
        for unsafe in ("description", "resolution_details", "password", "token", "secret", "notes", "pir ",
                       "supplier_email", "supplier_phone", "primary_contact", "root_cause", "workaround"):
            assert f".{unsafe}" not in body.replace("(t.pir is not null)", ""), (name, unsafe)
        for col, _ in cols:  # a column name a query would have to type must pass the check itself
            check(f"SELECT {col} FROM {name}", VIEWS)


# --- API -------------------------------------------------------------------------------------------------------
@pytest.fixture
def api(db, monkeypatch):
    who = {"user": db.get(GRCUser, 1)}
    perms = {1: {SR.PERM_SCRIPT, SR.PERM_VIEW}, 2: {SR.PERM_VIEW}}
    monkeypatch.setattr(SR, "_can", lambda db, user, perm: perm in perms.get(user.id, set()))
    monkeypatch.setattr(SR, "tenant_id", lambda db: 1)
    ran = []

    def fake_execute(db, checked, conn=None):
        ran.append(checked.sql)
        return {"columns": ["team", "n"], "rows": [["Network", 3], ["=cmd", 1]], "truncated": False,
                "row_count": 2, "read_only_role": True}

    monkeypatch.setattr(SR, "execute", fake_execute)
    app = FastAPI()
    app.include_router(SR.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_auth] = lambda: who["user"]
    client = TestClient(app)
    return SimpleNamespace(client=client, who=who, ran=ran,
                           as_viewer=lambda: who.update(user=db.get(GRCUser, 2)),
                           as_admin=lambda: who.update(user=db.get(GRCUser, 1)))


SQL = "SELECT team, count(*) AS n FROM rpt_hd_tickets GROUP BY team"


def _actions(db):
    return [a.action for a in db.query(AuditLog).order_by(AuditLog.id).all()]


def test_admin_creates_runs_edits_and_every_step_is_audited(db, api):
    r = api.client.post("/helpdesk/script-reports", json={"name": "Tickets per team", "sql": SQL + ";"})
    assert r.status_code == 200, r.text
    rid = r.json()["id"]
    assert r.json()["sql"] == SQL  # stored without the trailing ';'
    r = api.client.post(f"/helpdesk/script-reports/{rid}/run")
    assert r.status_code == 200 and r.json()["rows"][0] == ["Network", 3]
    r = api.client.put(f"/helpdesk/script-reports/{rid}", json={"name": "Tickets per team", "sql": SQL + " ORDER BY 2"})
    assert r.status_code == 200, r.text
    r = api.client.post("/helpdesk/script-reports/run", json={"sql": "SELECT * FROM rpt_hd_sla"})
    assert r.status_code == 200
    assert _actions(db) == ["script_report.create", "script_report.run", "script_report.update", "script_report.run"]
    row = db.get(HDScriptReport, rid)
    assert row.last_row_count == 2 and row.last_run_by == "admin@bank.test"
    audit = db.query(AuditLog).filter(AuditLog.action == "script_report.create").one()
    assert "SELECT" not in str(audit.changes)  # a hash and view names, never the query text


def test_a_viewer_runs_and_exports_a_saved_report_but_cannot_change_it(db, api):
    rid = api.client.post("/helpdesk/script-reports", json={"name": "Per team", "sql": SQL}).json()["id"]
    api.as_viewer()
    listed = api.client.get("/helpdesk/script-reports").json()
    assert listed["can_write"] is False and [r["id"] for r in listed["reports"]] == [rid]
    assert {v["name"] for v in listed["views"]} == VIEWS
    assert api.client.post(f"/helpdesk/script-reports/{rid}/run").status_code == 200
    exp = api.client.get(f"/helpdesk/script-reports/{rid}/export?format=csv")
    assert exp.status_code == 200 and b"'=cmd" in exp.content  # no spreadsheet formula injection
    for call in (lambda: api.client.put(f"/helpdesk/script-reports/{rid}", json={"name": "x", "sql": SQL}),
                 lambda: api.client.delete(f"/helpdesk/script-reports/{rid}"),
                 lambda: api.client.post("/helpdesk/script-reports", json={"name": "y", "sql": SQL}),
                 lambda: api.client.post("/helpdesk/script-reports/run", json={"sql": SQL}),
                 lambda: api.client.post("/helpdesk/script-reports/export", json={"sql": SQL, "format": "csv"})):
        r = call()
        assert r.status_code == 403 and "administrator" in r.json()["detail"]
    assert db.get(HDScriptReport, rid).sql == SQL


def test_someone_without_report_access_sees_nothing(db, api, monkeypatch):
    monkeypatch.setattr(SR, "_can", lambda db, user, perm: False)
    assert api.client.get("/helpdesk/script-reports").status_code == 403


def test_a_forbidden_query_is_refused_before_it_runs_or_saves(db, api):
    r = api.client.post("/helpdesk/script-reports", json={"name": "Bad", "sql": "SELECT * FROM grc_users"})
    assert r.status_code == 400 and "not allowed" in r.json()["detail"]
    r = api.client.post("/helpdesk/script-reports/run", json={"sql": "SELECT 1; DELETE FROM rpt_hd_tickets"})
    assert r.status_code == 400
    assert api.ran == [] and db.query(HDScriptReport).count() == 0


def test_names_are_unique_and_deleting_is_audited(db, api):
    rid = api.client.post("/helpdesk/script-reports", json={"name": "Per team", "sql": SQL}).json()["id"]
    dup = api.client.post("/helpdesk/script-reports", json={"name": " Per   team ", "sql": SQL})
    assert dup.status_code == 409
    assert api.client.delete(f"/helpdesk/script-reports/{rid}").status_code == 200
    assert api.client.post(f"/helpdesk/script-reports/{rid}/run").status_code == 404
    assert "script_report.delete" in _actions(db)


# --- scheduling ---------------------------------------------------------------------------------------------
def test_a_saved_script_report_is_scheduled_and_emailed_as_a_file(db, api, monkeypatch):
    rid = api.client.post("/helpdesk/script-reports", json={"name": "Per team", "sql": SQL}).json()["id"]
    admin = db.get(GRCUser, 1)
    monkeypatch.setattr(S, "_utcnow", lambda: datetime(2026, 11, 29, 8, 0))
    S._ENSURED.clear()
    with pytest.raises(S.ScheduleError, match="not PDF"):
        S.create_schedule(db, admin, 1, {"name": "Weekly", "dataset": f"hd_script:{rid}", "format": "pdf",
                                         "recipients": ["ops@bank.test"]})
    db.rollback()
    with pytest.raises(S.ScheduleError, match="not found"):
        S.create_schedule(db, admin, 1, {"name": "Weekly", "dataset": "hd_script:999", "recipients": ["ops@bank.test"]})
    db.rollback()
    row = S.create_schedule(db, admin, 1, {"name": "Weekly per team", "dataset": f"hd_script:{rid}",
                                           "format": "xlsx", "recipients": ["ops@bank.test"]})
    assert row.next_run is not None
    shown = S.serialize(db, [row], admin.id)[0]
    assert shown["dataset_label"] == "Script report: Per team"
    spec = S.resolve_run_spec(db, row)
    gen = S.generate_report_file(db, admin, spec, "xlsx", name=row.name, now=datetime(2026, 11, 29, 8, 0))
    assert gen.filename == "weekly-per-team-2026-11-29.xlsx" and gen.data[:2] == b"PK" and gen.rows_total == 2


def test_a_schedule_stops_with_a_reason_when_the_report_is_gone_or_access_is_lost(db, api, monkeypatch):
    rid = api.client.post("/helpdesk/script-reports", json={"name": "Per team", "sql": SQL}).json()["id"]
    viewer = db.get(GRCUser, 2)
    spec = {"dataset": f"hd_script:{rid}"}
    monkeypatch.setattr(SR, "_can", lambda db, user, perm: False)
    with pytest.raises(S.ScheduleError, match="no longer has access"):
        S.generate_report_file(db, viewer, spec, "csv", name="x", now=datetime(2026, 11, 29))
    monkeypatch.setattr(SR, "_can", lambda db, user, perm: True)
    db.delete(db.get(HDScriptReport, rid))
    db.commit()
    with pytest.raises(S.ScheduleError, match="was deleted"):
        S.generate_report_file(db, viewer, spec, "csv", name="x", now=datetime(2026, 11, 29))


def test_the_script_permission_is_grantable_and_given_to_admins_only():
    from grc.modules.helpdesk_native import itsm_seed
    from grc.permissions import get_all_permissions
    assert SR.PERM_SCRIPT in {p["name"] for p in get_all_permissions()}
    assert SR.PERM_SCRIPT in itsm_seed._HD_ROLES["Help Desk Admin"]["permissions"]
    for role in ("Help Desk Agent", "Help Desk Requester"):
        assert SR.PERM_SCRIPT not in itsm_seed._HD_ROLES[role]["permissions"]


# --- r17: a DB user without CREATEROLE logs one line and stops (no traceback per grant, per tenant) ---------
def test_ensure_role_without_createrole_logs_one_line_and_stops(caplog):
    calls = []

    class Conn:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def exec_driver_sql(self, sql):
            calls.append(sql)
            if sql.startswith("DO"):
                raise RuntimeError("permission denied to create role\nDETAIL: more")
            return SimpleNamespace(scalar=lambda: False)

    engine = SimpleNamespace(begin=Conn, connect=Conn)
    with caplog.at_level("INFO", logger=SR.logger.name):
        assert SR._ensure_role(engine, ["rpt_hd_tickets", "rpt_hd_sla"]) is False
    assert [c.split(" ")[0] for c in calls] == ["DO", "SELECT"]  # no GRANTs tried after the role failed
    skipped = [r for r in caplog.records if "step skipped" in r.getMessage()]
    assert len(skipped) == 1 and skipped[0].exc_info is None
    assert "permission denied to create role" in skipped[0].getMessage() and "DETAIL" not in skipped[0].getMessage()
