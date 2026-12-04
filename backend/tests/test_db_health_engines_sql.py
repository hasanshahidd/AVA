"""SQL Server / MySQL / Oracle health checks against fake q callables (no real servers): status logic,
threshold edges, n_a paths, masking of query text, deadlock parsing and catalogue sanity."""
from datetime import date, datetime, timezone

import pytest

from grc.modules.db_health import mssql_checks as ms
from grc.modules.db_health import mysql_checks as my
from grc.modules.db_health import oracle_checks as ora
from grc.modules.db_health.engine import run_catalogue

TH = {"warn": 10, "crit": 20}
SECRET = "'alice@example.com'"


class Q:
    """q(sql) -> rows of the first mapping key found in the SQL; Exception values are raised."""

    def __init__(self, mapping, dicts=None):
        self.mapping, self._dicts, self.seen = mapping, dicts or {}, []

    def _hit(self, mapping, sql):
        self.seen.append(sql)
        for k, v in mapping.items():
            if k in sql:
                if isinstance(v, Exception):
                    raise v
                return v
        raise AssertionError(f"unexpected SQL: {sql}")

    def __call__(self, sql, params=None):
        return self._hit(self.mapping, sql)

    def dicts(self, sql):
        return self._hit(self._dicts, sql)


def no_literals(detail_text):
    assert "alice" not in detail_text and "4711" not in detail_text


# ---------------------------------------------------------------- catalogues

@pytest.mark.parametrize("mod", [ms, my, ora])
def test_catalogue_sane(mod):
    shared = {"availability", "version_support", "blocking", "long_running", "top_queries", "deadlocks",
              "replication_lag", "database_size"}
    assert shared <= set(mod.CHECKS)
    for key, (label, unit, fn, th) in mod.CHECKS.items():
        assert label and unit and callable(fn), key
        if "warn" in th and "crit" in th:
            assert th["warn"] <= th["crit"], key
    assert mod.CHECKS["version_support"][3] == {"warn_days": 180}
    for name in ("connect", "run_checks", "settings"):
        assert callable(getattr(mod, name))
    if mod is not my:                                  # slow XE / alert-log read runs last
        assert list(mod.CHECKS)[-1] == "deadlocks"


def test_run_catalogue_denied_is_na_with_grant_hint():
    q = Q({"": RuntimeError("The user does not have permission to perform this action. VIEW SERVER STATE permission was denied")})
    rows = {r["key"]: r for r in ms.run_checks(q)}
    assert rows["blocking"]["status"] == "n_a" and "VIEW SERVER STATE" in rows["blocking"]["detail"]["note"]
    rows = {r["key"]: r for r in ora.run_checks(Q({"": RuntimeError("ORA-00942: table or view does not exist")}))}
    assert rows["deadlocks"]["status"] == "n_a" and "SELECT_CATALOG_ROLE" in rows["deadlocks"]["detail"]["note"]


# ---------------------------------------------------------------- SQL Server

def test_mssql_version_support():
    q = lambda v: Q({"ProductVersion": [(v, "Enterprise")]})  # noqa: E731
    th = {"warn_days": 180}
    assert ms.version_support(q("13.0.6300.2"), th, date(2026, 11, 27))[:2] == ("crit", 13)
    assert ms.version_support(q("14.0.3456.2"), th, date(2027, 5, 1))[0] == "warn"
    assert ms.version_support(q("16.0.4135.4"), th, date(2026, 11, 27))[0] == "ok"
    st, val, det = ms.version_support(q("17.0.1000.7"), th, date(2026, 11, 27))
    assert st == "ok" and "not in" in det["note"]
    assert ms.version_support(q("10.50.6000.34"), th, date(2026, 11, 27))[0] == "crit"


def test_mssql_simple_checks():
    assert ms.availability(Q({"dm_os_sys_info": [(1234.5, 1)]}), {}) == ("ok", 1234.5, {"always_on": True})
    assert ms.connections(Q({"max_workers_count": [(9, 3, 100, 500)]}), TH)[0] == "ok"
    assert ms.connections(Q({"max_workers_count": [(10, 3, 100, 500)]}), TH)[0] == "warn"     # edge: warn is inclusive
    st, pct, det = ms.connections(Q({"max_workers_count": [(20, 7, 100, 500)]}), TH)
    assert (st, pct) == ("crit", 20.0) and det == {"workers": 20, "active_workers": 7, "max_workers": 100, "user_sessions": 500}
    q = Q({"max_workers_count": [(None, None, 576, 0)]})
    assert ms.connections(q, TH)[:2] == ("ok", 0.0) and "MAX_CONNECTIONS" not in q.seen[0]
    assert ms.database_size(Q({"master_files": [("a", 2 * 1024 ** 3), ("b", 1024 ** 3)]}), {})[1] == 3.0


