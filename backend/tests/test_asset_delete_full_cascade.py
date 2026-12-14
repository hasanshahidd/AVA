"""Deleting an asset removes its data in every module (owner rule): AI usage + AI items, findings only on it,
pentest / network rows. A shared Help Desk ticket survives with a note; one auto-raised from the asset's own
finding is cancelled. Another asset's rows are untouched. Real Postgres (the purge uses ANY(:array))."""
import hashlib
import importlib
from datetime import date, datetime

from sqlalchemy import text

from tests.pg_scratch import scratch_session

assets_router = importlib.import_module("grc.routers.assets_router")


def _ai_usage(db, host_id, fp):
    from grc.modules.ai_observability.models import (AiObsEvalJob, AiObsMetricPoint, AiObsNetUsage, AiObsPayload,
                                                     AiObsRuleHit, AiObsSession, AiObsSource, AiObsSpan, AiObsTurn)
    now = datetime.utcnow()
    src = AiObsSource(tenant_id=1, fingerprint=fp, service_name="Claude Code", host_asset_id=host_id)
    db.add(src)
    db.flush()
    ses = AiObsSession(tenant_id=1, source_id=src.id, session_key=f"s{host_id}", started_at=now, last_at=now)
    db.add(ses)
    db.flush()
    turn = AiObsTurn(tenant_id=1, session_id=ses.id, source_id=src.id, trace_id=f"t{host_id}", started_at=now,
                     ended_at=now)
    db.add(turn)
    db.flush()
    db.add_all([
        AiObsSpan(tenant_id=1, turn_id=turn.id, span_id="x", kind="llm", name="chat", started_at=now),
        AiObsPayload(tenant_id=1, turn_id=turn.id, role="user", text="hi"),
        AiObsMetricPoint(tenant_id=1, source_id=src.id, name="tokens", ts=now, value=1.0, series="s"),
        AiObsRuleHit(tenant_id=1, rule="data_leak", severity="high", source_id=src.id, session_id=ses.id),
        AiObsEvalJob(tenant_id=1, name="j", judge_connection_id=1, judge_model="m", source_id=src.id),
        AiObsNetUsage(tenant_id=1, host_asset_id=host_id, day=date.today(), service="openai", origin="agent",
                      first_seen=now, last_seen=now),
    ])
    return src


def _count(db, table, where="true"):
    return db.execute(text(f"SELECT count(*) FROM {table} WHERE {where}")).scalar()


