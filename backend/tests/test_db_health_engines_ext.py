"""Extended health engines against fakes: schema signatures, advisors, SQL Server job timeline / backup chain /
Query Store, Postgres log and Oracle trace deadlock parsing, ProxySQL and Valkey."""
from datetime import datetime, timedelta

import pytest
from redis.exceptions import ResponseError

from grc.modules.db_health import mongodb_checks as mc
from grc.modules.db_health import mssql_checks as ms
from grc.modules.db_health import mysql_checks as my
from grc.modules.db_health import oracle_checks as ora
from grc.modules.db_health import postgres_checks as pc
from grc.modules.db_health import proxysql_checks as px
from grc.modules.db_health import redis_checks as rc
from grc.modules.db_health.engine import clean_settings, run_catalogue

SECRET = "alice@example.com"


class Q:
    """q(sql, params=None) -> rows of the first mapping key found in the SQL; Exception values are raised."""

    def __init__(self, mapping):
        self.mapping, self.seen = mapping, []

    def __call__(self, sql, params=None):
        self.seen.append(sql)
        for k, v in self.mapping.items():
            if k in sql:
                if isinstance(v, Exception):
                    raise v
                return v
        raise AssertionError(f"unexpected SQL: {sql}")


class FakeConn:
    """psycopg2-like connection over a Q mapping (SET statements return nothing)."""

    def __init__(self, mapping):
        self.q = Q({"SET statement_timeout": [], **mapping})

    def cursor(self):
        conn = self

        class Cur:
            def execute(self, sql):
                self.rows = conn.q(sql)

            def fetchall(self):
                return self.rows
        return Cur()


def rules(detail):
    return {r["id"]: r for r in detail["rules"]}


# ---------------------------------------------------------------- schema signatures

def test_postgres_schema_stable_and_no_rows():
    m = {"'table:'": [("table:public.orders", "a1"), ("table:public.users", "b2")],
         "'index:'": [("index:public.orders_pkey", "c3")], "'function:'": [("function:public.f(integer)", "d4")],
         "'role:'": [("role:app", "e5")], "'grants:'": [("grants:public.orders", "f6")]}
    conn = FakeConn(m)
    s1, s2 = pc.schema(conn), pc.schema(FakeConn(dict(reversed(list(m.items())))))
    assert s1 == s2 and list(s1) == sorted(s1) and s1["table:public.orders"] == "a1" and len(s1) == 6
    sql = " ".join(conn.q.seen)
    assert "md5(" in sql and "pg_catalog" in sql and "pg\\_toast" in sql and "LIMIT 20001" in sql
    assert " FROM orders" not in sql and "SELECT *" not in sql                     # never reads tables

    big = pc.capped((f"t{i:05}", "x") for i in range(pc.MAX_OBJECTS + 5))
    assert len(big) == pc.MAX_OBJECTS + 1 and "__truncated__" in big and "t00000" in big


def test_other_engines_schema():
    q = Q({"'object:'": [("object:Sales.dbo.Orders:U", "2026-11-27T10:00:00")], "'login:'": [("login:app", "SQL_LOGIN:0:x")],
           "server_role_members": [("server_role_member:sysadmin:app", "member")]})
    s = ms.schema(q)
    assert s["object:Sales.dbo.Orders:U"] == "2026-11-27T10:00:00" and len(s) == 3 and "is_ms_shipped = 0" in q.seen[0]

    q = Q({"group_concat_max_len": [], "'table:'": [("table:shop.orders", "aa")], "'index:'": [("index:shop.orders.PRIMARY", "bb")],
           "'routine:'": [("routine:shop.p:PROCEDURE", "cc")]})
    assert my.schema(q) == {"index:shop.orders.PRIMARY": "bb", "routine:shop.p:PROCEDURE": "cc", "table:shop.orders": "aa"}
    assert all(x in " ".join(q.seen) for x in ("'mysql'", "'sys'", "'performance_schema'", "MD5(COALESCE(ROUTINE_DEFINITION"))

    q = Q({"ORACLE_MAINTAINED": [(1,)], "dba_objects": [("HR.EMP.TABLE", "2026-11-27 10:00:00")]})
    assert ora.schema(q) == {"HR.EMP.TABLE": "2026-11-27 10:00:00"} and "oracle_maintained = 'N'" in q.seen[1]
    q = Q({"ORACLE_MAINTAINED": [(0,)], "dba_objects": []})
    ora.schema(q)
    assert "owner NOT IN ('SYS', 'SYSTEM'" in q.seen[1]