def test_mssql_blocking_and_long_running_mask():
    q = Q({"blocking_session_id": [(55, "app", 25, 54, "Sales", "LCK_M_U", f"UPDATE t SET x = {SECRET} WHERE id = 4711")]})
    st, n, det = ms.blocking(q, TH)
    assert (st, n) == ("crit", 1) and det["sessions"][0]["query"] == "UPDATE t SET x = ? WHERE id = ?"
    assert ms.blocking(Q({"blocking_session_id": []}), TH) == ("ok", 0, {"longest_wait_s": 0, "sessions": []})
    q = Q({"open_transaction_count": [(60, "app", "sleeping", 15, f"SELECT * FROM t WHERE n = {SECRET}")]})
    st, n, det = ms.long_running(q, TH)
    assert st == "warn" and "> 10" in q.seen[0]
    no_literals(str(det))


def test_mssql_top_queries_masked():
    q = Q({"dm_exec_query_stats": [("0xABC", 4, 8000.0, 2000.0, 40, f"SELECT * FROM c WHERE mail = {SECRET} AND id = 4711")]})
    st, val, det = ms.top_queries(q, {"warn": 500, "crit": 5000})
    assert (st, val) == ("warn", 2000.0)
    assert det["queries"][0] == {"query_id": "0xABC", "calls": 4, "total_ms": 8000.0, "mean_ms": 2000.0, "rows": 40,
                                 "query": "SELECT * FROM c WHERE mail = ? AND id = ?"}


def test_mssql_backups():
    q = Q({"backupset": [("Sales", 30.0), ("HR", None), ("Ops", 5.0)]})
    st, val, det = ms.backup_full(q, {"warn": 26, "crit": 50})
    assert st == "crit" and val is None and det["never"] == ["HR"] and det["databases"][1]["database"] == "Sales"
    assert "b.type = 'D'" in q.seen[0]
    st, val, _ = ms.backup_full(Q({"backupset": [("Sales", 26.0)]}), {"warn": 26, "crit": 50})
    assert (st, val) == ("warn", 26.0)
    q = Q({"backupset": []})
    st, val, det = ms.backup_log(q, {"warn": 2, "crit": 8})
    assert st == "ok" and "FULL" in det["note"] and "recovery_model_desc = 'FULL'" in q.seen[0] and "'L'" in q.seen[0]


def test_mssql_failed_jobs_states_logspace_disk():
    q = Q({"sysjobhistory": [("Nightly ETL", datetime(2026, 11, 27, 2, 0), 2627)]})
    st, n, det = ms.failed_jobs(q, {"warn": 1, "crit": 5})
    assert (st, n) == ("warn", 1) and det["jobs"][0]["time"] == "2026-11-27T02:00:00"
    no_literals(str(det))
    assert ms.failed_jobs(Q({"sysjobhistory": []}), {"warn": 1, "crit": 5})[0] == "ok"

    assert ms.database_states(Q({"sys.databases": [], "suspect_pages": []}), {})[0] == "ok"
    st, n, det = ms.database_states(Q({"sys.databases": [("Old", "RECOVERY_PENDING", 0)], "suspect_pages": [("Sales", 2)]}), {})
    assert (st, n) == ("crit", 2) and det["damaged"] == [{"database": "Old", "state": "RECOVERY_PENDING"}]
    info = [("Arch", "OFFLINE", 0), ("LS", "RESTORING", 0), ("Rpt", "ONLINE", 1)]
    st, n, det = ms.database_states(Q({"sys.databases": info, "suspect_pages": []}), {})
    assert (st, n) == ("ok", 0) and [d["state"] for d in det["informational"]] == ["OFFLINE", "RESTORING", "STANDBY"]
    for bad in ("SUSPECT", "EMERGENCY"):
        assert ms.database_states(Q({"sys.databases": info + [("X", bad, 0)], "suspect_pages": []}), {})[:2] == ("crit", 1)

    q = Q({"SQLPERF": [("Sales", 1024.0, 92.5, 0), ("HR", 10.0, 30.0, 0)], "log_reuse_wait_desc": [("Sales", "LOG_BACKUP")]})
    st, val, det = ms.log_space(q, {"warn": 80, "crit": 90})
    assert (st, val) == ("crit", 92.5) and det["databases"][0]["log_reuse_wait"] == "LOG_BACKUP"

    gb = 1024 ** 3
    st, val, det = ms.disk_space(Q({"dm_os_volume_stats": [("C:\\", 100 * gb, 14 * gb), ("D:\\", 100 * gb, 50 * gb)]}),
                                 {"warn": 85, "crit": 95})
    assert (st, val) == ("warn", 86.0) and det["volumes"][0]["volume"] == "C:\\"


