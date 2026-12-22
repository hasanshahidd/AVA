"""Software enforcement (software_enforce/): reject any software found on PCs (or an AI tool) and act on it there.
One-time actions (stop now / preview), signed, only to agent 1.5.4+, acting only on the PC's own recorded install
folders / packages; the standing keep-stopped list ("sw_block"); the protected list; AI keep-stopped unchanged."""
import base64
import hashlib
import json
from datetime import datetime, timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from grc.models import AuditLog, CredentialProfile, Tenant
from grc.models._37_artifact_catalog_tenant_artifacts import ComplianceAgent
from grc.modules.ai_inventory import pc_block
from grc.modules.ai_inventory.approval import set_approval
from grc.modules.ai_inventory.models import AiApproval, AiPcBlock
from grc.modules.software_enforce import actions as sa, agentless, decisions, protected, signing, targets
from grc.modules.software_enforce.models import SoftwareAction, SoftwareBlock, SoftwareDecision
from tests.ai_inventory_db import collect, host, make_db, stub_pentest

SEED = base64.b64encode(bytes(range(32))).decode()
SLACK = "slack|slack technologies"
WIN_DIR = r"C:\Program Files\Slack"


@pytest.fixture()
def db(monkeypatch):
    stub_pentest(monkeypatch)
    monkeypatch.setenv(signing.KEY_ENV, SEED)
    s = make_db()
    for m in (AiPcBlock, ComplianceAgent, CredentialProfile, SoftwareAction, SoftwareBlock, SoftwareDecision):
        m.__table__.create(s.get_bind())
    s.add(Tenant(id=1, name="ava", slug="ava", settings={pc_block.SETTING: True}))
    s.commit()
    yield s
    s.close()


def _pc(db, name, version="1.5.4", os_family="windows", privileged=True, software=None, ai=True):
    h = host(db, name=name, host_name=name, os_family=os_family)
    h.detected_software_json = software if software is not None else [
        {"name": "Slack", "version": "4.41", "publisher": "Slack Technologies", "install_location": WIN_DIR,
         "scope": "machine"}]
    db.commit()
    if ai:
        collect(db, h, [{"key": "cursor", "user": "alice"}], "agent")
    ag = None
    if version:
        ag = ComplianceAgent(tenant_id=1, asset_id=h.id, agent_name=f"a-{name}", os_family=os_family, status="active",
                             agent_version=version, privileged=privileged, last_heartbeat_at=datetime.utcnow(),
                             api_token_hash=hashlib.sha256(f"tok-{name}".encode()).hexdigest())
        db.add(ag)
        db.commit()
    return h, ag


def _reject_ai(db, mode=None):
    db.add(AiApproval(tenant_id=1, catalogue_key="cursor", status="rejected", conditions="no", block_mode=mode))
    db.commit()


def _reject_sw(db, keep=False, asset_id=None):
    decisions.set_decision(db, 1, 7, "software", SLACK, "rejected", keep, "not allowed", asset_id)


def _verify(sig, msg):
    Ed25519PublicKey.from_public_bytes(base64.b64decode(signing.public_key())).verify(base64.b64decode(sig), msg)


# ─── software: exact item, never a name ──────────────────────────────────────

def test_software_plan_shows_exact_folders_and_why_not_per_pc(db):
    _reject_sw(db)
    _pc(db, "win")
    _pc(db, "old", "1.5.3")
    _pc(db, "nofolder", software=[{"name": "Slack", "publisher": "Slack Technologies", "version": "4"}])
    _pc(db, "other-vendor", software=[{"name": "Slack", "publisher": "Someone Else", "install_location": WIN_DIR}])
    _pc(db, "deb", os_family="linux", software=[{"name": "slack", "publisher": "Slack Technologies", "scope": "package",
                                                  "source": "dpkg"}])
    by = {p["host_name"]: p for p in sa.plan(db, 1, "software", SLACK)["pcs"]}
    assert set(by) == {"win", "old", "nofolder", "deb"}          # another publisher's "Slack" is another item
    assert by["win"]["can"] and by["win"]["where"] == [WIN_DIR]
    assert by["old"]["reason"] == sa.OLD_AGENT
    assert by["nofolder"]["reason"] == sa.NO_LOCATION              # no name fallback
    assert by["deb"]["can"] and by["deb"]["where"] == ["slack"]  # a Linux package: stop now works
    keep = {p["host_name"]: p for p in sa.plan(db, 1, "software", SLACK, kind="keep")["pcs"]}
    assert keep["deb"]["reason"] == sa.KEEP_PACKAGE and keep["win"]["can"]


