"""Software enforcement on PCs without the agent (software_enforce/agentless.py): the same plan, the same signed
action rows, the same result shape as the agent; only the pinned on-PC scripts run; one method per PC; keep stopped
queued on decision and put back exactly on allow. The remote login itself is faked here (the scripts were run on a
Windows PC through stdin and on a lab Linux distro over SSH)."""
import base64
import hashlib
import json
from datetime import datetime, timedelta

import pytest

from grc.models import AuditLog, CredentialProfile, Tenant
from grc.models._37_artifact_catalog_tenant_artifacts import ComplianceAgent
from grc.modules.ai_inventory import pc_block
from grc.modules.ai_inventory.models import AiPcBlock
from grc.modules.asset_discovery.services import deep_collect as dc
from grc.modules.software_enforce import actions as sa, agentless, decisions, signing
from grc.modules.software_enforce.models import SoftwareAction, SoftwareBlock, SoftwareDecision
from tests.ai_inventory_db import host, make_db, stub_pentest

SEED = base64.b64encode(bytes(range(32))).decode()
SLACK = "slack|slack technologies"
WIN_DIR = r"D:\Apps\Slack"
LINUX_DIR = "/opt/slack"


@pytest.fixture()
def db(monkeypatch, tmp_path):
    stub_pentest(monkeypatch)
    monkeypatch.setenv(signing.KEY_ENV, SEED)
    s = make_db(path=str(tmp_path / "t.db"))   # the runner opens its own session: its own connection
    for m in (AiPcBlock, ComplianceAgent, CredentialProfile, SoftwareAction, SoftwareBlock, SoftwareDecision):
        m.__table__.create(s.get_bind())
    s.add(Tenant(id=1, name="ava", slug="ava", settings={pc_block.SETTING: True}))
    s.add(CredentialProfile(tenant_id=1, name="win admin", kind="winrm", username="admin", secret_kind="password",
                            is_active=True, priority=1))
    s.add(CredentialProfile(tenant_id=1, name="linux", kind="ssh", username="root", secret_kind="password",
                            is_active=True, priority=1))
    s.commit()
    yield s
    s.close()
    s.get_bind().dispose()


@pytest.fixture()
def pc_runs(monkeypatch):
    """Fake the login: record what would be sent, answer with the given result line. Jobs run at once."""
    sent = []
    answer = {"state": "done", "detail": "", "programs": ["slack.exe"], "stopped": 1, "still_running": 0,
              "privileged": True, "notice": True, "files": [], "processes": [], "applied": []}

    def fake(transport):
        def run(creds, payload, timeout=None):
            sent.append((transport, payload))
            return "noise\nCAIVA_RESULT:" + json.dumps(answer) + "\n"
        return run

    monkeypatch.setattr(agentless, "run_windows", fake("windows"))
    monkeypatch.setattr(agentless, "run_linux", fake("linux"))
    monkeypatch.setattr(dc, "_credentials_dict", lambda profile, ip, transport: {"transport": transport})
    # the real workers run later, outside the caller's transaction: end it first (sqlite keeps a reader's snapshot)
    monkeypatch.setattr(agentless, "submit",
                        lambda db, ids: [db.commit()] + [agentless.run_action(db.get_bind(), i) for i in ids])
    return sent, answer


def _pc(db, name, os_family="windows", loc=WIN_DIR, agent=False):
    h = host(db, name=name, host_name=name, os_family=os_family)
    h.detected_software_json = [{"name": "Slack", "version": "4.41", "publisher": "Slack Technologies",
                                 "install_location": loc, "scope": "machine"}]
    db.commit()
    if agent:
        db.add(ComplianceAgent(tenant_id=1, asset_id=h.id, agent_name=f"a-{name}", os_family=os_family,
                               status="active", agent_version="1.5.4", privileged=True,
                               last_heartbeat_at=datetime.utcnow(),
                               api_token_hash=hashlib.sha256(f"tok-{name}".encode()).hexdigest()))
        db.commit()
    return h


def _decoded_win(payload):
    return json.loads(base64.b64decode(payload))


def _decoded_linux(payload):
    out = {}
    for line in base64.b64decode(payload).decode().splitlines():
        k, _, v = line.partition("=")
        out.setdefault(k, []).append(v if k == "kind" else base64.b64decode(v).decode())
    return out


# ─── only the shipped scripts ────────────────────────────────────────────────

def test_only_the_pinned_on_pc_scripts_run(monkeypatch, tmp_path):
    for name in agentless.PINNED:
        data = (agentless.SCRIPTS / name).read_bytes()
        assert hashlib.sha256(data).hexdigest() == agentless.PINNED[name], f"re-pin {name} after reviewing it"
        assert agentless.script(name)
    (tmp_path / "linux.sh").write_text("rm -rf /")
    monkeypatch.setattr(agentless, "SCRIPTS", tmp_path)
    with pytest.raises(RuntimeError):
        agentless.script("linux.sh")


