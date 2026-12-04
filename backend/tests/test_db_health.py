"""Database health checks: Postgres checks against the real test server (read-only), threshold
logic, per-check isolation, run storage + asset link, scheduler due logic and settings validation."""
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy.engine import make_url

from grc.modules.db_health import postgres_checks as pc
from grc.modules.db_health import service
from tests.pg_scratch import _admin_url, scratch_session

STATUSES = {"ok", "warn", "crit", "error", "n_a"}


def _creds(**over):
    u = make_url(_admin_url())
    c = {"postgres_host": u.host or "localhost", "postgres_port": u.port or 5432, "postgres_username": u.username,
         "postgres_password": u.password, "postgres_database": u.database or "postgres", "timeout": 3}
    c.update(over)
    return c


def _pg():
    try:
        return service.ENGINES["postgres_sql"].connect(_creds())
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"Postgres not reachable: {exc.__class__.__name__}")


def test_checks_run_on_real_postgres():
    conn = _pg()
    try:
        rows = pc.run_checks(conn)
    finally:
        conn.close()
    by = {r["key"]: r for r in rows}
    assert list(by) == list(pc.CHECKS)
    assert all(r["status"] in STATUSES for r in rows), [(r["key"], r["status"], r["detail"]) for r in rows]
    assert by["availability"]["status"] == "ok" and by["availability"]["value"] >= 0
    assert by["connections"]["detail"]["max"] > 0 and by["database_size"]["value"] >= 0
    assert not [r for r in rows if r["status"] == "error"], [r["detail"] for r in rows if r["status"] == "error"]


def test_threshold_override_and_check_isolation(monkeypatch):
    def boom_denied(q, th):
        raise RuntimeError("permission denied for view pg_stat_replication")

    def boom(q, th):
        raise RuntimeError("something broke")

    cat = dict(pc.CHECKS)
    cat["replication_lag"] = (*cat["replication_lag"][:2], boom_denied, cat["replication_lag"][3])
    cat["dead_tuples"] = (*cat["dead_tuples"][:2], boom, cat["dead_tuples"][3])
    monkeypatch.setattr(pc, "CHECKS", cat)
    conn = _pg()
    try:
        rows = {r["key"]: r for r in pc.run_checks(conn, {"connections": {"warn": 0, "crit": 1000}})}
    finally:
        conn.close()
    assert rows["connections"]["status"] == "warn" and rows["connections"]["thresholds"] == {"warn": 0, "crit": 1000}
    assert rows["replication_lag"]["status"] == "n_a" and "pg_monitor" in rows["replication_lag"]["detail"]["note"]
    assert rows["dead_tuples"]["status"] == "error"
    assert rows["database_size"]["status"] == "ok"          # later checks still ran


def test_version_support_eol():
    th = {"warn_days": 180}
    q = lambda v: (lambda sql: [(str(v),)])  # noqa: E731
    assert pc.version_support(q(130010), th, date(2026, 11, 27))[0] == "crit"
    assert pc.version_support(q(140012), th, date(2026, 6, 1))[0] == "warn"
    assert pc.version_support(q(170002), th, date(2026, 11, 27))[0] == "ok"
    assert pc.version_support(q(110000), th, date(2026, 11, 27))[0] == "crit"