class FakeMongo:
    def __init__(self, **cmds):
        self.cmds, self.colls, self.idx = cmds, {}, {}

    def cmd(self, name, **kw):
        v = self.cmds[name]
        if isinstance(v, Exception):
            raise v
        return v

    def collections(self, db):
        return self.colls.get(db, [])

    def indexes(self, db, coll):
        return self.idx[(db, coll)]


def test_mongo_schema():
    m = FakeMongo(listDatabases={"databases": [{"name": "app"}, {"name": "local"}]})
    m.colls = {"app": [{"name": "users", "type": "collection", "options": {}}, {"name": "system.views"},
                       {"name": "v_users", "type": "view", "options": {"viewOn": "users"}}],
               "local": [{"name": "oplog.rs"}]}
    m.idx = {("app", "users"): [{"name": "_id_", "key": {"_id": 1}}, {"name": "a_b", "key": {"a": 1, "b": -1}, "unique": True}]}
    s = mc.schema(m)
    assert set(s) == {"app.users", "app.v_users"} and len(s["app.users"]) == 32
    assert mc.schema(m) == s
    m.idx[("app", "users")][1]["key"] = {"b": -1, "a": 1}                      # compound key order matters
    assert mc.schema(m)["app.users"] != s["app.users"]


# ---------------------------------------------------------------- advisors

def test_postgres_advisors():
    good = {"pg_settings": [("ssl", "on"), ("password_encryption", "scram-sha-256"), ("log_connections", "on"),
                            ("listen_addresses", "localhost"), ("track_counts", "on"), ("fsync", "on"), ("autovacuum", "on")],
            "rolsuper AND rolcanlogin": [], "has_schema_privilege": [(False,)], "pg_hba_file_rules": []}
    st, n, det = pc.advisors(Q(good), {})
    assert (st, n) == ("ok", 0) and all(r["passed"] for r in det["rules"]) and len(det["rules"]) == 10

    bad = {**good, "pg_settings": [("ssl", "off"), ("password_encryption", "md5"), ("listen_addresses", "*")],
           "rolsuper AND rolcanlogin": [("etl",)], "has_schema_privilege": [(True,)],
           "pg_hba_file_rules": RuntimeError("permission denied for view pg_hba_file_rules")}
    st, n, det = pc.advisors(Q(bad), {})
    r = rules(det)
    assert st == "crit" and not r["pg_ssl_off"]["passed"] and r["pg_extra_superusers"]["evidence"] == ["etl"]
    assert not r["pg_password_md5"]["passed"] and not r["pg_public_create"]["passed"] and not r["pg_listen_all"]["passed"]
    assert "pg_trust_remote" not in r and "pg_hba" in det["not_checked"][0]       # unreadable -> not guessed
    assert "pg_fsync" not in r                                                    # setting missing -> skipped
    assert n == sum(not x["passed"] for x in det["rules"])

    trust = {**good, "pg_settings": [("listen_addresses", "*")], "pg_hba_file_rules": [("host", "all", "all")]}
    st, _, det = pc.advisors(Q(trust), {})
    assert st == "crit" and not rules(det)["pg_trust_remote"]["passed"]

    medium = {**good, "pg_settings": [("track_counts", "off")]}
    assert pc.advisors(Q(medium), {})[:2] == ("warn", 1)