def test_software_stop_is_signed_with_the_pcs_own_snapshot_and_only_to_1_5_4(db):
    _reject_sw(db)
    _, win = _pc(db, "win")
    _, old = _pc(db, "old", "1.5.3")
    out = sa.request(db, 1, 7, "software", SLACK, "stop")
    assert (out["queued"], out["not_possible"]) == (1, 1)
    assert sa.for_agent(db, old) is None
    got = sa.for_agent(db, win)
    assert len(got) == 1
    a = got[0]
    assert (a["type"], a["key"], a["kind"], a["name"]) == ("software", SLACK, "stop", "Slack")
    snap = json.loads(a["target"])
    assert snap["locations"] == [WIN_DIR] and snap["publisher"] == "Slack Technologies"
    _verify(a["sig"], signing.action_message(a["id"], win.api_token_hash, a["asset_id"], "stop", "software", SLACK,
                                             a["target"], a["expires_at"]))
    with pytest.raises(Exception):                                 # a changed folder list breaks the signature
        _verify(a["sig"], signing.action_message(a["id"], win.api_token_hash, a["asset_id"], "stop", "software", SLACK,
                                                 a["target"].replace("Slack", "Windows"), a["expires_at"]))
    log = db.query(AuditLog).filter(AuditLog.action == "software_enforce.action_requested").one()
    assert log.user_id == 7


def test_software_needs_a_rejection_except_for_a_preview(db):
    _, win = _pc(db, "win")
    assert sa.plan(db, 1, "software", SLACK)["pcs"][0]["reason"] == sa.NOT_REJECTED
    assert sa.request(db, 1, 7, "software", SLACK, "preview")["queued"] == 1


def test_allow_again_cancels_an_action_the_pc_has_not_fetched(db):
    _reject_sw(db)
    _, win = _pc(db, "win")
    sa.request(db, 1, 7, "software", SLACK, "stop")
    decisions.set_decision(db, 1, 7, "software", SLACK, "allowed")
    assert sa.for_agent(db, win) == []
    assert db.query(SoftwareAction).one().state == "cancelled"


def test_a_pc_exception_overrides_the_organization_decision(db):
    _reject_sw(db)
    h, _ = _pc(db, "win")
    _pc(db, "b")
    decisions.set_decision(db, 1, 7, "software", SLACK, "allowed", asset_id=h.id)
    by = {p["host_name"]: p for p in sa.plan(db, 1, "software", SLACK)["pcs"]}
    assert by["win"]["reason"] == sa.OWN_ALLOWED and by["b"]["can"]


def test_preview_result_keeps_the_exact_files_and_processes(db):
    _, win = _pc(db, "win")
    sa.request(db, 1, 7, "software", SLACK, "preview")
    row = db.query(SoftwareAction).one()
    sa.for_agent(db, win)
    files = [WIN_DIR + r"\slack.exe", WIN_DIR + r"\app\slack.exe"]
    sa.record_results(db, win, [{"id": row.id, "state": "done", "files": files,
                                 "processes": [{"pid": 42, "path": files[0]}, {"pid": "x"}], "programs": ["slack.exe"]}])
    r = db.get(SoftwareAction, row.id).result
    assert r["files"] == files and r["processes"] == [{"pid": 42, "path": files[0]}]


def test_stop_result_keeps_file_names_only_and_ignores_other_pcs(db):
    _reject_sw(db)
    _, win = _pc(db, "win")
    _, other = _pc(db, "other")
    sa.request(db, 1, 7, "software", SLACK, "stop")
    mine = db.query(SoftwareAction).filter_by(asset_id=win.asset_id).one()
    theirs = db.query(SoftwareAction).filter_by(asset_id=other.asset_id).one()
    n = sa.record_results(db, win, [
        {"id": mine.id, "state": "done", "stopped": 2, "still_running": 0, "privileged": True, "notice": True,
         "programs": ["slack.exe", WIN_DIR + r"\slack.exe"], "files": ["C:\\secret"]},
        {"id": theirs.id, "state": "done"}, {"id": 99999, "state": "done"}, {"id": mine.id, "state": "exploded"}])
    assert n == 1
    row = db.get(SoftwareAction, mine.id)
    assert (row.state, row.programs, row.result) == ("done", ["slack.exe"],
                                                     {"stopped": 2, "still_running": 0, "privileged": True, "notice": True})
    assert db.get(SoftwareAction, theirs.id).state == "queued"
    assert sa.record_results(db, win, [{"id": mine.id, "state": "failed"}]) == 0
    assert db.query(AuditLog).filter(AuditLog.action == "software_enforce.action_result").count() == 1