def test_run_connection_stores_and_links_asset(monkeypatch):
    from grc.models import DbHealthRun, IntegrationConnection, ITAsset, Tenant
    from grc.modules.compliance_plugins.services import credentials
    good = _creds()
    _pg().close()
    with scratch_session(full_schema=True) as db:
        db.add(Tenant(id=1, name="t1", slug="t1"))
        db.flush()
        a = ITAsset(tenant_id=1, name="pg-01", host_name=good["postgres_host"], asset_type="infrastructure")
        c = IntegrationConnection(tenant_id=1, connection_name="pg", integration_type="postgres_sql",
                                  category="database", console_url=good["postgres_host"], is_active=True)
        my = IntegrationConnection(tenant_id=1, connection_name="my", integration_type="mysql_sql",
                                   category="database", console_url="db-02", is_active=True)
        db.add_all([a, c, my])
        db.commit()

        from grc.modules.workflows.models import WfEvent
        WfEvent.__table__.create(db.get_bind(), checkfirst=True)     # workflows keep their own metadata
        creds = {c.id: good}
        monkeypatch.setattr(credentials, "resolve_credentials_for_connection", lambda conn: creds[conn.id])
        run = service.run_connection(db, c, trigger="manual")
        assert run.id and run.asset_id == a.id and run.status in {"ok", "warn", "crit"} and run.error is None
        assert sum(v for v in run.summary.values() if isinstance(v, int)) == len(pc.CHECKS) + 2   # + config + schema baselines
        extra = {r["key"]: r for r in run.results[-2:]}
        assert extra["config_changes"]["detail"]["note"] == "baseline recorded"
        assert extra["schema_changes"]["detail"]["note"] == "baseline recorded" and extra["schema_changes"]["detail"]["_snapshot"]
        if good.get("postgres_password"):
            assert good["postgres_password"] not in str(service.serialise(run))     # the secret itself never stored

        ev = db.query(WfEvent).filter(WfEvent.name == "health.status_changed").all()
        assert len(ev) == 1 and ev[0].payload["connection_id"] == c.id and ev[0].payload["old_status"] is None

        # unreachable database: stored as crit with a connect error, never raised
        creds[c.id] = _creds(postgres_port=1)
        bad = service.run_connection(db, c)
        assert bad.status == "crit" and bad.error.startswith("could not connect") and bad.results == []
        assert db.query(WfEvent).filter(WfEvent.name == "health.status_changed").count() == (1 if run.status == "crit" else 2)

        creds[my.id] = {"mysql_host": "127.0.0.9", "mysql_port": 1, "mysql_username": "x", "mysql_password": "y", "timeout": 2}
        mrun = service.run_connection(db, my)                     # supported now: unreachable -> stored as crit
        assert mrun.status == "crit" and mrun.error.startswith("could not connect")

        # scheduler: hourly default -> nothing due right after a run; disabled -> never
        creds[c.id] = good
        assert service.run_due(db, 1)["ran"] == 0
        assert service.run_due(db, 1, now=datetime.utcnow() + timedelta(hours=2))["ran"] == 2      # pg + mysql
        c.provider_config = {"db_health": {"enabled": False}}
        my.provider_config = {"db_health": {"enabled": False}}
        db.commit()
        assert service.run_due(db, 1, now=datetime.utcnow() + timedelta(hours=5))["ran"] == 0

        # retention: runs older than 30 days are pruned
        old = DbHealthRun(tenant_id=1, connection_id=c.id, engine="postgres_sql", status="ok",
                          started_at=datetime.utcnow() - timedelta(days=40))
        db.add(old)
        db.commit()
        service.run_due(db, 1)
        assert db.query(DbHealthRun).filter(DbHealthRun.id == old.id).count() == 0

        tr = service.trend(db, c.id, 7)
        assert len(tr["runs"]) >= 3 and len(tr["checks"]["connections"]) >= 2
        assert [p["t"] for p in tr["checks"]["connections"]] == sorted(p["t"] for p in tr["checks"]["connections"])
        latest = service.last_run(db, c.id)
        mine = service.for_asset(db, [1], a.id)
        assert latest.asset_id == a.id and [m["run"]["id"] for m in mine] == [latest.id]
        assert service.for_asset(db, [2], a.id) == []          # other tenant sees nothing

        rows = {r["engine"]: r for r in service.connection_rows(db, [1])}
        assert rows["postgres_sql"]["supported"] and rows["postgres_sql"]["last_run"]["status"]
        assert rows["mysql_sql"]["supported"] is True and rows["mysql_sql"]["last_run"]["status"] == "crit"


def test_validate_settings():
    ok = service.validate_settings("postgres_sql", {"schedule": "*/15 * * * *", "enabled": False,
                                                    "thresholds": {"connections": {"warn": 70}}})
    assert ok == {"schedule": "*/15 * * * *", "enabled": False, "thresholds": {"connections": {"warn": 70.0}}}
    for bad in ({"schedule": "hourly"},
                {"thresholds": {"nope": {"warn": 1}}},
                {"thresholds": {"availability": {"warn": 1}}},          # check without thresholds
                {"thresholds": {"connections": {"warn": 95}}},          # warn > default crit 90
                {"thresholds": {"connections": {"crit": -1}}},
                {"thresholds": {"connections": {"bogus": 1}}}):
        with pytest.raises(ValueError):
            service.validate_settings("postgres_sql", bad)


def _res(**statuses):
    return [{"key": k, "label": k, "unit": "", "status": s, "value": 1, "thresholds": {}, "detail": {}} for k, s in statuses.items()]


