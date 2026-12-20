"""Shell (linux_ssh) rules routed to a Linux OS agent: from 1.3.3 the agent runs them; an older agent never did, so they
waited forever (prod: 41 nginx rules pending on asset #146). Such a rule now runs over an SSH login for the host when
one exists, else closes as an error that says why; rows already pending are closed when the agent next polls."""
from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import CompliancePluginRun, CredentialProfile, IntegrationConnection, ITAsset
from grc.models._37_artifact_catalog_tenant_artifacts import ComplianceAgent
from grc.modules.compliance_plugins.services import run_service as rs
from grc.routers import agents_router as ar


def _agent(**k):
    return SimpleNamespace(**{"mode": "endpoint", "os_family": "linux", "agent_version": "1.3.2", **k})


def test_which_agents_cannot_run_shell_checks():
    gap = rs.agent_shell_gap(_agent())
    assert gap.startswith("Not checked: this host's CAIVA agent 1.3.2 can't run shell checks") and "SSH login" in gap
    assert rs.agent_shell_gap(_agent(agent_version=None)) is not None
    for ok in (_agent(agent_version="1.3.3"), _agent(agent_version="1.3.10"), _agent(agent_version="2.0"),
               _agent(os_family="macos"), _agent(os_family="windows"), _agent(mode="sw:nginx"), None):
        assert rs.agent_shell_gap(ok) is None, ok


class _Q:
    def __init__(self, rows):
        self.rows = rows

    def join(self, *a, **k):
        return self

    def filter(self, *a, **k):
        return self

    def all(self):
        return self.rows

    def first(self):   # AI-usage lookups (holds_history / wants_reading): no AI sources in these tests
        return None


@pytest.mark.parametrize("version,shipped", [("1.3.2", False), ("1.3.3", True)])
def test_agent_jobs_ship_shell_checks_only_to_agents_that_run_them(monkeypatch, version, shipped):
    import grc.modules.compliance_plugins.services.run_service as rsm
    agent = SimpleNamespace(id=37, tenant_id=1, pending_scan_at=None, asset_id=121, os_family="linux",
                            mode="endpoint", agent_version=version)
    nginx = SimpleNamespace(id=1, rule_id="2.2.1", plugin_key="k", benchmark="CIS_NGINX", runner_type="linux_ssh",
                            check_definition={"command": "grep -E '^user' /etc/nginx/nginx.conf"})
    db = SimpleNamespace(query=lambda *a: _Q([(SimpleNamespace(id=500), nginx)]), commit=lambda: None)
    closed = []
    monkeypatch.setattr(ar, "_agent_by_api_token", lambda db, auth: agent)
    monkeypatch.setattr(ar, "_software_requests", lambda db, a: [])
    monkeypatch.setattr(rsm, "_finalize_run", lambda db, run, result, **k: closed.append((run.id, result.status, result.summary)))
    out = ar.agent_jobs(authorization="Bearer x", db=db)
    if shipped:
        assert closed == [] and out["jobs"][0]["sh"]["command"].startswith("grep")
    else:
        assert out["jobs"] == [] and closed[0][:2] == (500, "error") and "1.3.2 can't run shell checks" in closed[0][2]


@pytest.fixture()
def db():
    eng = create_engine("sqlite://")
    tables = [ITAsset.__table__, ComplianceAgent.__table__, IntegrationConnection.__table__,
              CredentialProfile.__table__, CompliancePluginRun.__table__]
    ITAsset.__table__.metadata.create_all(eng, tables=tables)
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    yield s
    s.close()


def _host_with_old_agent(db):
    host = ITAsset(tenant_id=1, name="tor1", asset_type="server", host_name="tor1", ip_address="10.9.8.7", os_family="linux",
                   os_normalized="ubuntu-24.04")
    db.add(host)
    db.commit()
    nginx = ITAsset(tenant_id=1, name="nginx @ tor1", host_name="tor1", ip_address="10.9.8.7", os_family="linux",
                    os_normalized="nginx-1.24", parent_asset_id=host.id, asset_type="application")
    agent = ComplianceAgent(tenant_id=1, asset_id=host.id, agent_name="os", mode="endpoint", status="active",
                            os_family="linux", agent_version="1.3.2", api_token_hash="y" * 64, created_at=datetime.utcnow())
    db.add_all([nginx, agent])
    db.commit()
    conn = IntegrationConnection(tenant_id=1, connection_name="Agent", console_url="tor1", integration_type="linux_ssh",
                                 is_active=True, assigned_collector_agent_id=agent.id)
    db.add(conn)
    db.commit()
    return host, nginx, conn


def _scan(db, monkeypatch, nginx, conn):
    ran = []
    monkeypatch.setattr(rs, "run_check", lambda rt, cd, creds: ran.append(rt) or SimpleNamespace(status="passed"))
    monkeypatch.setattr(rs, "resolve_credentials_for_connection", lambda c, asset_ip=None: {"conn": c.id})
    monkeypatch.setattr(rs, "_finalize_run", lambda db, run, result, **k: (run, result))
    plugin = SimpleNamespace(id=9, rule_id="1", benchmark="CIS_NGINX", remediation=None, runner_type="linux_ssh", check_definition={"command": "nginx -V"})
    run, result = rs.execute_plugin(db, tenant_id=1, user_id=1, plugin=plugin, asset=nginx, connection=conn)
    return run, result, ran


def test_an_old_agent_with_no_ssh_login_closes_the_rule_with_the_reason(db, monkeypatch):
    _, nginx, conn = _host_with_old_agent(db)
    run, result, ran = _scan(db, monkeypatch, nginx, conn)
    assert ran == [] and run.status != "pending" and run.executed_by_agent_id is None
    assert result.status == "error" and "add an SSH login" in result.summary


def test_an_old_agent_falls_back_to_the_hosts_saved_ssh_login(db, monkeypatch):
    _, nginx, conn = _host_with_old_agent(db)
    db.add(CredentialProfile(tenant_id=1, name="tor1 ssh", kind="ssh", username="audit", secret_encrypted="enc",
                             applies_to_cidrs=["10.9.8.7/32"], is_active=True))
    db.add(CredentialProfile(tenant_id=1, name="fleet ssh", kind="ssh", username="x", secret_encrypted="enc",
                             applies_to_cidrs=[], is_active=True))   # a fleet login is never tried unasked
    db.commit()
    run, result, ran = _scan(db, monkeypatch, nginx, conn)
    ssh = db.query(IntegrationConnection).filter(IntegrationConnection.assigned_collector_agent_id.is_(None)).one()
    assert ran == ["linux_ssh"] and run.connection_id == ssh.id and ssh.username == "audit" and ssh.console_url == "tor1"
    assert db.get(IntegrationConnection, conn.id).assigned_collector_agent_id is not None   # the agent's row untouched


def test_a_current_agent_still_gets_the_job(db, monkeypatch):
    _, nginx, conn = _host_with_old_agent(db)
    db.query(ComplianceAgent).update({"agent_version": "1.3.3"})
    db.commit()
    monkeypatch.setattr(rs, "run_check", lambda *a: pytest.fail("the agent runs it"))
    plugin = SimpleNamespace(id=9, rule_id="1", benchmark="CIS_NGINX", remediation=None, runner_type="linux_ssh", check_definition={"command": "nginx -V"})
    run = rs.execute_plugin(db, tenant_id=1, user_id=1, plugin=plugin, asset=nginx, connection=conn)
    assert run.status == "pending" and run.executed_by_agent_id is not None