def test_mssql_top_waits_and_replication():
    q = Q({"dm_os_wait_stats": [("PAGEIOLATCH_SH", 50000, 10, 100, 62.5)]})
    st, val, det = ms.top_waits(q, {})
    assert (st, val) == ("ok", 62.5) and "'SLEEP_TASK'" in q.seen[0]
    assert ms.replication_lag(Q({"dm_hadr": []}), TH)[0] == "n_a"
    rows = [("node2", "Sales", "SYNCHRONIZING", "HEALTHY", 12, 0, 0)]
    assert ms.replication_lag(Q({"dm_hadr": rows}), TH)[:2] == ("warn", 12)
    rows = [("node2", "Sales", "NOT SYNCHRONIZING", "NOT_HEALTHY", None, 0, 0)]
    assert ms.replication_lag(Q({"dm_hadr": rows}), TH)[0] == "crit"


DEADLOCK_EVENT = """<event name="xml_deadlock_report" package="sqlserver" timestamp="2026-11-25T08:15:02.117Z">
 <data name="xml_report"><type name="xml" package="package0"/><value>
 <deadlock>
  <victim-list><victimProcess id="process1f2a3b"/></victim-list>
  <process-list>
   <process id="process1f2a3b" taskpriority="0" logused="0" waitresource="KEY: 5:72057594043760640 (8194443284a0)"
            waittime="2000" spid="61" loginname="CORP\\app" currentdb="5" currentdbname="Sales" isolationlevel="read committed (2)">
    <executionStack><frame procname="adhoc" line="1">UPDATE dbo.Orders SET Note = 'alice@example.com' WHERE Id = 4711</frame></executionStack>
    <inputbuf>UPDATE dbo.Orders SET Note = 'alice@example.com' WHERE Id = 4711</inputbuf>
   </process>
   <process id="process2c4d5e" spid="62" loginname="report" currentdb="5">
    <inputbuf>UPDATE dbo.Customers SET Name = N'Bob' WHERE Id = 7</inputbuf>
   </process>
  </process-list>
  <resource-list>
   <keylock hobtid="72057594043760640" dbid="5" objectname="Sales.dbo.Orders" indexname="PK_Orders" id="lock1" mode="X" associatedObjectId="1">
    <owner-list><owner id="process2c4d5e" mode="X"/></owner-list>
    <waiter-list><waiter id="process1f2a3b" mode="U" requestType="wait"/></waiter-list>
   </keylock>
   <keylock hobtid="72057594043826176" dbid="5" objectname="Sales.dbo.Customers" indexname="PK_Customers" id="lock2" mode="X" associatedObjectId="2">
    <owner-list><owner id="process1f2a3b" mode="X"/></owner-list>
    <waiter-list><waiter id="process2c4d5e" mode="U" requestType="wait"/></waiter-list>
   </keylock>
  </resource-list>
 </deadlock></value></data></event>"""


def test_mssql_deadlock_parse_and_rate():
    d = ms.parse_deadlock(DEADLOCK_EVENT)
    assert d["time"].startswith("2026-11-25T08:15:02") and d["victim"] == "process1f2a3b"
    p1, p2 = d["processes"]
    assert p1 == {"id": "process1f2a3b", "login": "CORP\\app", "database": "Sales",
                  "query": "UPDATE dbo.Orders SET Note = ? WHERE Id = ?",
                  "waits_for": ["Sales.dbo.Orders (PK_Orders)"], "holds": ["Sales.dbo.Customers (PK_Customers)"]}
    assert p2["database"] == "5" and p2["query"] == "UPDATE dbo.Customers SET Name = N? WHERE Id = ?"
    assert d["resources"][0] == {"name": "Sales.dbo.Orders (PK_Orders)", "mode": "X",
                                 "held_by": ["process2c4d5e"], "waited_by": ["process1f2a3b"]}
    no_literals(str(d))

    old = DEADLOCK_EVENT.replace("2026-11-25", "2026-10-01")
    now = datetime(2026, 11, 27, tzinfo=timezone.utc)
    q = Q({"xml_deadlock_report": [(DEADLOCK_EVENT,)] * 7 + [(old,), ("<not xml",)]})
    st, val, det = ms.deadlocks(q, {"warn": 1, "crit": 10}, now=now)
    assert (st, val, det["count_7d"]) == ("warn", 1.0, 7) and "1 event(s) could not be parsed" in det["note"]
    assert ms.deadlocks(Q({"xml_deadlock_report": []}), {"warn": 1, "crit": 10}, now=now)[:2] == ("ok", 0.0)