def test_mssql_advisors():
    cfg = [("xp_cmdshell", 1), ("clr enabled", 1), ("clr strict security", 0), ("remote admin connections", 0),
           ("Ole Automation Procedures", 0), ("cross db ownership chaining", 0)]
    q = Q({"sys.configurations": cfg, "sid = 0x01": [(0,)],
           "is_trustworthy_on": [("Sales", 1, 1, "TORN_PAGE_DETECTION", 100), ("HR", 0, 0, "CHECKSUM", 160)],
           "[Sales].sys.database_permissions": [(1,)], "[HR].sys.database_permissions": RuntimeError("not able to access")})
    st, n, det = ms.advisors(q, {})
    r = rules(det)
    assert st == "crit"
    for rid in ("mssql_xp_cmdshell", "mssql_sa_enabled", "mssql_clr_unsafe", "mssql_trustworthy", "mssql_auto_shrink",
                "mssql_page_verify", "mssql_old_compat", "mssql_guest"):
        assert not r[rid]["passed"], rid
    assert r["mssql_guest"]["evidence"] == ["Sales"] and det["not_checked"] == ["guest access in HR"]
    assert r["mssql_remote_dac"]["passed"] and r["mssql_old_compat"]["evidence"] == ["Sales: 100"]

    q = Q({"sys.configurations": [(k, 0) for k, _ in cfg], "sid = 0x01": [(1,)], "is_trustworthy_on": []})
    assert ms.advisors(q, {})[:2] == ("ok", 0)


def test_mysql_advisors():
    v = [("local_infile", "ON"), ("require_secure_transport", "OFF"), ("skip_name_resolve", "OFF"), ("log_bin", "OFF"),
         ("secure_file_priv", "")]
    q = Q({"SHOW GLOBAL VARIABLES": v, "mysql.user": [("root", "%", 0), ("app", "%", 0), ("", "localhost", 1),
                                                       ("svc", "10.%", 1)]})
    st, n, det = my.advisors(q, {})
    r = rules(det)
    assert st == "crit" and r["mysql_no_password"]["evidence"] == ["@localhost", "svc@10.%"]
    assert r["mysql_root_any_host"]["evidence"] == ["root@%"] and r["mysql_any_host"]["evidence"] == ["app@%"]
    assert not r["mysql_local_infile"]["passed"] and not r["mysql_validate_password"]["passed"]
    assert "authentication_string" in q.seen[1] and "authentication_string" not in str(det)

    v = [("local_infile", "OFF"), ("require_secure_transport", "ON"), ("skip_name_resolve", "ON"), ("log_bin", "ON"),
         ("secure_file_priv", "/var/lib/mysql-files/"), ("validate_password.policy", "MEDIUM")]
    q = Q({"SHOW GLOBAL VARIABLES": v, "mysql.user": RuntimeError("(1142, \"SELECT command denied to user 'mon'\")")})
    st, n, det = my.advisors(q, {})
    assert (st, n) == ("ok", 0) and "mysql.user" in det["not_checked"][0] and "mysql_no_password" not in rules(det)


def test_oracle_advisors():
    base = {"v$parameter": [("audit_trail", "NONE"), ("remote_os_authent", "FALSE"), ("sec_case_sensitive_logon", "FALSE")],
            "dba_users_with_defpwd": [("SCOTT",)], "Unified Auditing": [("FALSE",)], "dba_tab_privs": [("UTL_FILE",), ("UTL_HTTP",)],
            "granted_role = 'DBA'": [("APPADMIN",)], "FAILED_LOGIN_ATTEMPTS": [("UNLIMITED",)]}
    st, n, det = ora.advisors(Q(base), {})
    r = rules(det)
    assert st == "crit" and r["ora_default_passwords"]["evidence"] == ["SCOTT"] and not r["ora_audit_none"]["passed"]
    assert r["ora_remote_os_authent"]["passed"] and not r["ora_case_insensitive_logon"]["passed"]
    assert r["ora_public_utl"]["evidence"] == ["UTL_FILE", "UTL_HTTP"] and "ora_o7_dictionary" not in r

    ok = {**base, "v$parameter": [("audit_trail", "NONE")], "dba_users_with_defpwd": RuntimeError("ORA-00942: table or view does not exist"),
          "Unified Auditing": [("TRUE",)], "dba_tab_privs": [], "granted_role = 'DBA'": [], "FAILED_LOGIN_ATTEMPTS": [("10",)]}
    st, n, det = ora.advisors(Q(ok), {})
    assert (st, n) == ("ok", 0) and "DBA_USERS_WITH_DEFPWD" in det["not_checked"][0]


