"""Block a rejected AI tool on PCs (gap 5): the wanted list per PC, the agent's results + audit, per-PC status,
the proxy block list, "Also block on PCs" on the decision."""
import csv
import io

import pytest

from grc.models import AuditLog, Tenant
from grc.models._37_artifact_catalog_tenant_artifacts import ComplianceAgent
from grc.modules.ai_inventory import pc_block
from grc.modules.ai_inventory.approval import set_approval
from grc.modules.ai_inventory.models import AiApproval, AiPcBlock
from tests.ai_inventory_db import collect, host, make_db, stub_pentest


@pytest.fixture()
def db(monkeypatch):
    stub_pentest(monkeypatch)
    s = make_db()
    AiPcBlock.__table__.create(s.get_bind())
    ComplianceAgent.__table__.create(s.get_bind())
    s.add(Tenant(id=1, name="ava", slug="ava", settings={}))
    s.commit()
    yield s
    s.close()


def _switch(db, on=True):
    t = db.get(Tenant, 1)
    t.settings = {**(t.settings or {}), pc_block.SETTING: on}
    db.commit()


def _agent(db, asset_id, version="1.5.0", os_family="windows"):
    a = ComplianceAgent(tenant_id=1, asset_id=asset_id, agent_name=f"pc-{asset_id}-{version}-{os_family}-{db.query(ComplianceAgent).count()}", os_family=os_family, agent_version=version,
                        status="active")
    db.add(a)
    db.commit()
    return a


def _reject(db, key="cursor", asset_id=None, block=None):
    db.add(AiApproval(tenant_id=1, catalogue_key=key, asset_id=asset_id, status="rejected", conditions="no",
                      block_on_pcs=block))
    db.commit()


def test_switch_off_by_default_blocks_nothing(db):
    _reject(db)
    assert pc_block.enabled(db, 1) is False
    assert pc_block.wanted_keys(db, 1, 5) == []


def test_wanted_follows_the_decision_that_applies_on_the_pc(db):
    _switch(db)
    _reject(db, "cursor")
    _reject(db, "msty", block=False)                 # "Also block on PCs" unticked
    _reject(db, "py-openai")                          # a library: nothing to stop or firewall
    db.add(AiApproval(tenant_id=1, catalogue_key="cursor", asset_id=6, status="approved"))   # a PC exception
    db.add(AiApproval(tenant_id=1, catalogue_key="ollama", asset_id=6, status="rejected", conditions="x"))
    db.commit()
    assert pc_block.wanted_keys(db, 1, 5) == ["cursor"]
    assert pc_block.wanted_keys(db, 1, 6) == ["ollama"]
    _switch(db, False)
    assert pc_block.wanted_keys(db, 1, 5) == []


def test_only_blocking_agents_get_the_list(db):
    _switch(db)
    _reject(db)
    assert pc_block.wanted_for_agent(db, _agent(db, 5, "1.4.9")) is None       # field left out: changes nothing
    assert pc_block.wanted_for_agent(db, _agent(db, 5, "1.5.0")) == [{"key": "cursor", "name": "Cursor"}]
    _switch(db, False)
    assert pc_block.wanted_for_agent(db, _agent(db, 5, "1.5.0")) == []         # empty = unblock everything


def test_results_are_stored_and_each_block_and_unblock_audited(db):
    a = host(db)
    ag = _agent(db, a.id)
    res = [{"key": "cursor", "state": "blocked", "programs": ["Cursor.exe", r"C:\Users\alice\x.exe"]},
           {"key": "nope", "state": "blocked"}, {"key": "msty", "state": "exploded"}]
    assert pc_block.record_results(db, ag, res) == 1
    row = db.query(AiPcBlock).one()
    assert (row.state, row.programs) == ("blocked", ["Cursor.exe"])     # a path (names the user) is dropped
    pc_block.record_results(db, ag, [{"key": "cursor", "state": "blocked", "programs": ["Cursor.exe"]}])   # no change
    pc_block.record_results(db, ag, [{"key": "cursor", "state": "unblocked"}])
    logs = db.query(AuditLog).filter(AuditLog.resource_type == "ai_pc_block").order_by(AuditLog.id).all()
    assert [l.action for l in logs] == ["ai_inventory.pc_block", "ai_inventory.pc_unblock"]
    pc_block.record_results(db, ag, [{"key": "cursor", "state": "not_found"}])      # not a block: no audit row
    assert db.query(AuditLog).filter(AuditLog.resource_type == "ai_pc_block").count() == 2


