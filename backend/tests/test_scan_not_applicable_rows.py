"""A rule a scan decides without running it (another OS, or no login here can run it) still gets a result row, so
the scan reaches its total and the newest verdict replaces an older one (deploy 9.1: a PG18-on-Windows rescan stuck
at 39 of 47 because a newer, never-run agent command hid the running agent and its 8 Linux-only rules were dropped)."""
from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import IntegrationConnection, ITAsset
from grc.models._37_artifact_catalog_tenant_artifacts import ComplianceAgent
from grc.modules.compliance_plugins import router as cr
from grc.modules.compliance_plugins.runners.registry import RunnerResult
from grc.modules.compliance_plugins.services import run_service as rs


@pytest.fixture()
def db():
    eng = create_engine("sqlite://")
    tables = [ITAsset.__table__, ComplianceAgent.__table__, IntegrationConnection.__table__]
    ITAsset.__table__.metadata.create_all(eng, tables=tables)
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    yield s
    s.close()


def test_a_newer_never_run_agent_command_does_not_hide_the_running_agent(db):
    pg = ITAsset(tenant_id=1, name="PostgreSQL @ win", asset_type="application", os_normalized="postgresql-18")
    db.add(pg)
    db.commit()
    running = ComplianceAgent(tenant_id=1, asset_id=pg.id, agent_name="run", mode="sw:postgresql", status="active",
                              enrollment_token_hash="x" * 64, api_token_hash="y" * 64, created_at=datetime.utcnow())
    db.add(running)
    db.commit()
    conn = IntegrationConnection(tenant_id=1, connection_name="agent", console_url="agent://", integration_type="postgres_sql", is_active=True,
                                 assigned_collector_agent_id=running.id)
    newer = ComplianceAgent(tenant_id=1, asset_id=pg.id, agent_name="issued", mode="sw:postgresql", status="pending",
                            enrollment_token_hash="z" * 64, api_token_hash=None, created_at=datetime.utcnow())
    db.add_all([conn, newer])
    db.commit()
    got, extra = cr._software_agent_connection(db, 1, pg)
    assert got is not None and got.id == conn.id and extra == ("linux_ssh", "windows_winrm")


def test_wrong_os_reason_is_plain():
    r = rs.agent_not_applicable({"command": "grep x /etc/postgresql"}, "linux_ssh", "windows")
    assert r.status == "skipped" and r.summary == "Not applicable: Linux-only rule; this host runs Windows."
    w = rs.agent_not_applicable({"command": "Get-Service"}, "windows_winrm", "linux")
    assert w.summary == "Not applicable: Windows-only rule; this host runs Linux."


class _DB:
    def __init__(self):
        self.added = []

    def add(self, o):
        self.added.append(o)

    def flush(self, *a):
        pass

    commit = refresh = flush


def test_record_result_writes_a_finished_row(monkeypatch):
    seen = []
    monkeypatch.setattr(rs, "_finalize_run", lambda db, run, result, **k: seen.append((run, result.status)) or run)
    plugin = SimpleNamespace(id=5, remediation="fix it")
    res = RunnerResult(status="skipped", summary="Not applicable: Linux-only rule; this host runs Windows.")
    run = rs.record_result(_DB(), tenant_id=1, user_id=2, plugin=plugin, asset=SimpleNamespace(id=144), result=res)
    assert seen == [(run, "skipped")] and run.asset_id == 144 and run.plugin_id == 5 and run.triggered_by == "scan_all"


def test_agentless_scan_marks_a_linux_rule_on_windows_not_applicable(monkeypatch):
    monkeypatch.setattr(rs, "run_check", lambda *a, **k: pytest.fail("a Linux-only rule must not run on Windows"))
    monkeypatch.setattr(rs, "_finalize_run", lambda db, run, result, **k: result)
    plugin = SimpleNamespace(id=5, rule_id="1", benchmark="CIS_Ubuntu", remediation=None, runner_type="linux_ssh", check_definition={"command": "ls /etc"})
    host = SimpleNamespace(id=144, os_family="windows", ip_address=None)
    out = rs.execute_plugin(_DB(), tenant_id=1, user_id=2, plugin=plugin, asset=host, connection=None)
    assert out.status == "skipped" and "this host runs Windows" in out.summary