def test_mongo_advisors():
    open_ = FakeMongo(getCmdLineOpts={"parsed": {"net": {"bindIp": "0.0.0.0", "port": 27017}}})
    st, n, det = mc.advisors(open_, {})
    r = rules(det)
    assert st == "crit" and not r["mongo_auth_disabled"]["passed"] and r["mongo_bind_all"]["severity"] == "high"
    assert not r["mongo_tls_disabled"]["passed"] and not r["mongo_javascript"]["passed"] and "mongo_journal_off" not in r
    safe = FakeMongo(getCmdLineOpts={"parsed": {"net": {"bindIp": "127.0.0.1,10.0.0.5", "tls": {"mode": "requireTLS"}},
                                                "security": {"authorization": "enabled", "javascriptEnabled": False}}})
    assert mc.advisors(safe, {})[:2] == ("ok", 0)
    denied = FakeMongo(getCmdLineOpts=RuntimeError("not authorized on admin to execute command { getCmdLineOpts: 1 }"))
    row = next(x for x in mc.run_checks(denied) if x["key"] == "advisors")
    assert row["status"] == "n_a" and row["detail"].get("denied") is True


class FakeRedis:
    def __init__(self, config=None, acl=None, cmdinfo=None, **info):
        self.sections, self.config, self.acl, self.cmdinfo = info, config, acl, cmdinfo

    def info(self, section):
        return self.sections.get(section, {})

    def config_get(self, pattern):
        if self.config is None:
            raise ResponseError("NOPERM this user has no permissions to run the 'config|get' command")
        return self.config

    def acl_list(self):
        if self.acl is None:
            raise ResponseError("unknown command 'ACL'")
        return self.acl

    def execute_command(self, *args):
        if self.cmdinfo is None:
            raise ResponseError("NOPERM")
        return self.cmdinfo


def test_redis_advisors_never_store_passwords():
    pw_hash = "#5e884898da28047151d0e56f8dc6292773603d0d6aabbdd62a11ef721d1542d8"
    r = FakeRedis(config={"protected-mode": "no", "bind": "* -::*", "requirepass": "s3cret", "tls-port": "0"},
                  acl=["user default on nopass ~* &* +@all", f"user app on {pw_hash} ~app:* +@read"],
                  cmdinfo=[["flushall"], None, ["config"], None, None])
    st, n, det = rc.advisors(r, {})
    x = rules(det)
    assert st == "crit" and not x["redis_no_auth"]["passed"] and not x["redis_protected_mode"]["passed"]
    assert not x["redis_bind_all"]["passed"] and x["redis_dangerous_commands"]["evidence"] == ["FLUSHALL", "CONFIG"]
    assert "s3cret" not in str(det) and pw_hash not in str(det) and "5e8848" not in str(det)

    # No ACL (Redis 5): fall back to requirepass; renamed commands; loopback bind
    r = FakeRedis(config={"protected-mode": "yes", "bind": "127.0.0.1 -::1", "requirepass": "x", "tls-port": "6380"},
                  cmdinfo=[None] * 5)
    assert rc.advisors(r, {})[:2] == ("ok", 0)
    r = FakeRedis(config={"requirepass": ""})
    st, _, det = rc.advisors(r, {})
    assert st == "crit" and "redis_dangerous_commands" not in rules(det) and det["not_checked"]
    assert rc.advisors(FakeRedis(), {})[0] == "n_a"


def test_valkey_reported():
    v = FakeRedis(server={"redis_version": "7.2.4", "valkey_version": "8.0.1", "server_name": "valkey",
                          "server_mode": "standalone", "uptime_in_seconds": 3600}, replication={"role": "master"})
    st, ver, det = rc.version_support(v, {})
    assert (st, ver, det["server"]) == ("ok", "8.0.1", "valkey")
    assert rc.availability(v, {})[2]["server"] == "valkey"
    r = FakeRedis(server={"redis_version": "7.2.4", "uptime_in_seconds": 60})
    assert rc.availability(r, {})[2]["server"] == "redis" and rc.version_support(r, {})[2]["server"] == "redis"


# ---------------------------------------------------------------- SQL Server extras