def test_mssql_settings():
    assert ms.settings(Q({"sys.configurations": [("max degree of parallelism", "8")]})) == {"max degree of parallelism": "8"}


# ---------------------------------------------------------------- MySQL

def test_mysql_version_support():
    q = lambda v, c="MySQL Community Server - GPL": Q({"VERSION()": [(v, c)]})  # noqa: E731
    th = {"warn_days": 180}
    assert my.version_support(q("5.7.44-log"), th, date(2026, 11, 27))[:2] == ("crit", "5.7")
    assert my.version_support(q("8.0.40"), th, date(2026, 1, 1))[0] == "warn"
    assert my.version_support(q("8.0.40"), th, date(2026, 11, 27))[0] == "crit"
    assert my.version_support(q("8.4.3"), th, date(2026, 11, 27))[0] == "ok"
    assert my.version_support(q("5.6.51"), th, date(2026, 11, 27))[0] == "crit"
    st, _, det = my.version_support(q("9.1.0"), th, date(2026, 11, 27))
    assert st == "ok" and "not in" in det["note"]
    st, _, det = my.version_support(q("10.11.6-MariaDB-0+deb12u1", "Debian 12"), th, date(2026, 11, 27))
    assert st == "ok" and det["engine"] == "MariaDB" and det["end_of_life"] == "2028-02-16"
    assert my.version_support(q("10.5.23-MariaDB", "mariadb.org binary distribution"), th, date(2026, 11, 27))[0] == "crit"
    assert my.version_support(q("10.6.18-MariaDB", ""), th, date(2026, 3, 1))[0] == "warn"
    assert my.version_support(q("11.4.2-MariaDB", ""), th, date(2026, 11, 27))[0] == "ok"
    assert my.version_support(q("10.2.44-MariaDB", ""), th, date(2026, 11, 27))[0] == "crit"
    st, _, det = my.version_support(q("11.1.2-MariaDB", ""), th, date(2026, 11, 27))     # short-term release
    assert st == "ok" and "not in" in det["note"] and det["engine"] == "MariaDB"


def test_mysql_simple_checks():
    assert my.availability(Q({"Uptime": [("Uptime", "7200")], "read_only": [(0, "8.4.3")]}), {})[1] == 2.0
    q = Q({"Threads_connected": [("Threads_connected", "20")], "max_connections": [(100,)]})
    assert my.connections(q, TH)[:2] == ("crit", 20.0)
    q = Q({"Innodb_buffer_pool_read%": [("Innodb_buffer_pool_read_requests", "100000"), ("Innodb_buffer_pool_reads", "1000")]})
    assert my.buffer_pool_miss(q, {"warn": 1, "crit": 5})[:2] == ("warn", 1.0)
    q = Q({"Innodb_buffer_pool_read%": [("Innodb_buffer_pool_read_requests", "50"), ("Innodb_buffer_pool_reads", "50")]})
    assert my.buffer_pool_miss(q, {"warn": 1, "crit": 5})[0] == "ok"
    assert my.database_size(Q({"information_schema.tables": [("shop", 1024 ** 3)]}), {})[1] == 1.0
    assert my.settings(Q({"GLOBAL VARIABLES": [("max_connections", "151")]})) == {"max_connections": "151"}