def test_delete_purges_every_module_and_detaches_shared_rows(monkeypatch):
    from grc.models import (ComplianceAgent, HDConfigurationItem, HDTicket, HDTicketComment, HDTicketStatus,
                            IntegrationConnection, ITAsset, NetAlarm, PentestRun, PentestRunFinding, Tenant, Vulnerability,
                            VulnerabilityAssetLink, VulnRemediationPlan, VulnTicketLink)
    from grc.modules.ai_inventory.models import AiCriticalityItem
    from grc.modules.ai_observability.models import AiObsSource
    with scratch_session(full_schema=True) as db:
        db.execute(text("CREATE TABLE IF NOT EXISTS grc_license_assignments (asset_id integer)"))
        db.add(Tenant(id=1, name="t1", slug="t1"))
        db.flush()
        pc = ITAsset(tenant_id=1, name="PC-01", asset_type="infrastructure", status="active")
        other = ITAsset(tenant_id=1, name="PC-02", asset_type="infrastructure", status="active")
        db.add_all([pc, other])
        db.flush()
        pc_id, other_id = pc.id, other.id

        # AI usage: a local-usage source of each host (+ an unlinked one only SUGGESTED for the PC)
        _ai_usage(db, pc_id, hashlib.sha256(f"local|{pc_id}|claude-code".encode()).hexdigest())
        _ai_usage(db, other_id, hashlib.sha256(f"local|{other_id}|claude-code".encode()).hexdigest())
        suggested = AiObsSource(tenant_id=1, fingerprint="otel-1", service_name="app", suggested_host_id=pc_id)
        db.add_all([suggested,
                    AiCriticalityItem(tenant_id=1, host_asset_id=pc_id, catalogue_key="claude-code", name="Claude"),
                    AiCriticalityItem(tenant_id=1, host_asset_id=other_id, catalogue_key="cursor", name="Cursor")])

        # findings: own (with a plan + auto ticket), shared with the other PC, the other PC's own
        own, shared, theirs = (Vulnerability(tenant_id=1, vuln_id=f"V-{i}", title=i, severity="high")
                               for i in ("own", "shared", "theirs"))
        db.add_all([own, shared, theirs])
        db.flush()
        db.add_all([VulnerabilityAssetLink(vulnerability_id=own.id, asset_id=pc_id),
                    VulnerabilityAssetLink(vulnerability_id=shared.id, asset_id=pc_id),
                    VulnerabilityAssetLink(vulnerability_id=shared.id, asset_id=other_id),
                    VulnerabilityAssetLink(vulnerability_id=theirs.id, asset_id=other_id),
                    VulnRemediationPlan(tenant_id=1, vulnerability_id=own.id, title="p", summary="s",
                                        fix_artifact="f", rationale="r")])

        # pentest / network / agent rows on each PC
        run = PentestRun(tenant_id=1)
        db.add(run)
        db.flush()
        from grc.models import CompliancePlugin, CompliancePluginRun
        plugin = CompliancePlugin(plugin_key="cis-x", benchmark="CIS X", rule_id="1.1", title="t", runner_type="ssh",
                                  check_definition={})
        db.add(plugin)
        db.flush()
        for aid in (pc_id, other_id):
            db.add_all([PentestRunFinding(tenant_id=1, run_id=run.id, asset_id=aid),
                        CompliancePluginRun(tenant_id=1, plugin_id=plugin.id, asset_id=aid, status="passed"),
                        NetAlarm(tenant_id=1, asset_id=aid, key=f"k{aid}", kind="down", source="snmp",
                                 severity="high", title="down"),
                        ComplianceAgent(tenant_id=1, agent_name=f"a{aid}", asset_id=aid)])

        # Help Desk: a ticket on the PC's CI (shared -> note) and one auto-raised from the own finding (-> cancel)
        open_st = HDTicketStatus(tenant_id=1, label_agent="Open", category="Open")
        ci = HDConfigurationItem(tenant_id=1, code=f"AVA-{pc_id}", name="PC-01", ava_asset_id=pc_id)
        sw = HDConfigurationItem(tenant_id=1, code=f"AVA-SW-{pc_id}-Git", name="Git")             # the PC's software CI
        other_ci = HDConfigurationItem(tenant_id=1, code=f"AVA-{other_id}", name="PC-02", ava_asset_id=other_id)
        other_sw = HDConfigurationItem(tenant_id=1, code=f"AVA-SW-{other_id}-Git", name="Git")
        conn = IntegrationConnection(tenant_id=1, integration_type="native_helpdesk", connection_name="HD",
                                     console_url="-")
        db.add_all([open_st, ci, sw, other_ci, other_sw, conn])
        db.flush()
        on_ci = HDTicket(tenant_id=1, subject="PC slow", ci_id=ci.id, status_id=open_st.id, status_category="Open")
        auto = HDTicket(tenant_id=1, subject="Fix V-own", status_id=open_st.id, status_category="Open")
        db.add_all([on_ci, auto])
        db.flush()
        db.add(VulnTicketLink(tenant_id=1, vulnerability_id=own.id, connection_id=conn.id,
                              external_ticket_id=str(auto.id)))
        db.commit()
        own_id, shared_id, theirs_id = own.id, shared.id, theirs.id
        on_ci_id, auto_id, sugg_id = on_ci.id, auto.id, suggested.id

        impact = assets_router.asset_purge.delete_impact(db, pc)
        assert impact["ai_sessions"] == 1 and impact["ai_turns"] == 1 and impact["ai_sources"] == 1
        assert impact["ai_items"] == 1 and impact["ai_net_usage"] == 1 and impact["findings"] == 1
        assert impact["pentest_results"] == 1 and impact["network_data"] == 1 and impact["agents"] == 1
        assert impact["tickets_cancelled"] == 1 and impact["tickets_noted"] == 2 and impact["cis_results"] == 1
        assert impact["helpdesk_ci"] == 2

        monkeypatch.setattr(assets_router, "get_user_tenants", lambda user, db: [1])
        assets_router.delete_asset(pc_id, db=db, current_user=None)
        db.expire_all()

        assert db.get(ITAsset, pc_id) is None
        mine = f"host_asset_id = {pc_id}"
        for table in ("grc_ai_obs_sources", "grc_ai_obs_net_usage", "grc_ai_criticality_items"):
            assert _count(db, table, mine) == 0, table
        for table in ("grc_pentest_run_findings", "grc_net_alarms", "grc_compliance_agents", "grc_compliance_plugin_runs"):
            assert _count(db, table, f"asset_id = {pc_id}") == 0, table
        assert _count(db, "grc_compliance_plugin_runs") == 1          # gone, not just detached (fleet CIS scores)
        # the PC's session tree went with its source; the other PC keeps exactly its own one
        for table in ("grc_ai_obs_sessions", "grc_ai_obs_turns", "grc_ai_obs_spans", "grc_ai_obs_payloads",
                      "grc_ai_obs_metric_points", "grc_ai_obs_rule_hits", "grc_ai_obs_eval_jobs",
                      "grc_ai_obs_net_usage", "grc_ai_criticality_items", "grc_pentest_run_findings",
                      "grc_net_alarms", "grc_compliance_agents"):
            assert _count(db, table) == 1, table
        assert _count(db, "grc_ai_obs_sources", f"host_asset_id = {other_id}") == 1
        # findings: own one + its plan gone; shared kept (only the other PC's link left); theirs untouched
        assert db.get(Vulnerability, own_id) is None and _count(db, "grc_vuln_remediation_plans") == 0
        assert {v for (v,) in db.query(VulnerabilityAssetLink.vulnerability_id)} == {shared_id, theirs_id}
        assert _count(db, "grc_vulnerability_asset_links", f"asset_id = {pc_id}") == 0
        # DETACH: the suggested source stays, unlinked; tickets survive with a note; auto ticket cancelled
        assert db.get(AiObsSource, sugg_id).suggested_host_id is None
        kept, cancelled = db.get(HDTicket, on_ci_id), db.get(HDTicket, auto_id)
        assert kept.status_category == "Open"
        assert cancelled.status.label_agent == "Cancelled" and cancelled.status_category == "Resolved"
        notes = {c.reference_ticket_id: c.content for c in db.query(HDTicketComment)}
        assert set(notes) == {on_ci_id, auto_id} and "PC-01" in notes[on_ci_id] and "cancelled" in notes[auto_id]
        assert db.get(ITAsset, other_id) is not None
        # Help Desk: the PC's CI and its software CI are deleted, the ticket stays (unlinked); PC-02's are untouched
        assert {c for (c,) in db.query(HDConfigurationItem.code)} == {f"AVA-{other_id}", f"AVA-SW-{other_id}-Git"}
        assert kept.ci_id is None