def test_mssql_job_timeline():
    t0 = datetime(2026, 11, 27, 1, 0)
    q = Q({"sysjobhistory": [("Nightly ETL", t0, 3725, 1), ("Index maint", t0 + timedelta(hours=2), 62, 0)]})
    st, n, det = ms.job_timeline(q, {})
    assert (st, n, det["failed"]) == ("warn", 2, 1)
    assert det["runs"][0] == {"job": "Nightly ETL", "start": "2026-11-27T01:00:00", "duration_s": 3725, "outcome": "succeeded"}
    assert det["runs"][1]["outcome"] == "failed" and "step_id = 0" in q.seen[0] and "-24" in q.seen[0]
    assert ms.job_timeline(Q({"sysjobhistory": [("a", t0, 1, 1)]}), {})[0] == "ok"


def test_mssql_backup_chain_restore_estimate():
    t = datetime(2026, 11, 20, 0, 0)
    rows = [("Sales", "FULL", "D", t, t + timedelta(minutes=30)),
            ("Sales", "FULL", "L", t + timedelta(hours=1), t + timedelta(hours=1, minutes=1)),     # before the diff
            ("Sales", "FULL", "I", t + timedelta(days=1), t + timedelta(days=1, minutes=5)),
            ("Sales", "FULL", "L", t + timedelta(days=1, hours=1), t + timedelta(days=1, hours=1, minutes=2)),
            ("Sales", "FULL", "L", t + timedelta(days=1, hours=2), t + timedelta(days=1, hours=2, minutes=3)),
            ("Scratch", "SIMPLE", "D", t, t + timedelta(minutes=1)),
            ("Orders", "FULL", None, None, None)]
    st, worst, det = ms.backup_chain(Q({"backupset": rows}), {})
    by = {d["database"]: d for d in det["databases"]}
    s = by["Sales"]
    assert s["log_backups_since"] == 2 and s["restore_estimate_s"] == (30 + 5 + 2 + 3) * 60
    assert s["last_full"] == "2026-11-20T00:30:00" and s["last_diff"] == "2026-11-21T00:05:00"
    assert by["Scratch"]["restore_estimate_s"] == 60 and by["Orders"]["restore_estimate_s"] is None
    assert (st, worst, det["no_full_backup"]) == ("crit", 2400, ["Orders"])
    assert ms.backup_chain(Q({"backupset": rows[:6]}), {})[0] == "ok"


def test_mssql_query_store_regression():
    th = {"warn": 2, "crit": 5}
    assert ms.query_store(Q({"is_query_store_on": []}), th)[0] == "n_a"
    q = Q({"is_query_store_on": [("Sales",)], "database_query_store_options": [("master", "OFF")]})
    st, _, det = ms.query_store(q, th)
    assert st == "n_a" and det["query_store_on"] == ["Sales"] and "master" in det["note"]
    rows = [(42, 600.0, 100.0, 6.0, 120, f"SELECT * FROM c WHERE mail = '{SECRET}' AND id = 4711"),
            (7, 30.0, 12.0, 2.5, 10, "SELECT 1")]
    q = Q({"is_query_store_on": [("Sales",)], "database_query_store_options": [("Sales", "READ_WRITE")],
           "query_store_runtime_stats": rows})
    st, val, det = ms.query_store(q, th)
    assert (st, val, det["database"]) == ("crit", 6.0, "Sales")
    assert det["queries"][0] == {"query_id": 42, "recent_mean_ms": 600.0, "baseline_mean_ms": 100.0, "ratio": 6.0,
                                 "recent_calls": 120, "query": "SELECT * FROM c WHERE mail = ? AND id = ?"}
    assert "per database" in det["note"] and "DAY, -8" in q.seen[-1]
    q.mapping["query_store_runtime_stats"] = rows[1:]
    assert ms.query_store(q, th)[:2] == ("warn", 2.5)
    with pytest.raises(RuntimeError):
        ms.query_store(Q({"is_query_store_on": RuntimeError("VIEW SERVER STATE permission was denied")}), th)
    assert ms.query_store(Q({"is_query_store_on": RuntimeError("Invalid column name 'is_query_store_on'.")}), th)[0] == "n_a"


def test_catalogue_order_and_denied():
    assert list(ms.CHECKS)[-1] == "deadlocks" and list(ora.CHECKS)[-1] == "deadlocks"
    for mod in (pc, ms, my, ora, mc, rc):
        assert "advisors" in mod.CHECKS and callable(getattr(mod, "schema", None)) or mod is rc
    assert {"job_timeline", "backup_chain", "query_store"} <= set(ms.CHECKS)
    rows = {r["key"]: r for r in ms.run_checks(Q({"": RuntimeError("The SELECT permission was denied on the object")}))}
    for k in ("advisors", "job_timeline", "backup_chain", "query_store"):
        assert rows[k]["status"] == "n_a" and rows[k]["detail"]["denied"] is True, k