def test_findings_lifecycle(monkeypatch):
    from grc.models import DbHealthRun, IntegrationConnection, ITAsset, Tenant, Vulnerability, VulnerabilityAssetLink
    from grc.modules.db_health import findings
    with scratch_session(full_schema=True) as db:
        db.add(Tenant(id=1, name="t1", slug="t1"))
        db.flush()
        a = ITAsset(tenant_id=1, name="pg-01", host_name="pg-01", asset_type="infrastructure")
        c = IntegrationConnection(tenant_id=1, connection_name="pg", integration_type="postgres_sql",
                                  category="database", console_url="pg-01", is_active=True)
        db.add_all([a, c])
        db.commit()

        def step(results=None, error=None, asset=True):
            r = DbHealthRun(tenant_id=1, connection_id=c.id, asset_id=a.id if asset else None, engine="postgres_sql",
                            status="crit", results=results or [], summary={}, error=error)
            db.add(r)
            db.commit()
            return findings.sync(db, c, r)

        def wrap():
            return db.query(Vulnerability).filter_by(vuln_id=f"DBH-{c.id}-wraparound").one_or_none()

        assert step(_res(wraparound="crit"))["created"] == 0 and wrap() is None          # one bad sample: no finding
        assert step(_res(wraparound="crit"))["created"] == 1
        v = wrap()
        assert (v.severity, v.status, v.source) == ("critical", "open", "db_health") and "VACUUM" in v.recommendation
        assert db.query(VulnerabilityAssetLink).filter_by(vulnerability_id=v.id, asset_id=a.id).count() == 1
        assert step(_res(wraparound="crit"))["updated"] == 1 and db.query(Vulnerability).count() == 1
        assert step(_res(wraparound="warn"))["resolved"] == 0 and wrap().status == "open"   # still unhealthy
        assert step(_res(wraparound="error"))["resolved"] == 0 and wrap().status == "open"  # unknown: no change
        assert step(_res(wraparound="ok"))["resolved"] == 1 and wrap().status == "resolved"
        step(_res(wraparound="crit"))
        assert step(_res(wraparound="crit"))["updated"] == 1 and wrap().status == "open"    # came back: reopened

        # accepted risk stays accepted, even when healthy again
        wrap().status = "accepted"
        db.commit()
        step(_res(wraparound="ok"))
        assert wrap().status == "accepted"

        # could not connect twice -> availability finding; healthy run resolves it
        step(error="could not connect: timeout")
        step(error="could not connect: timeout")
        av = db.query(Vulnerability).filter_by(vuln_id=f"DBH-{c.id}-availability").one()
        assert av.status == "open" and "timeout" in av.description
        step(_res(availability="ok"))
        db.refresh(av)
        assert av.status == "resolved"

        # no linked asset -> no findings at all
        n = db.query(Vulnerability).count()
        step(_res(blocking="crit"), asset=False)
        assert step(_res(blocking="crit"), asset=False) == {"created": 0, "updated": 0, "resolved": 0}
        assert db.query(Vulnerability).count() == n


def test_top_queries():
    th = {"warn": 500, "crit": 5000}

    def fake(installed, rows, new_cols=True):
        def q(sql):
            if "pg_extension" in sql:
                return [(1,)] if installed else []
            if "pg_attribute" in sql:
                return [("total_exec_time",), ("mean_exec_time",)] if new_cols else [("total_time",), ("mean_time",)]
            assert ("mean_exec_time" in sql) == new_cols
            return rows
        return q

    assert pc.top_queries(fake(False, []), th)[0] == "n_a"
    rows = [("1", 4, 24000.0, 6000.0, 4, "SELECT * FROM t WHERE id = $1"), ("2", 9, 900.0, 100.0, 9, "SELECT 1")]
    st, val, det = pc.top_queries(fake(True, rows), th)
    assert (st, val) == ("crit", 6000.0) and det["queries"][0]["query"].endswith("$1")
    assert pc.top_queries(fake(True, rows[1:], new_cols=False), th)[:2] == ("ok", 100.0)


class FakeSnmp:
    def __init__(self, uptime_ticks=36_000_000, ifaces=None):
        from grc.modules.db_health import snmp_checks as sc
        self.sc, self.uptime, self.ifaces = sc, uptime_ticks, ifaces or {}

    def get(self, oid):
        return {self.sc.UPTIME: self.uptime, self.sc.NAME: "sw-01"}.get(oid)

    def walk(self, base):
        col = next((k for k, v in self.sc.COL.items() if base == self.sc.IF + v), None)
        if col is None:                     # LLDP / CDP tables: this fake device has no neighbours
            return {}
        return {i: r.get(col) for i, r in self.ifaces.items()}

    def close(self):
        pass