def test_mysql_replication():
    q = Q({}, {"REPLICA STATUS": []})
    assert my.replication_lag(q, TH)[0] == "n_a"
    q = Q({}, {"REPLICA STATUS": RuntimeError("syntax error"), "SLAVE STATUS": [
        {"Slave_IO_Running": "Yes", "Slave_SQL_Running": "No", "Seconds_Behind_Master": None, "Master_Host": "db1",
         "Last_IO_Errno": 0, "Last_SQL_Errno": 1062,
         "Last_SQL_Error": f"Error 'Duplicate entry {SECRET} for key 'PRIMARY'' on query"}]})
    st, val, det = my.replication_lag(q, TH)
    assert st == "crit" and det["replicas"][0]["sql_running"] == "No" and det["replicas"][0]["last_sql_errno"] == 1062
    no_literals(str(det))
    ok = {"Replica_IO_Running": "Yes", "Replica_SQL_Running": "Yes", "Seconds_Behind_Source": 15, "Source_Host": "db1"}
    assert my.replication_lag(Q({}, {"REPLICA STATUS": [ok]}), TH)[:2] == ("warn", 15)
    assert my.replication_lag(Q({}, {"REPLICA STATUS": [{**ok, "Seconds_Behind_Source": None}]}), TH)[0] == "warn"


def test_mysql_blocking_fallback_and_long_running():
    q = Q({"data_lock_waits": RuntimeError("Table 'performance_schema.data_lock_waits' doesn't exist"),
           "innodb_lock_waits": [(12, "app", 25, 13, f"UPDATE t SET a = {SECRET}"), (12, "app", 25, 14, "x")]})
    st, n, det = my.blocking(q, TH)
    assert (st, n) == ("crit", 1) and det["sessions"][0]["blocked_by"] == [13, 14]
    assert det["sessions"][0]["query"] == "UPDATE t SET a = ?"
    assert my.blocking(Q({"data_lock_waits": []}), TH)[:2] == ("ok", 0)
    q = Q({"processlist": [(5, "app", "Query", 12, "Sending data", f"SELECT * FROM t WHERE id = 4711")]})
    st, n, det = my.long_running(q, TH)
    assert st == "warn" and "TIME > 10" in q.seen[0] and det["sessions"][0]["query"] == "SELECT * FROM t WHERE id = ?"
    assert det["sessions"][0]["state"] == "Query: Sending data" and "LEFT(INFO, 1000)" in q.seen[0]
    q = Q({"processlist": [(7, "app", "Sleep", 25, "idle in transaction", None)]})
    st, n, det = my.long_running(q, TH)
    assert (st, n) == ("crit", 1) and det["sessions"][0]["state"] == "idle in transaction"
    assert "innodb_trx" in q.seen[0] and "trx_started, NOW()) > 10" in q.seen[0]


class FakeConn:
    def __init__(self, fail=()):
        self.fail, self.sql = fail, []

    def cursor(self, *a):
        return self

    def execute(self, sql, params=None):
        self.sql.append(sql)
        if any(f in sql for f in self.fail):
            raise RuntimeError(f"Unknown system variable in {sql}")

    def fetchall(self):
        return []

    def close(self):
        pass


def test_mysql_connect_timeout_fallbacks(monkeypatch):
    import pymysql
    creds = {"mysql_host": "db", "mysql_username": "mon"}
    for fail, want in (((), 2), (("max_execution_time",), 3), (("max_execution_time", "max_statement_time"), 3)):
        conn = FakeConn(fail)
        monkeypatch.setattr(pymysql, "connect", lambda **kw: conn)
        my.connect(creds)                              # MySQL 5.6 has neither variable: connect still works
        assert len(conn.sql) == want and conn.sql[0] == "SET SESSION TRANSACTION READ ONLY"


def test_mysql_top_queries():
    assert my.top_queries(Q({"@@performance_schema": [(0,)]}), TH)[0] == "n_a"
    q = Q({"@@performance_schema": [(1,)], "summary_by_digest": [
        ("d1g", 10, 30000.0, 3000.0, 5, "SELECT * FROM `t` WHERE `id` = ? AND `n` = 'x'")]})
    st, val, det = my.top_queries(q, {"warn": 500, "crit": 5000})
    assert (st, val) == ("warn", 3000.0) and det["queries"][0]["query"] == "SELECT * FROM `t` WHERE `id` = ? AND `n` = ?"
    assert set(det["queries"][0]) == {"query_id", "calls", "total_ms", "mean_ms", "rows", "query"}