# ---------------------------------------------------------------- Postgres log deadlocks

PG_LOG = """2026-11-27 10:14:58.001 UTC [4100] LOG:  checkpoint starting: time
2026-11-27 10:15:02.123 UTC [4242] ERROR:  deadlock detected
2026-11-27 10:15:02.123 UTC [4242] DETAIL:  Process 4242 waits for ShareLock on transaction 1235; blocked by process 4343.
\tProcess 4343 waits for ShareLock on transaction 1234; blocked by process 4242.
\tProcess 4242: UPDATE accounts SET email = 'alice@example.com' WHERE id = 4711;
\tProcess 4343: UPDATE accounts SET balance = balance - 100
\t  WHERE id = 4712;
2026-11-27 10:15:02.123 UTC [4242] HINT:  See server log for query details.
2026-11-27 10:15:02.123 UTC [4242] CONTEXT:  while updating tuple (0,1) in relation "accounts"
2026-11-27 10:15:02.123 UTC [4242] STATEMENT:  UPDATE accounts SET email = 'alice@example.com' WHERE id = 4711;
2026-11-27 11:00:00.500 UTC [5001] ERROR:  deadlock detected
2026-11-27 11:00:00.500 UTC [5001] DETAIL:  Process 5001 waits for AccessExclusiveLock on relation 16397 of database 16384; blocked by process 5002.
\tProcess 5002 waits for RowExclusiveLock on relation 16390 of database 16384; blocked by process 5001.
\tProcess 5001: ALTER TABLE orders ADD COLUMN x int
\tProcess 5002: INSERT INTO items VALUES (1, 'bob')
2026-11-27 11:00:00.500 UTC [5001] HINT:  See server log for query details.
"""


def test_parse_pg_log_deadlocks():
    found = pc.parse_log_deadlocks(PG_LOG)
    assert len(found) == 2 and found[0]["time"] == "2026-11-27T11:00:00" and found[0]["victim"] == "5001"
    d = found[1]
    assert d["victim"] == "4242" and d["time"] == "2026-11-27T10:15:02"
    procs = {p["id"]: p for p in d["processes"]}
    assert procs["4242"]["query"] == "UPDATE accounts SET email = ? WHERE id = ?;"
    assert procs["4343"]["query"] == "UPDATE accounts SET balance = balance - ? WHERE id = ?;"
    assert procs["4242"]["waits_for"] == ["transaction 1235"] and procs["4242"]["holds"] == ["transaction 1234"]
    res = {r["name"]: r for r in d["resources"]}
    assert res["transaction 1235"] == {"name": "transaction 1235", "mode": "ShareLock", "held_by": ["4343"], "waited_by": ["4242"]}
    assert "alice" not in str(found) and "4711" not in str(found) and "bob" not in str(found)
    assert pc.parse_log_deadlocks("2026-11-27 10:00:00 UTC [1] LOG:  nothing") == []


def _pg_q(allowed=True, log=PG_LOG, n=3):
    return Q({"sum(deadlocks)": [(n,)], "stats_reset": [(1.0,)],
              "pg_read_server_files": [(allowed,)], "pg_current_logfile": [("log/postgresql-2026-11-27.log",)],
              "pg_read_file": log if isinstance(log, Exception) else [(log,)]})


def test_postgres_deadlocks_with_and_without_log_access():
    th = {"warn": 1, "crit": 10}
    q = _pg_q()
    st, val, det = pc.deadlocks(q, th)
    assert (st, val, det["deadlocks_total"]) == ("warn", 3.0, 3) and len(det["deadlocks"]) == 2
    assert det["log_file"] == "log/postgresql-2026-11-27.log" and "pg_ls_logdir" in q.seen[-1]
    assert "postgresql-2026-11-27.log" in q.seen[-1] and str(pc.LOG_TAIL) in q.seen[-1]

    st, val, det = pc.deadlocks(_pg_q(allowed=False), th)
    assert val == 3.0 and "grant pg_read_server_files" in det["note"] and "deadlocks" not in det
    det = pc.deadlocks(_pg_q(log=RuntimeError("permission denied for function pg_read_file")), th)[2]
    assert "not readable" in det["note"]
    q = _pg_q(n=0)
    assert pc.deadlocks(q, th)[:2] == ("ok", 0.0) and not any("pg_read_file" in s for s in q.seen)


