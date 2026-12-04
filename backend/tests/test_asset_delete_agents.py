"""Deleting an asset whose agent ran CIS checks / spawned another agent (real Postgres FKs).

Prod 4 Dec 2026: deleting tracked PostgreSQL #143 returned 409 because grc_compliance_plugin_runs
.executed_by_agent_id still pointed at the asset's (revoked) agent."""
import importlib

from tests.pg_scratch import scratch_session

assets_router = importlib.import_module("grc.routers.assets_router")


def test_delete_asset_whose_agent_has_runs_and_children():
    from grc.models import (ComplianceAgent, CompliancePlugin, CompliancePluginRun, IntegrationConnection, ITAsset,
                            Tenant)
    from sqlalchemy import text
    with scratch_session(full_schema=True) as db:
        for t in ("grc_license_assignments",):      # created outside Base.metadata on real tenants
            db.execute(text(f"CREATE TABLE IF NOT EXISTS {t} (asset_id integer)"))
        db.add(Tenant(id=1, name="t1", slug="t1"))
        db.flush()
        host = ITAsset(tenant_id=1, name="host", asset_type="infrastructure", status="active")
        sw = ITAsset(tenant_id=1, name="PostgreSQL @ host", asset_type="application", status="active")
        db.add_all([host, sw])
        db.flush()
        os_agent = ComplianceAgent(tenant_id=1, agent_name="os", asset_id=sw.id)
        db.add(os_agent)
        db.flush()
        child = ComplianceAgent(tenant_id=1, agent_name="child", asset_id=host.id, spawned_from_agent_id=os_agent.id)
        plugin = CompliancePlugin(tenant_id=1, plugin_key="k", benchmark="b", rule_id="1", title="t",
                                  runner_type="shell", check_definition={})
        db.add_all([child, plugin])
        db.flush()
        run = CompliancePluginRun(tenant_id=1, plugin_id=plugin.id, status="passed", asset_id=sw.id,
                                  executed_by_agent_id=os_agent.id)
        conn = IntegrationConnection(tenant_id=1, connection_name="Software agent · PostgreSQL", category="collector",
                                     integration_type="postgres_sql", console_url="host", is_active=True,
                                     status="connected", assigned_collector_agent_id=os_agent.id)
        db.add_all([run, conn])
        db.commit()

        sw_id, agent_id = sw.id, os_agent.id
        assets_router._purge_asset_references(db, sw)
        db.delete(sw)
        db.commit()

        db.refresh(run)
        db.refresh(child)
        db.refresh(conn)
        assert conn.is_active is False and conn.status == "revoked"            # agent login dies with the agent
        assert db.get(ITAsset, sw_id) is None and db.get(ComplianceAgent, agent_id) is None
        assert run.asset_id is None and run.executed_by_agent_id is None      # CIS evidence kept, detached
        assert child.spawned_from_agent_id is None                             # other asset's agent kept