# ─── protected ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name,publisher,loc", [
    ("CrowdStrike Falcon Sensor", "CrowdStrike", r"C:\Program Files\CrowdStrike"),
    ("Intel(R) Chipset Device Software", "Intel", r"C:\Program Files\Intel"),
    ("CAIVA Agent", "CAIVA", r"C:\Program Files\CAIVA"),
    ("Tool", "Acme", r"C:\Windows\Tool"),
    ("Tool", "Acme", r"\\?\C:\Windows\System32"),                 # device path: never an install folder
    ("cron", "", "/usr/sbin"),                                       # system service package
    ("AnyDesk", "philandro", r"C:\Program Files\AnyDesk"),          # seeded editable category
    ("Tool", "Acme", r"C:\Program Files\Windows Defender\Tool"),  # Windows' own folders under Program Files
    ("Tool", "Acme", r"C:\Program Files\WindowsApps\Acme.Tool_1.0"),
])
def test_protected_software_is_never_acted_on(db, name, publisher, loc):
    _, win = _pc(db, "win", software=[{"name": name, "publisher": publisher, "install_location": loc}])
    key = targets.software_key(name, publisher)
    decisions.set_decision(db, 1, 7, "software", key, "rejected", True)
    pc = sa.plan(db, 1, "software", key)["pcs"][0]
    assert not pc["can"] and pc["protected"] and pc["reason"].startswith("Protected")
    assert decisions.wanted_for_agent(db, win) == []


def test_the_editable_protected_list(db):
    t = db.get(Tenant, 1)
    assert protected.why_protected("AnyDesk", "x", [], t.settings)
    t.settings = {**t.settings, protected.SETTING: protected.clean_settings(
        {"categories": [], "items": [{"name": "Slack", "publisher": "slack technologies"}]})}
    db.commit()
    assert protected.why_protected("AnyDesk", "x", [], t.settings) is None
    assert protected.why_protected("Slack", "Slack Technologies", [], t.settings) == "Protected: on your protected list."
    with pytest.raises(ValueError):
        protected.clean_settings({"categories": ["edr"], "items": []})   # built-in: cannot be listed or removed


# ─── keep stopped: software list, and AI unchanged ───────────────────────────

def test_keep_stopped_software_goes_signed_to_1_5_4_and_allow_again_empties_it(db):
    _reject_sw(db, keep=True)
    _, win = _pc(db, "win")
    _, old = _pc(db, "old", "1.5.3")
    assert decisions.wanted_for_agent(db, old) is None
    got = decisions.wanted_for_agent(db, win)
    assert len(got) == 1 and got[0]["key"] == targets.block_key(SLACK) and got[0]["mode"] == "deny_run"
    assert json.loads(got[0]["target"])["locations"] == [WIN_DIR] and got[0]["asset_id"] == win.asset_id
    _verify(got[0]["sig"], signing.block_message(win.api_token_hash, win.asset_id, got[0]["key"], got[0]["target"]))
    decisions.record_block_results(db, win, [{"key": got[0]["key"], "state": "blocked", "programs": ["slack.exe"]},
                                             {"key": "sw-unknown", "state": "blocked"}])
    assert db.query(SoftwareBlock).one().state == "blocked"
    assert db.query(AuditLog).filter(AuditLog.action == "software_enforce.block_result").count() == 1
    decisions.set_decision(db, 1, 7, "software", SLACK, "allowed")
    assert decisions.wanted_for_agent(db, win) == []                # [] = the agent undoes its block exactly


def test_ai_keep_stopped_list_is_unchanged_for_1_5_3_agents(db):
    """Regression: the AI block switch and its list keep their meaning for agents 1.5.0-1.5.3."""
    _reject_ai(db, mode="deny_run")
    _, win = _pc(db, "win")
    _, old = _pc(db, "old", "1.5.3")
    _, older = _pc(db, "older", "1.5.0")
    assert pc_block.wanted_for_agent(db, win) == [{"key": "cursor", "name": "Cursor", "mode": "deny_run"}]
    assert pc_block.wanted_for_agent(db, old) == [{"key": "cursor", "name": "Cursor"}]
    assert pc_block.wanted_for_agent(db, older) == [{"key": "cursor", "name": "Cursor"}]
    assert decisions.wanted_for_agent(db, old) is None and sa.for_agent(db, old) is None
    t = db.get(Tenant, 1)
    t.settings = {pc_block.SETTING: False}
    db.commit()
    assert pc_block.wanted_for_agent(db, old) == []                 # switch off: unblock, exactly as before


# ─── AI targets through the same action ──────────────────────────────────────