INNODB_STATUS = """
=====================================
2026-11-27 10:00:00 0x7f1 INNODB MONITOR OUTPUT
=====================================
------------------------
LATEST DETECTED DEADLOCK
------------------------
2026-11-27 09:30:12 140234567890432
*** (1) TRANSACTION:
TRANSACTION 421937, ACTIVE 5 sec starting index read
mysql tables in use 1, locked 1
LOCK WAIT 3 lock struct(s), heap size 1128, 2 row lock(s)
MySQL thread id 12, OS thread handle 140234, query id 5501 localhost 127.0.0.1 app updating
UPDATE accounts SET balance = balance - 100 WHERE email = 'alice@example.com'

*** (1) HOLDS THE LOCK(S):
RECORD LOCKS space id 2 page no 4 n bits 72 index PRIMARY of table `bank`.`accounts` trx id 421937 lock_mode X locks rec but not gap
Record lock, heap no 2 PHYSICAL RECORD: n_fields 4; compact format; info bits 0
 0: len 4; hex 80001267; asc alice@example.com;;

*** (1) WAITING FOR THIS LOCK TO BE GRANTED:
RECORD LOCKS space id 2 page no 5 n bits 72 index PRIMARY of table `bank`.`ledger` trx id 421937 lock_mode X locks rec but not gap waiting
Record lock, heap no 3 PHYSICAL RECORD: n_fields 4; compact format; info bits 0

*** (2) TRANSACTION:
TRANSACTION 421938, ACTIVE 3 sec starting index read
mysql tables in use 1, locked 1
MySQL thread id 13, OS thread handle 140235, query id 5502 10.0.0.8 report updating
UPDATE ledger SET amount = 4711 WHERE id = 3

*** (2) HOLDS THE LOCK(S):
RECORD LOCKS space id 2 page no 5 n bits 72 index PRIMARY of table `bank`.`ledger` trx id 421938 lock_mode X locks rec but not gap
Record lock, heap no 3 PHYSICAL RECORD: n_fields 4; compact format; info bits 0

*** (2) WAITING FOR THIS LOCK TO BE GRANTED:
TABLE LOCK table `bank`.`accounts` trx id 421938 lock mode IX waiting

*** WE ROLL BACK TRANSACTION (2)
------------
TRANSACTIONS
------------
Trx id counter 421940
"""


def test_mysql_deadlock_parse():
    d = my.parse_innodb_deadlock(INNODB_STATUS)
    assert d["time"] == "2026-11-27T09:30:12" and d["victim"] == "13"
    p1, p2 = d["processes"]
    assert p1 == {"id": "12", "login": "app", "database": None,
                  "query": "UPDATE accounts SET balance = balance - ? WHERE email = ?",
                  "waits_for": ["bank.ledger (PRIMARY)"], "holds": ["bank.accounts (PRIMARY)"]}
    assert p2["login"] == "report" and p2["waits_for"] == ["bank.accounts"] and p2["holds"] == ["bank.ledger (PRIMARY)"]
    res = {r["name"]: r for r in d["resources"]}
    assert res["bank.ledger (PRIMARY)"] == {"name": "bank.ledger (PRIMARY)", "mode": "X locks rec but not gap",
                                            "held_by": ["13"], "waited_by": ["12"]}
    assert res["bank.accounts"]["mode"] == "IX"
    no_literals(str(d))
    assert my.parse_innodb_deadlock("no deadlock here") is None


def test_mysql_deadlocks_recent_window():
    q = lambda now: Q({"INNODB STATUS": [("InnoDB", "", INNODB_STATUS)], "NOW()": [(now,)]})  # noqa: E731
    th = {"warn_hours": 24}
    st, val, det = my.deadlocks(q(datetime(2026, 11, 27, 12, 0)), th)
    assert (st, val) == ("warn", 1) and len(det["deadlocks"]) == 1
    assert my.deadlocks(q(datetime(2026, 11, 29, 12, 0)), th)[:2] == ("ok", 0)
    assert my.deadlocks(Q({"INNODB STATUS": [("InnoDB", "", "nothing")]}), th)[:2] == ("ok", 0)


# ---------------------------------------------------------------- Oracle

def test_oracle_version_support():
    q = lambda v: Q({"v$instance": [(v,)]})  # noqa: E731
    th = {"warn_days": 180}
    assert ora.version_support(q("12.2.0.1.0"), th, date(2026, 11, 27))[:2] == ("crit", 12)
    assert ora.version_support(q("19.0.0.0.0"), th, date(2026, 11, 27))[0] == "ok"
    assert ora.version_support(q("19.0.0.0.0"), th, date(2029, 8, 1))[0] == "warn"
    st, _, det = ora.version_support(q("23.0.0.0.0"), th, date(2026, 11, 27))
    assert st == "ok" and "not in" in det["note"]
    assert ora.version_support(q("10.2.0.5.0"), th, date(2026, 11, 27))[0] == "crit"