# ---------------------------------------------------------------- Oracle trace deadlock graph

ORA_TRACE = """Trace file /u01/app/oracle/diag/rdbms/orcl/orcl/trace/orcl_ora_4711.trc
*** 2026-11-26T03:00:00.123456+00:00
DEADLOCK DETECTED ( ORA-00060 )
See Note 60.1 at My Oracle Support for Troubleshooting ORA-60 Errors

[Transaction Deadlock]

The following deadlock is not an ORACLE error. It is a
deadlock due to user error in the design of an application
or from issuing incorrect ad-hoc SQL. The following
information may aid in determining the deadlock:

Deadlock graph:
                                          ------------Blocker(s)-----------  ------------Waiter(s)------------
Resource Name                             process session holds waits serial  process session holds waits serial
TX-0009000F-00000A2B-00000000-00000000         45     130     X        12345      47     142           X  23456
TX-000A0011-00000B3C-00000000-00000000         47     142     X        23456      45     130           X  12345

----- VKTM Time Drift Report -----

Rows waited on:
  Session 130: obj - rowid = 00012345 - AAASNoAAEAAAACXAAA
  (dictionary objn - 74565, file - 4, block - 151, slot - 0)
  Session 142: obj - rowid = 00012345 - AAASNoAAEAAAACXAAB
  (dictionary objn - 74565, file - 4, block - 151, slot - 1)

----- Information for waiting sessions -----
Session 130:
  sid: 130 ser: 12345 audsid: 300001 user: 103/APP
  pid: 45 O/S info: user: oracle, term: UNKNOWN, ospid: 4711
    image: oracle@db1
  client details:
    O/S info: user: app, term: pts/1, ospid: 999
  current SQL:
  UPDATE accounts SET email = 'alice@example.com' WHERE id = 4711

Session 142:
  sid: 142 ser: 23456 audsid: 300002 user: 103/APP
  pid: 47 O/S info: user: oracle, term: UNKNOWN, ospid: 4800
  client details:
    O/S info: user: app, term: pts/2, ospid: 1000
  current SQL:
  UPDATE accounts SET email = 'bob@example.com' WHERE id = 4712

----- End of information for waiting sessions -----

----- Current SQL Statement for this session (sql_id=8x1y2z3a4b5c6) -----
UPDATE accounts SET email = 'alice@example.com' WHERE id = 4711
"""


def test_parse_oracle_trace():
    d = ora.parse_deadlock_trace(ORA_TRACE, "4711")
    assert d["victim"] == "130" and d["time"] == "2026-11-26T03:00:00"
    res = d["resources"]
    assert res[0] == {"name": "TX-0009000F-00000A2B-00000000-00000000", "mode": "X", "held_by": ["130"], "waited_by": ["142"]}
    assert res[1]["held_by"] == ["142"] and res[1]["waited_by"] == ["130"]
    p = {x["id"]: x for x in d["processes"]}
    assert p["130"]["query"] == "UPDATE accounts SET email = ? WHERE id = ?" and p["130"]["row_wait_obj"] == 74565
    assert p["142"]["holds"] == ["TX-000A0011-00000B3C-00000000-00000000"]
    assert "alice" not in str(d) and "AAASNo" not in str(d) and "4712" not in str(d)
    old = ORA_TRACE.replace(" serial", "").replace("        12345", "").replace("  23456", "").replace("        23456", "").replace("  12345", "")
    assert ora.parse_deadlock_trace(old)["resources"][0]["waited_by"] == ["142"]
    assert ora.parse_deadlock_trace("no graph here") is None