def test_failed_block_is_audited_with_its_reason(db):
    a = host(db)
    pc_block.record_results(db, _agent(db, a.id), [{"key": "cursor", "state": "failed", "detail": "needs admin"}])
    log = db.query(AuditLog).filter(AuditLog.action == "ai_inventory.pc_block").one()
    assert log is not None


def test_pc_status_per_pc(db):
    _switch(db)
    _reject(db)
    win, old, mac, agentless = (host(db, name=n, host_name=n) for n in ("win", "old", "mac", "nil"))
    for h in (win, old, mac, agentless):
        collect(db, h, [{"key": "cursor", "user": "alice"}], "agent")
    _agent(db, win.id)
    _agent(db, old.id, "1.4.9")
    _agent(db, mac.id, os_family="darwin")
    by = {p["host_name"]: p for p in pc_block.pc_status(db, 1, key="cursor")["pcs"]}
    assert by["win"]["state"] == "pending"
    assert by["old"]["state"] == by["mac"]["state"] == by["nil"]["state"] == "not_supported"
    assert "agentless" in by["nil"]["detail"].lower() and "1.5.0" in by["old"]["detail"]
    pc_block.record_results(db, db.query(ComplianceAgent).filter_by(asset_id=win.id).one(),
                            [{"key": "cursor", "state": "blocked", "programs": ["Cursor.exe"]}])
    st = pc_block.pc_status(db, 1, asset_id=win.id)
    assert [(p["key"], p["state"], p["programs"]) for p in st["pcs"]] == [("cursor", "blocked", ["Cursor.exe"])]
    assert st["enabled"] is True
    # approved again: the PC still has its block until the agent reports it removed
    set_approval(db, 1, 1, "cursor", "approved")
    assert pc_block.pc_status(db, 1, asset_id=win.id)["pcs"][0]["state"] == "pending"
    pc_block.record_results(db, db.query(ComplianceAgent).filter_by(asset_id=win.id).one(),
                            [{"key": "cursor", "state": "unblocked"}])
    assert pc_block.pc_status(db, 1, asset_id=win.id)["pcs"] == []


def test_decision_keeps_or_sets_block_on_pcs(db):
    out = set_approval(db, 1, 1, "cursor", "rejected", "not allowed", block_on_pcs=False)
    assert out["block_on_pcs"] is False
    set_approval(db, 1, 1, "cursor", "rejected", "still not allowed")      # omitted: kept
    assert db.query(AiApproval).one().block_on_pcs is False
    set_approval(db, 1, 1, "cursor", "rejected", "not allowed", block_on_pcs=True)
    assert db.query(AiApproval).one().block_on_pcs is True
    log = db.query(AuditLog).filter(AuditLog.action == "ai_inventory.approval_set").order_by(AuditLog.id.desc()).first()
    assert log is not None


def test_block_list_csv_has_estate_rejections_only(db):
    db.add(AiApproval(tenant_id=1, catalogue_key="cursor", asset_id=None, status="rejected", conditions="=cmd()"))
    db.add(AiApproval(tenant_id=1, catalogue_key="deepseek", asset_id=7, status="rejected", conditions="x"))
    db.add(AiApproval(tenant_id=1, catalogue_key="chatgpt", asset_id=None, status="approved"))
    db.commit()
    rows = list(csv.reader(io.StringIO(pc_block.blocklist_csv(db, 1))))
    assert rows[0][0] == "domain"
    assert {r[0] for r in rows[1:]} == {"cursor.com", "cursor.sh"}
    assert rows[1][4] == "'=cmd()"          # a spreadsheet does not run it