def test_oracle_connect_mounted_standby(monkeypatch):
    import oracledb
    creds = {"oracle_host": "stby", "oracle_username": "mon", "oracle_service_name": "orcl"}

    def boom(msg):
        def connect(**kw):
            raise oracledb.DatabaseError(msg)
        return connect

    monkeypatch.setattr(oracledb, "connect", boom("ORA-01033: ORACLE initialization or shutdown in progress"))
    with pytest.raises(RuntimeError) as e:
        ora.connect(creds)
    assert str(e.value).startswith("standby: ") and "v$dataguard_stats" in str(e.value)
    monkeypatch.setattr(oracledb, "connect", boom("ORA-01017: invalid username/password; logon denied"))
    with pytest.raises(oracledb.DatabaseError):
        ora.connect(creds)


def test_oracle_availability():
    inst = [(1, "orcl1", "OPEN", 48.0, "h1"), (2, "orcl2", "OPEN", 24.5, "h2")]
    q = Q({"gv$instance": inst, "v$database": [("PRIMARY", "READ WRITE", "ARCHIVELOG")]})
    st, val, det = ora.availability(q, {})
    assert (st, val, det["archivelog"], len(det["instances"])) == ("ok", 24.5, True, 2)
    q = Q({"gv$instance": [(1, "orcl1", "MOUNTED", 1.0, "h1")], "v$database": [("PRIMARY", "MOUNTED", "NOARCHIVELOG")]})
    assert ora.availability(q, {})[0] == "crit"
    q = Q({"gv$instance": [(1, "stby", "MOUNTED", 1.0, "h1")], "v$database": [("PHYSICAL STANDBY", "MOUNTED", "ARCHIVELOG")]})
    assert ora.availability(q, {})[0] == "ok"


def test_oracle_space_checks():
    gb = 1024 ** 3
    assert ora.fra_usage(Q({"recovery_file_dest": []}), TH)[0] == "n_a"
    assert ora.fra_usage(Q({"recovery_file_dest": [("+FRA", 0, 0, 0)]}), TH)[0] == "n_a"
    st, val, _ = ora.fra_usage(Q({"recovery_file_dest": [("+FRA", 100 * gb, 95 * gb, 5 * gb)]}), {"warn": 80, "crit": 90})
    assert (st, val) == ("crit", 90.0)

    rows = [("USERS", 10 * gb, 100 * gb, 1 * gb), ("SYSTEM", 2 * gb, 2 * gb, 0.1 * gb)]
    st, val, det = ora.tablespace_usage(Q({"dba_data_files": rows}), {"warn": 85, "crit": 95})
    assert (st, val, det["tablespaces"][0]["tablespace"]) == ("crit", 95.0, "SYSTEM")      # edge: crit is inclusive
    assert det["tablespaces"][1] == {"tablespace": "USERS", "used_gb": 9.0, "max_gb": 100.0, "used_pct": 9.0}

    q = Q({"dba_temp_free_space": [("TEMP", 10 * gb, 1 * gb)], "tempseg_usage": [(1, 99, "ETL", 8 * gb)]})
    st, val, det = ora.temp_usage(q, {"warn": 80, "crit": 95})
    assert (st, val) == ("warn", 90.0) and det["sessions"][0]["user"] == "ETL"
    q = Q({"dba_temp_free_space": [("TEMP", 10 * gb, 9 * gb)]})
    assert ora.temp_usage(q, {"warn": 80, "crit": 95})[0] == "ok" and len(q.seen) == 1   # no session lookup when fine