def test_rule_name_is_the_agents():
    # = agent blockRuleName(blockKey): lowercase, [a-z0-9._-]
    assert agentless.rule_name(SLACK) == "CAIVA-AI-Block-" + "sw-" + hashlib.sha256(SLACK.encode()).hexdigest()[:16]


# ─── one method per PC ───────────────────────────────────────────────────────

def test_plan_uses_the_agent_or_the_agentless_login_never_both(db):
    decisions.set_decision(db, 1, 7, "software", SLACK, "rejected", False, "no", None)
    _pc(db, "win-agentless")
    _pc(db, "win-agent", agent=True)
    _pc(db, "lin", os_family="linux", loc=LINUX_DIR)
    nolog = _pc(db, "no-ip")
    nolog.ip_address = None
    db.commit()
    by = {p["host_name"]: p for p in sa.plan(db, 1, "software", SLACK)["pcs"]}
    assert by["win-agentless"]["via"] == "agentless" and by["win-agentless"]["can"]
    assert by["win-agent"]["via"] == "agent"
    assert by["lin"]["via"] == "agentless" and by["lin"]["can"]
    assert by["no-ip"]["reason"] == agentless.NO_LOGIN and not by["no-ip"]["can"]
    keep = {p["host_name"]: p for p in sa.plan(db, 1, "software", SLACK, kind="keep")["pcs"]}
    assert keep["lin"]["can"]                     # keep stopped of a Linux install folder works agentless


def test_an_ai_tool_on_an_agentless_pc_points_to_its_program(db):
    from tests.ai_inventory_db import collect
    h = _pc(db, "win-agentless")
    collect(db, h, [{"key": "cursor", "user": "alice"}], "agentless")
    pcs = sa.plan(db, 1, "ai", "cursor", assume_rejected=True)["pcs"]
    assert pcs and pcs[0]["reason"] == agentless.AGENTLESS_AI


# ─── one action, same result ─────────────────────────────────────────────────

def test_stop_runs_through_the_login_and_stores_the_agents_result_shape(db, pc_runs):
    sent, _ = pc_runs
    decisions.set_decision(db, 1, 7, "software", SLACK, "rejected", False, "no", None)
    win = _pc(db, "win-agentless")
    agent_pc = _pc(db, "win-agent", agent=True)
    out = sa.request(db, 1, 7, "software", SLACK, "stop")
    assert out["queued"] == 2
    rows = {r.asset_id: r for r in db.query(SoftwareAction).all()}
    db.commit()                                   # a new snapshot: the runner wrote in its own session
    less = db.get(SoftwareAction, rows[win.id].id)
    assert (less.via, less.state, less.result) == ("agentless", "done", {"stopped": 1, "still_running": 0,
                                                                         "privileged": True, "notice": True})
    assert less.programs == ["slack.exe"] and less.finished_at is not None
    assert [t for t, _ in sent] == ["windows"]
    body = _decoded_win(sent[0][1])
    assert body["kind"] == "stop" and body["locations"] == [WIN_DIR] and body["publisher"] == "Slack Technologies"
    ag = db.query(ComplianceAgent).filter_by(asset_id=agent_pc.id).one()
    got = sa.for_agent(db, ag)                    # the agent gets only its own row
    assert [a["asset_id"] for a in got] == [agent_pc.id]
    log = db.query(AuditLog).filter(AuditLog.action == "software_enforce.action_result").one()
    assert log.resource_id == less.id


def test_a_row_without_a_valid_signature_never_logs_in(db, pc_runs):
    sent, _ = pc_runs
    decisions.set_decision(db, 1, 7, "software", SLACK, "rejected", False, "no", None)
    win = _pc(db, "win-agentless")
    now = datetime.utcnow()
    row = SoftwareAction(tenant_id=1, asset_id=win.id, target_type="software", target_key=SLACK, target_name="Slack",
                         target=json.dumps({"locations": ["C:\\Windows"]}), kind="stop", via="agentless",
                         state="queued", requested_at=now, expires_at=now + timedelta(hours=1), sig="AAAA")
    db.add(row)
    db.commit()
    agentless.run_action(db.get_bind(), row.id)
    db.commit()                                   # a new snapshot: the runner wrote in its own session
    assert db.get(SoftwareAction, row.id).state == "refused" and sent == []


