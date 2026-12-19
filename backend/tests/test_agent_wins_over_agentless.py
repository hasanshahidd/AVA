"""Agentless first, then the agent on the same PC: one PC = one method, the agent wins.
- a per-asset CIS scan (and the Compliance tab's "scanned with") binds the agent's connection, not the
  older "Discovery — <host>" agentless login;
- a revoked agent's connection stops being used;
- agentless runs that only errored do not count as "already scanned" for the agent's first scan."""
import os
from types import SimpleNamespace as NS

os.environ.setdefault("SESSION_SECRET", "test-agent-wins")

import pytest  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from grc.models import ComplianceAgent, GRCUser, IntegrationConnection, ITAsset  # noqa: E402
from grc.models._37_artifact_catalog_tenant_artifacts import CompliancePluginRun  # noqa: E402
from grc.modules.compliance_plugins.services.connection_matcher import pick_for_asset  # noqa: E402
from grc.routers import agents_router as ar  # noqa: E402
import grc.modules.compliance_plugins.router as cr  # noqa: E402

DISCOVERY = NS(id=12, console_url="wsl", integration_type="linux_ssh", category="compliance",
               assigned_collector_agent_id=None, credentials_extra_json={"asset_id": 5})
AGENT = NS(id=40, console_url="wsl", integration_type="linux_ssh", category="collector",
           assigned_collector_agent_id=3, credentials_extra_json=None)


def test_agent_connection_wins_over_the_older_agentless_login():
    host = NS(id=5, host_name="wsl", ip_address="172.28.1.5", vendor=None, os_normalized="ubuntu-24.04",
              asset_type="infrastructure")
    assert pick_for_asset(host, [DISCOVERY, AGENT]) is AGENT
    assert pick_for_asset(host, [DISCOVERY]) is DISCOVERY       # no agent: agentless as before


def test_a_database_child_keeps_its_own_login_over_the_hosts_agent():
    pg = NS(id=6, host_name="wsl", ip_address="172.28.1.5", vendor="postgresql", os_normalized="postgresql-16",
            asset_type="application", parent_asset_id=5)
    login = NS(id=50, console_url="wsl", integration_type="postgres_sql", assigned_collector_agent_id=None,
               credentials_extra_json={"asset_id": 6})
    assert pick_for_asset(pg, [AGENT, login]) is login


@pytest.fixture()
def db():
    eng = create_engine("sqlite://")
    tables = [ITAsset.__table__, CompliancePluginRun.__table__, GRCUser.__table__, ComplianceAgent.__table__,
              IntegrationConnection.__table__]
    ITAsset.__table__.metadata.create_all(eng, tables=tables)
    s = sessionmaker(bind=eng, autoflush=False, future=True, expire_on_commit=False)()
    yield s
    s.close()


def test_revoking_an_agent_retires_its_connection(db, monkeypatch):
    monkeypatch.setattr(ar, "get_user_primary_tenant", lambda user, db: 1)
    agent = ComplianceAgent(tenant_id=1, agent_name="wsl", hostname="wsl", status="active")
    db.add(agent)
    db.flush()
    conn = IntegrationConnection(tenant_id=1, integration_type="linux_ssh", category="collector",
                                 connection_name="Agent · wsl", console_url="wsl",
                                 assigned_collector_agent_id=agent.id, is_active=True, status="connected")
    db.add(conn)
    db.commit()
    ar.revoke_agent(agent.id, None, current_user=NS(id=1), db=db)
    db.refresh(conn)
    assert (conn.is_active, conn.status) == (False, "revoked")


def _first_scan(db, monkeypatch, *run_statuses):
    a = ITAsset(tenant_id=1, name="wsl", asset_type="infrastructure", os_normalized="ubuntu-24.04")
    db.add(a)
    db.add(GRCUser(email="u@x", username="u", is_active=True))
    db.flush()
    for st in run_statuses:
        db.add(CompliancePluginRun(tenant_id=1, plugin_id=1, asset_id=a.id, status=st))
    db.commit()
    monkeypatch.setattr(cr, "_do_scan_all", lambda *a, **k: {"runs": [1, 2]})
    monkeypatch.setattr(cr, "_scan_lock_acquire", lambda t, a: True)
    monkeypatch.setattr(cr, "_scan_lock_release", lambda t, a: None)
    return ar._first_cis_scan(db, 1, a.id)


def test_agentless_runs_that_only_errored_do_not_block_the_agents_first_scan(db, monkeypatch):
    assert _first_scan(db, monkeypatch, "error", "error") == "queued:2"


def test_a_real_earlier_result_still_counts_as_scanned(db, monkeypatch):
    assert _first_scan(db, monkeypatch, "error", "fail") == "already_scanned"