def test_oracle_archive_dest_and_counts():
    assert ora.archive_dest(Q({"archive_dest_status": []}), {})[0] == "n_a"
    rows = [(1, "LOG_ARCHIVE_DEST_1", "VALID", None), (2, "LOG_ARCHIVE_DEST_2", "ERROR", "ORA-16191: Primary log shipping client not logged on standby")]
    st, n, det = ora.archive_dest(Q({"archive_dest_status": rows}), {})
    assert (st, n) == ("crit", 1)
    assert ora.archive_dest(Q({"archive_dest_status": rows[:1]}), {})[0] == "ok"

    q = Q({"dba_objects": [("HR", "PACKAGE BODY", "PAY", 3)] * 3})
    assert ora.invalid_objects(q, {"warn": 1, "crit": 50})[:2] == ("warn", 3)
    assert ora.invalid_objects(Q({"dba_objects": []}), {"warn": 1, "crit": 50})[:2] == ("ok", 0)

    q = Q({"job_run_details": [("HR", "NIGHTLY", datetime(2026, 11, 27, 1, 0), 1403)]})
    st, n, det = ora.failed_jobs(q, {"warn": 1, "crit": 5})
    assert (st, n, det["jobs"][0]["job"]) == ("warn", 1, "HR.NIGHTLY")
    no_literals(str(det))

    rows = [(1, "sessions", 450, 470, " 500"), (1, "processes", 100, 120, "UNLIMITED")]
    st, val, det = ora.session_limits(Q({"resource_limit": rows}), {"warn": 80, "crit": 90})
    assert (st, val) == ("crit", 90.0) and det["limits"][1]["pct"] is None


def test_oracle_sessions_queries_deadlocks():
    q = Q({"blocking_session IS NOT NULL": [(1, 120, "APP", 31, 1, 88, "enq: TX - row lock contention",
                                            f"UPDATE t SET a = {SECRET} WHERE id = 4711")]})
    st, n, det = ora.blocking(q, {"warn": 30, "crit": 300})
    assert (st, n) == ("warn", 1) and det["sessions"][0]["blocked_by"] == ["1:88"]
    no_literals(str(det))
    q = Q({"last_call_et": [(2, 7, "APP", "ACTIVE", 2000, "SELECT 4711 FROM dual")]})
    st, n, det = ora.long_running(q, {"warn": 300, "crit": 1800})
    assert st == "crit" and "> 300" in q.seen[0] and det["sessions"][0]["query"] == "SELECT ? FROM dual"

    q = Q({"v$sqlarea": [("abc123", 2, 12000.0, 6000.0, 10, f"SELECT * FROM t WHERE x = {SECRET}")]})
    st, val, det = ora.top_queries(q, {"warn": 500, "crit": 5000})
    assert (st, val) == ("crit", 6000.0) and det["queries"][0]["query"] == "SELECT * FROM t WHERE x = ?"

    msg = "ORA-00060: Deadlock detected. See Note 60.1 at My Oracle Support for Troubleshooting ORA-60 Errors. More info in file /u01/trace/orcl_ora_4711.trc."
    q = Q({"ORA-00060": [(datetime(2026, 11, 26, 3, 0), msg)] * 7})
    st, val, det = ora.deadlocks(q, {"warn": 1, "crit": 10})
    assert (st, val, det["count_7d"]) == ("warn", 1.0, 7)
    assert det["deadlocks"][0]["time"] == "2026-11-26T03:00:00" and "orcl_ora_4711.trc" in det["deadlocks"][0]["text"]
    assert ora.deadlocks(Q({"ORA-00060": []}), {"warn": 1, "crit": 10})[:2] == ("ok", 0.0)


def test_oracle_replication_and_size():
    assert ora.replication_lag(Q({"dataguard_stats": []}), TH)[0] == "n_a"
    q = Q({"dataguard_stats": [("transport lag", "+00 00:00:05"), ("apply lag", "+00 00:01:30")]})
    assert ora.replication_lag(q, {"warn": 60, "crit": 300})[:2] == ("warn", 90)
    q = Q({"dataguard_stats": [("transport lag", None), ("apply lag", None)]})
    assert ora.replication_lag(q, TH)[0] == "warn"
    gb = 1024 ** 3
    assert ora.database_size(Q({"dba_data_files": [(4 * gb, gb, 3 * gb)]}), {})[:2] == ("ok", 4.0)
    assert ora.settings(Q({"v$parameter": [("processes", "300")]})) == {"processes": "300"}


def test_run_checks_isolates_failures():
    """Every engine's catalogue runs through run_catalogue; one broken check never stops the rest."""
    rows = run_catalogue(my.CHECKS, Q({"Uptime": [("Uptime", "3600")], "read_only": [(1, "8.4.3")],
                                       "": RuntimeError("boom")}, {"": RuntimeError("boom")}), None, my.GRANT)
    by = {r["key"]: r for r in rows}
    assert list(by) == list(my.CHECKS)
    assert by["availability"]["status"] == "ok" and by["connections"]["status"] == "error"