def test_a_pc_that_got_the_agent_meanwhile_is_not_logged_in_to(db, pc_runs, monkeypatch):
    sent, _ = pc_runs
    decisions.set_decision(db, 1, 7, "software", SLACK, "rejected", False, "no", None)
    win = _pc(db, "win-agentless")
    monkeypatch.setattr(agentless, "submit", lambda db, ids: None)      # queued, not run yet
    sa.request(db, 1, 7, "software", SLACK, "stop")
    row = db.query(SoftwareAction).one()
    db.add(ComplianceAgent(tenant_id=1, asset_id=win.id, agent_name="late", os_family="windows", status="active",
                           agent_version="1.5.4", api_token_hash="x" * 64, last_heartbeat_at=datetime.utcnow()))
    db.commit()
    agentless.run_action(db.get_bind(), row.id)
    db.commit()                                   # a new snapshot: the runner wrote in its own session
    assert db.get(SoftwareAction, row.id).state == "cancelled" and sent == []


def test_a_broken_answer_is_failed_not_trusted():
    assert agentless.parse("no result line")["state"] == "failed"
    assert agentless.parse('CAIVA_RESULT:{"state":"owned"}')["state"] == "failed"
    one = agentless.parse('CAIVA_RESULT:{"state":"done","programs":"C:\\\\A\\\\a.exe","applied":"x"}')
    assert one["programs"] == ["a.exe"] and one["applied"] == ["x"]     # PowerShell sends one item as a value


# ─── keep stopped and allow again ────────────────────────────────────────────

def test_keep_stopped_is_applied_and_put_back_exactly(db, pc_runs):
    sent, answer = pc_runs
    lin = _pc(db, "lin", os_family="linux", loc=LINUX_DIR)
    answer.update(applied=["/opt/slack/slack:755", "/opt/slack/helper:750"], programs=["slack"])
    decisions.set_decision(db, 1, 7, "software", SLACK, "rejected", True, "no", None)
    db.commit()
    b = db.query(SoftwareBlock).filter_by(asset_id=lin.id).one()
    assert (b.via, b.state, b.applied) == ("agentless", "blocked", answer["applied"])
    first = _decoded_linux(sent[-1][1])
    assert first["kind"] == ["keep"] and first["loc"] == [LINUX_DIR]
    # a later read re-applies with what was recorded, so the original modes are never lost
    agentless.sync_keep(db, 1, asset_id=lin.id)
    assert _decoded_linux(sent[-1][1])["applied"] == answer["applied"]
    answer.update(applied=[])
    decisions.set_decision(db, 1, 7, "software", SLACK, "allowed", False, "ok", None)
    undo = _decoded_linux(sent[-1][1])
    assert undo["kind"] == ["unkeep"] and undo["applied"] == ["/opt/slack/slack:755", "/opt/slack/helper:750"]
    db.commit()                                   # a new snapshot: the runner wrote in its own session
    b = db.query(SoftwareBlock).filter_by(asset_id=lin.id).one()
    assert (b.state, b.applied) == ("unblocked", [])


def test_keep_stopped_is_not_queued_for_an_agent_pc(db, pc_runs):
    sent, _ = pc_runs
    _pc(db, "win-agent", agent=True)
    decisions.set_decision(db, 1, 7, "software", SLACK, "rejected", True, "no", None)
    assert sent == [] and db.query(SoftwareAction).count() == 0


def test_a_pc_that_gets_the_agent_hands_its_agentless_changes_to_the_agent(db, pc_runs):
    """One method per PC: the agent takes over what the agentless login changed (signed "inherit" in its entry),
    so allow again on the agent undoes it exactly; the agentless login is not used again."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    sent, answer = pc_runs
    lin = _pc(db, "lin", os_family="linux", loc=LINUX_DIR)
    answer.update(applied=["/opt/slack/slack:755"], programs=["slack"])
    decisions.set_decision(db, 1, 7, "software", SLACK, "rejected", True, "no", None)
    db.commit()
    n_sent = len(sent)
    db.add(ComplianceAgent(tenant_id=1, asset_id=lin.id, agent_name="a-lin", os_family="linux", status="active",
                           agent_version="1.5.4", privileged=True, last_heartbeat_at=datetime.utcnow(),
                           api_token_hash=hashlib.sha256(b"tok-lin").hexdigest()))
    db.commit()
    ag = db.query(ComplianceAgent).filter_by(asset_id=lin.id).one()
    [w] = decisions.wanted_for_agent(db, ag)
    assert json.loads(w["target"])["inherit"] == ["/opt/slack/slack:755"]
    pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(signing.public_key()))
    pub.verify(base64.b64decode(w["sig"]), signing.block_message(ag.api_token_hash, lin.id, w["key"], w["target"]))
    agentless.sync_keep(db, 1, asset_id=lin.id)          # the agentless login is not used on an agent PC
    assert len(sent) == n_sent
    decisions.record_block_results(db, ag, [{"key": w["key"], "state": "blocked", "programs": ["slack"]}])
    b = db.query(SoftwareBlock).filter_by(asset_id=lin.id).one()
    assert (b.via, b.applied) == ("agent", None)
    [w2] = decisions.wanted_for_agent(db, ag)
    assert "inherit" not in json.loads(w2["target"])     # owned by the agent now