_FILL = {"integer": 0, "bigint": 0, "smallint": 0, "boolean": False, "double precision": 0.0, "real": 0.0,
         "numeric": 0, "json": "[]", "jsonb": "[]", "date": date.today(), "timestamp without time zone": datetime.utcnow()}


def _row(db, table, **vals):
    """INSERT a row with `vals`; any other required column without a default gets a plain filler value."""
    req = db.execute(text("SELECT column_name, data_type FROM information_schema.columns WHERE table_name = :t "
                          "AND is_nullable = 'NO' AND column_default IS NULL"), {"t": table}).all()
    row = {c: _FILL.get(t, "x") for c, t in req if c not in vals}
    row.update(vals)
    cols = ", ".join(f'"{c}"' for c in row)
    casts = ", ".join(f"CAST(:{c} AS JSON)" if isinstance(v, (list, dict)) else f":{c}" for c, v in row.items())
    import json
    db.execute(text(f"INSERT INTO {table} ({cols}) VALUES ({casts})"),
               {c: json.dumps(v) if isinstance(v, (list, dict)) else v for c, v in row.items()})


def test_delete_takes_software_children_keys_gateway_lines_notes_and_ids_in_shared_lists(monkeypatch):
    """The rest of 'everything linked': programs promoted from the PC, its AI key sightings and gateway calls,
    its notes; shared records keep living without its id, and a scope never widens to 'every asset'."""
    import json
    from grc.models import ITAsset, Tenant
    with scratch_session(full_schema=True) as db:
        db.execute(text("CREATE TABLE IF NOT EXISTS grc_license_assignments (asset_id integer)"))
        db.add(Tenant(id=1, name="t1", slug="t1"))
        db.flush()
        pc = ITAsset(tenant_id=1, name="PC-01", asset_type="infrastructure", status="active")
        other = ITAsset(tenant_id=1, name="PC-02", asset_type="infrastructure", status="active")
        db.add_all([pc, other])
        db.flush()
        app = ITAsset(tenant_id=1, name="7-Zip", asset_type="software", status="active", asset_role="application",
                      parent_asset_id=pc.id)
        db.add(app)
        db.flush()
        pc_id, other_id, app_id = pc.id, other.id, app.id
        for aid in (pc_id, other_id):
            _row(db, "grc_entity_notes", tenant_id=1, entity_type="asset", entity_id=aid, body="n")
            _row(db, "grc_ai_key_sightings", tenant_id=1, host_asset_id=aid, fp=f"{aid:032d}", provider="openai",
                 kind="file", origin="agent")
            _row(db, "grc_ai_gateway_requests", tenant_id=1, host_asset_id=aid, request_id=f"r{aid}")
        _row(db, "grc_policy_exceptions", tenant_id=1, linked_asset_ids=[pc_id, other_id])
        _row(db, "grc_net_maintenance", tenant_id=1, asset_ids=[pc_id])
        db.commit()

        monkeypatch.setattr(assets_router, "get_user_tenants", lambda user, db: [1])
        assets_router.delete_asset(pc_id, db=db, current_user=None)
        db.expire_all()

        assert db.get(ITAsset, pc_id) is None and db.get(ITAsset, app_id) is None   # the program went with it
        assert db.get(ITAsset, other_id) is not None
        for table, col in (("grc_entity_notes", "entity_id"), ("grc_ai_key_sightings", "host_asset_id"),
                           ("grc_ai_gateway_requests", "host_asset_id")):
            assert _count(db, table, f"{col} = {pc_id}") == 0, table
            assert _count(db, table, f"{col} = {other_id}") == 1, table
        linked = db.execute(text("SELECT linked_asset_ids FROM grc_policy_exceptions")).scalar()
        assert [int(x) for x in (json.loads(linked) if isinstance(linked, str) else linked)] == [other_id]
        # an emptied maintenance scope would mean "the whole network": it keeps the (now matching nothing) id
        scope = db.execute(text("SELECT asset_ids FROM grc_net_maintenance")).scalar()
        assert (json.loads(scope) if isinstance(scope, str) else scope) == [pc_id]