def test_ai_plan_reasons(db):
    _reject_ai(db)
    _pc(db, "win")
    _pc(db, "old", "1.5.3")
    _pc(db, "nil", None)
    _pc(db, "mac", os_family="darwin")
    _pc(db, "user", privileged=False)
    by = {p["host_name"]: p for p in sa.plan(db, 1, "ai", "cursor")["pcs"]}
    assert by["win"]["can"] and by["win"]["online"] and by["win"]["via"] == "agent"
    assert by["old"]["reason"] == sa.OLD_AGENT
    assert by["nil"]["reason"] == agentless.NO_LOGIN and by["nil"]["via"] is None
    assert by["mac"]["reason"] == sa.UNIX_OFF
    assert by["user"]["reason"] == sa.NEEDS_ADMIN


def test_ai_needs_the_switch_and_a_signing_key(db, monkeypatch):
    _reject_ai(db)
    _pc(db, "win")
    t = db.get(Tenant, 1)
    t.settings = {pc_block.SETTING: False}
    db.commit()
    with pytest.raises(ValueError, match="Block rejected AI tools"):
        sa.request(db, 1, 1, "ai", "cursor", "stop")
    t.settings = {pc_block.SETTING: True}
    db.commit()
    with pytest.raises(ValueError):
        sa.request(db, 1, 1, "ai", "cursor", "uninstall")      # not a phase-1 kind
    monkeypatch.delenv(signing.KEY_ENV)
    with pytest.raises(ValueError, match="signing key"):
        sa.request(db, 1, 1, "ai", "cursor", "stop")


def test_ai_switch_off_cancels_before_delivery(db):
    _reject_ai(db)
    _, win = _pc(db, "win")
    sa.request(db, 1, 1, "ai", "cursor", "stop")
    db.get(Tenant, 1).settings = {pc_block.SETTING: False}
    db.commit()
    assert sa.for_agent(db, win) == []
    assert db.query(SoftwareAction).one().state == "cancelled"


def test_ai_decision_through_the_generic_endpoint_sets_the_ai_approval(db):
    _pc(db, "win")
    decisions.set_decision(db, 1, 7, "ai", "cursor", "rejected", True, "no")
    row = db.query(AiApproval).one()
    assert (row.status, row.block_mode, row.block_on_pcs) == ("rejected", "deny_run", True)
    decisions.set_decision(db, 1, 7, "ai", "cursor", "allowed")
    assert (db.query(AiApproval).one().status, db.query(AiApproval).one().block_mode) == ("approved", None)


def test_allow_again_drops_keep_stopped_on_the_ai_approval(db):
    assert set_approval(db, 1, 1, "cursor", "rejected", "no", block_mode="deny_run")["block_mode"] == "deny_run"
    set_approval(db, 1, 1, "cursor", "approved")
    assert db.query(AiApproval).one().block_mode is None


# ─── shared rules ────────────────────────────────────────────────────────────

def test_rate_limit_is_per_pc_and_late_results_are_kept(db):
    _reject_sw(db)
    a, _ = _pc(db, "a")
    b, ag_b = _pc(db, "b")
    sa.request(db, 1, 1, "software", SLACK, "stop", asset_ids=[a.id])
    assert sa.request(db, 1, 1, "software", SLACK, "stop", asset_ids=[b.id])["queued"] == 1
    with pytest.raises(ValueError, match="Wait a minute"):
        sa.request(db, 1, 1, "software", SLACK, "stop", asset_ids=[a.id])
    sa.for_agent(db, ag_b)
    row = db.query(SoftwareAction).filter_by(asset_id=b.id).one()
    row.state = "expired"
    db.commit()
    assert sa.record_results(db, ag_b, [{"id": row.id, "state": "done", "stopped": 1}]) == 1


def test_expired_actions_are_never_sent(db):
    _reject_sw(db)
    _, win = _pc(db, "win")
    sa.request(db, 1, 1, "software", SLACK, "stop")
    row = db.query(SoftwareAction).one()
    row.expires_at = datetime.utcnow() - timedelta(seconds=1)
    db.commit()
    assert sa.for_agent(db, win) == []
    assert db.get(SoftwareAction, row.id).state == "expired"


def test_needs_admin(db):
    _reject_sw(db)
    _, win = _pc(db, "win", privileged=False)
    assert sa.request(db, 1, 1, "software", SLACK, "stop")["actions"][0]["state"] == "needs_admin"
    assert sa.request(db, 1, 1, "software", SLACK, "preview")["actions"][0]["state"] == "queued"
    pc_block.record_results(db, win, [{"key": "cursor", "state": "needs_admin", "detail": "run as admin"}])
    assert db.query(AiPcBlock).one().state == "needs_admin"