def test_snmp_checks():
    from grc.modules.db_health import snmp_checks as sc
    ifaces = {
        "1": dict(descr="Gi0/1", admin=1, oper=1, in_ucast=100000, out_ucast=100000, in_err=10, out_err=0),
        "2": dict(descr="Gi0/2", admin=1, oper=2, in_ucast=0, out_ucast=0, in_err=0, out_err=0),       # enabled but down
        "3": dict(descr="Gi0/3", admin=2, oper=2, in_ucast=0, out_ucast=0, in_err=0, out_err=0),       # shut on purpose
        "4": dict(descr="Gi0/4", admin=1, oper=1, in_ucast=5000, out_ucast=5000, in_err=200, out_err=0),  # 2 % errors
    }
    rows = {r["key"]: r for r in sc.run_checks(FakeSnmp(ifaces=ifaces))}
    assert rows["availability"]["status"] == "ok" and rows["availability"]["value"] == 100.0
    assert rows["interfaces_down"]["status"] == "warn" and [x["name"] for x in rows["interfaces_down"]["detail"]["interfaces"]] == ["Gi0/2"]
    assert rows["interface_errors"]["status"] == "crit" and rows["interface_errors"]["value"] == 2.0
    assert sc.run_checks(FakeSnmp(uptime_ticks=6000))[0]["status"] == "warn"       # restarted a minute ago


def test_snmp_engine_end_to_end(monkeypatch):
    from grc.models import IntegrationConnection, ITAsset, Tenant
    from grc.modules.compliance_plugins.services import credentials
    real = service.ENGINES["snmp_v2c"]
    up = {"1": dict(descr="Gi0/1", admin=1, oper=1, in_ucast=0, out_ucast=0, in_err=0, out_err=0)}
    monkeypatch.setitem(service.ENGINES, "snmp_v2c", SimpleNamespace(connect=lambda creds: FakeSnmp(ifaces=up), run_checks=real.run_checks, CHECKS=real.CHECKS))
    monkeypatch.setattr(credentials, "resolve_credentials_for_connection", lambda c: {"snmp_host": "10.0.0.1"})
    with scratch_session(full_schema=True) as db:
        db.add(Tenant(id=1, name="t1", slug="t1"))
        db.flush()
        a = ITAsset(tenant_id=1, name="sw-01", host_name="sw-01", ip_address="10.0.0.1", asset_type="network")
        c = IntegrationConnection(tenant_id=1, connection_name="core switch", integration_type="snmp_v2c",
                                  category="network", console_url="10.0.0.1", is_active=True)
        db.add_all([a, c])
        db.commit()
        run = service.run_connection(db, c, trigger="manual")
        assert (run.status, run.asset_id, len(run.results)) == ("ok", a.id, len(real.CHECKS))
        assert service.connection_rows(db, [1])[0]["supported"] is True



def test_all_checks_unreadable_is_not_healthy_and_standby_is_na(monkeypatch):
    from grc.models import IntegrationConnection, Tenant
    from grc.modules.compliance_plugins.services import credentials
    monkeypatch.setattr(credentials, "resolve_credentials_for_connection", lambda c: {"oracle_host": "ora"})

    def na(target, overrides):
        return [{"key": "availability", "label": "up", "unit": "", "thresholds": {}, "status": "ok", "value": 1, "detail": {}},
                {"key": "tablespace_usage", "label": "ts", "unit": "%", "thresholds": {"warn": 85, "crit": 95}, "status": "n_a",
                 "value": None, "detail": {"denied": True}}]

    with scratch_session(full_schema=True) as db:
        db.add(Tenant(id=1, name="t1", slug="t1"))
        db.flush()
        c = IntegrationConnection(tenant_id=1, connection_name="ora", integration_type="oracle_sql", category="database",
                                  console_url="ora", is_active=True)
        db.add(c)
        db.commit()
        monkeypatch.setitem(service.ENGINES, "oracle_sql", SimpleNamespace(connect=lambda cr: SimpleNamespace(close=lambda: None), run_checks=na, CHECKS={}))
        assert service.run_connection(db, c).status == "warn"

        def standby(cr):
            raise RuntimeError("standby: database is MOUNTED (physical standby)")
        monkeypatch.setitem(service.ENGINES, "oracle_sql", SimpleNamespace(connect=standby, run_checks=na, CHECKS={}))
        r = service.run_connection(db, c)
        assert (r.status, r.error, r.results[0]["status"]) == ("ok", None, "n_a")