def test_block_list_keeps_ai_apis_open(db):
    """Rejecting the chat apps blocks their web chat, never the vendor API the bank's apps and the AI gateway use."""
    for key in ("chatgpt", "claude", "mistral", "deepseek", "gemini"):
        db.add(AiApproval(tenant_id=1, catalogue_key=key, asset_id=None, status="rejected", conditions="chat app"))
    db.commit()
    domains = {r[0] for r in list(csv.reader(io.StringIO(pc_block.blocklist_csv(db, 1))))[1:]}
    assert {"chatgpt.com", "claude.ai", "chat.mistral.ai", "chat.deepseek.com", "gemini.google.com"} <= domains
    assert not domains & {"openai.com", "anthropic.com", "mistral.ai", "deepseek.com", "generativelanguage.googleapis.com"}


def _unix(db, on=True):
    t = db.get(Tenant, 1)
    t.settings = {**(t.settings or {}), pc_block.SETTING_UNIX: on}
    db.commit()


def test_linux_and_mac_block_only_with_their_own_switch_and_agent_1_5_1(db):
    _switch(db)
    _reject(db)
    assert pc_block.unix_enabled(db, 1) is False                    # off by default
    old, mac, lin = (host(db, name=n, host_name=n) for n in ("old-mac", "mac", "lin"))
    for h in (old, mac, lin):
        collect(db, h, [{"key": "cursor", "user": "alice"}], "agent")
    _agent(db, old.id, "1.5.0", "darwin")
    mac_agent = _agent(db, mac.id, "1.5.1", "darwin")
    _agent(db, lin.id, "1.5.1", "linux")

    by = {p["host_name"]: p for p in pc_block.pc_status(db, 1, key="cursor")["pcs"]}
    assert by["old-mac"]["detail"] == pc_block.OLD_UNIX
    assert by["mac"]["state"] == by["lin"]["state"] == "not_supported" and by["mac"]["detail"] == pc_block.UNIX_OFF
    assert pc_block.pc_status(db, 1, key="cursor")["unix_enabled"] is False

    _unix(db)
    assert pc_block.unix_enabled(db, 1) is True
    by = {p["host_name"]: p for p in pc_block.pc_status(db, 1, key="cursor")["pcs"]}
    assert by["mac"]["state"] == by["lin"]["state"] == "pending" and by["old-mac"]["detail"] == pc_block.OLD_UNIX
    pc_block.record_results(db, mac_agent, [{"key": "cursor", "state": "blocked", "programs": ["Cursor"]}])
    assert pc_block.pc_status(db, 1, asset_id=mac.id)["pcs"][0]["state"] == "blocked"

    # switch turned off: shown as being removed until the agent reports it put the permission back
    _unix(db, False)
    assert pc_block.pc_status(db, 1, asset_id=mac.id)["pcs"][0]["detail"] == pc_block.REMOVING
    pc_block.record_results(db, mac_agent, [{"key": "cursor", "state": "unblocked"}])
    assert pc_block.pc_status(db, 1, asset_id=mac.id)["pcs"][0]["detail"] == pc_block.UNIX_OFF


def test_the_job_poll_tells_the_agent_whether_linux_and_mac_block(db, monkeypatch):
    from grc.models import CompliancePlugin, CompliancePluginRun
    from grc.routers import agents_router
    import grc.modules.ai_observability.local_usage as lu
    for m in (CompliancePlugin, CompliancePluginRun):
        m.__table__.create(db.get_bind(), checkfirst=True)
    _switch(db)
    _reject(db)
    ag = _agent(db, host(db).id, "1.5.1", "linux")
    monkeypatch.setattr(agents_router, "_agent_by_api_token", lambda *a, **k: ag)
    monkeypatch.setattr(agents_router, "_software_requests", lambda *a, **k: [])
    monkeypatch.setattr(lu, "wants_reading", lambda *a, **k: False)
    out = agents_router.agent_jobs("Bearer x", db)
    assert out["ai_block"] == [{"key": "cursor", "name": "Cursor"}] and out["ai_block_unix"] is False
    _unix(db)
    assert agents_router.agent_jobs("Bearer x", db)["ai_block_unix"] is True