def test_oracle_deadlocks_reads_trace():
    msg = "ORA-00060: Deadlock detected. More info in file /u01/app/oracle/diag/rdbms/orcl/orcl/trace/orcl_ora_4711.trc."
    q = Q({"ORA-00060": [(datetime(2026, 11, 26, 3, 0), msg)], "v$diag_trace_file_contents": [(ln,) for ln in ORA_TRACE.splitlines()]})
    st, val, det = ora.deadlocks(q, {"warn": 1, "crit": 10})
    d = det["deadlocks"][0]
    assert d["victim"] == "130" and d["trace_file"] == "orcl_ora_4711.trc" and len(d["resources"]) == 2
    assert d["time"] == "2026-11-26T03:00:00" and det["note"] == ""
    q = Q({"ORA-00060": [(datetime(2026, 11, 26, 3, 0), msg)] * 3,
           "v$diag_trace_file_contents": RuntimeError("ORA-00942: table or view does not exist")})
    st, val, det = ora.deadlocks(q, {"warn": 1, "crit": 10})
    assert det["count_7d"] == 3 and "V$DIAG_TRACE_FILE_CONTENTS" in det["note"]
    assert sum("diag_trace" in s for s in q.seen) == 1                         # gave up after the first failure


# ---------------------------------------------------------------- ProxySQL

def test_proxysql_checks():
    q = Q({"ProxySQL_Uptime": [("7200",)], "'admin-version'": [("2.6.3-percona-1.1",)],
           "runtime_mysql_servers": [(10, "db1", 3306, "ONLINE"), (20, "db2", 3306, "SHUNNED"), (20, "db3", 3306, "OFFLINE_HARD")],
           "stats_mysql_connection_pool": [(10, "db1", 3306, "ONLINE", 5, 10, 100, 2, 5000, 150_000),
                                           (20, "db2", 3306, "SHUNNED", 0, 0, 3, 40, 10, 900)],
           "stats_mysql_query_digest": [("0xABC", 4, 8_000_000, 10, "shop", f"SELECT * FROM c WHERE mail = '{SECRET}'")],
           "runtime_global_variables": [("mysql-monitor_password", "pw"), ("admin-admin_credentials", "admin:admin"),
                                        ("mysql-max_connections", "2048")]})
    rows = {r["key"]: r for r in px.run_checks(q)}
    assert list(rows) == list(px.CHECKS) and not [r for r in rows.values() if r["status"] == "error"]
    assert rows["availability"]["value"] == 2.0 and rows["version_support"]["value"].startswith("2.6")
    b = rows["backends"]
    assert (b["status"], b["value"], b["detail"]["total"]) == ("crit", 2, 3)
    cp = rows["connection_pool"]
    assert (cp["status"], cp["value"], cp["detail"]["backends"][0]["host"]) == ("warn", 150.0, "db1")
    tq = rows["top_queries"]
    assert (tq["status"], tq["value"]) == ("warn", 2000.0) and tq["detail"]["queries"][0]["query"] == "SELECT * FROM c WHERE mail = ?"
    assert "reset" not in " ".join(q.seen).lower() and not any(s.upper().startswith("SET") for s in q.seen)
    assert clean_settings(px.settings(q)) == {"mysql-max_connections": "2048"}

    shunned = Q({"runtime_mysql_servers": [(10, "db1", 3306, "ONLINE"), (20, "db2", 3306, "SHUNNED")]})
    assert px.backends(shunned, {})[:2] == ("warn", 1)
    assert px.version_support(Q({"admin-version": [("1.4.16",)]}), {})[0] == "warn"
    denied = run_catalogue(px.CHECKS, Q({"": RuntimeError("(1045, \"ProxySQL Error: Access denied for user 'stats'\")")}),
                           None, px.GRANT)
    assert all(r["status"] == "n_a" for r in denied)


def test_proxysql_connect_no_session_sets(monkeypatch):
    import pymysql
    seen = {}

    class Cur:
        def execute(self, sql):
            raise AssertionError(f"connect must not run statements: {sql}")

    class Conn:
        def cursor(self):
            return Cur()

    def fake(**kw):
        seen.update(kw)
        return Conn()
    monkeypatch.setattr(pymysql, "connect", fake)
    assert callable(px.connect({"proxysql_host": "px1", "proxysql_username": "stats", "proxysql_password": "pw"}))
    assert seen["port"] == 6032 and seen["read_timeout"] == 10 and "autocommit" not in seen
    with pytest.raises(RuntimeError):
        px.connect({"proxysql_host": "px1"})
