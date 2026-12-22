"""Websites and browser extensions blocked in the browsers (software_enforce/browser.py): exact keys, the signed
per-agent list ("br_block"), results, agentless runs with the same per-value result, and allow again."""
import base64
import hashlib
import json
from datetime import datetime

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from grc.models._37_artifact_catalog_tenant_artifacts import ComplianceAgent
from grc.modules.software_enforce import actions as sa, browser, decisions, signing
from grc.modules.software_enforce.models import SoftwareAction, SoftwareBlock
from tests.test_software_enforce_agentless import _pc, db, pc_runs  # noqa: F401 (fixtures)

EXT = "aapbdbdomjkkjkaonfhkkikfgjllcleb"


def _agent(db, h, version="1.5.4"):
    ag = ComplianceAgent(tenant_id=1, asset_id=h.id, agent_name=f"a-{h.id}", os_family="windows", status="active",
                         agent_version=version, privileged=True, last_heartbeat_at=datetime.utcnow(),
                         api_token_hash=hashlib.sha256(f"tok-{h.id}".encode()).hexdigest())
    db.add(ag)
    db.commit()
    return ag


@pytest.mark.parametrize("target_type,raw,key", [
    ("web_domain", " WWW.ChatGPT.com. ", "web:chatgpt.com"),
    ("web_domain", "web:claude.ai", "web:claude.ai"),
    ("browser_extension", EXT.upper(), f"ext:{EXT}"),
    ("browser_extension", "tool@example.com", "ext:tool@example.com"),
])
def test_keys_are_exact(target_type, raw, key):
    assert browser.check(target_type, raw) == key


@pytest.mark.parametrize("target_type,raw", [
    ("web_domain", "*.chatgpt.com"), ("web_domain", "https://chatgpt.com/x"), ("web_domain", "10.0.0.1"),
    ("web_domain", "localhost"), ("browser_extension", "short"), ("browser_extension", "..\\x"),
])
def test_anything_but_an_exact_host_or_id_is_refused(target_type, raw):
    with pytest.raises(ValueError):
        browser.check(target_type, raw)


def test_agent_gets_its_signed_list_and_software_list_stays_apart(db):
    h = _pc(db, "win-agent", agent=False)
    ag = _agent(db, h)
    old = _agent(db, _pc(db, "old"), "1.5.3")
    decisions.set_decision(db, 1, 7, "web_domain", "chatgpt.com", "rejected", True, "no AI sites")
    decisions.set_decision(db, 1, 7, "browser_extension", EXT, "rejected", True, "no")
    decisions.set_decision(db, 1, 7, "web_domain", "claude.ai", "rejected", False, "record only")
    got = browser.wanted_for_agent(db, ag)
    assert [(w["kind"], w["value"]) for w in got] == [("extension", EXT), ("domain", "chatgpt.com")]
    pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(signing.public_key()))
    for w in got:
        pub.verify(base64.b64decode(w["sig"]), browser.message(ag.api_token_hash, h.id, w["kind"], w["value"]))
    assert browser.wanted_for_agent(db, old) is None
    assert decisions.wanted_for_agent(db, ag) == []                 # not in the software keep-stopped list
    with pytest.raises(ValueError):
        sa.request(db, 1, 7, "web_domain", "chatgpt.com", "stop")    # no stop now for a site


def test_agent_results_and_allow_again(db):
    h = _pc(db, "win-agent")
    ag = _agent(db, h)
    decisions.set_decision(db, 1, 7, "web_domain", "chatgpt.com", "rejected", True)
    n = browser.record_agent_results(db, ag, [
        {"kind": "domain", "value": "chatgpt.com", "state": "blocked", "detail": "Blocked in Chrome, Edge, Firefox."},
        {"kind": "domain", "value": "not-asked.com", "state": "blocked"}])
    assert n == 1
    b = db.query(SoftwareBlock).filter_by(target_key="web:chatgpt.com").one()
    assert (b.state, b.via, b.detail) == ("blocked", "agent", "Blocked in Chrome, Edge, Firefox.")
    decisions.set_decision(db, 1, 7, "web_domain", "chatgpt.com", "allowed")
    assert browser.wanted_for_agent(db, ag) == []                   # the agent removes ours
    browser.record_agent_results(db, ag, [])
    db.commit()
    assert db.query(SoftwareBlock).filter_by(target_key="web:chatgpt.com").one().state == "unblocked"


def test_plan_lists_every_pc_the_decision_covers(db):
    _agent(db, _pc(db, "win-agent"))
    _pc(db, "lin", os_family="linux")
    p = sa.plan(db, 1, "web_domain", "chatgpt.com", kind="keep", assume_rejected=True)
    by = {x["host_name"]: x for x in p["pcs"]}
    assert p["name"] == "chatgpt.com" and by["win-agent"]["via"] == "agent" and by["lin"]["via"] == "agentless"
    assert all(x["can"] for x in p["pcs"])


def test_agentless_pc_gets_the_same_list_and_result(db, pc_runs):
    sent, answer = pc_runs
    lin = _pc(db, "lin", os_family="linux")
    answer.update(state="done", detail="Browser policy: 1 of 1 blocked.", values=[
        {"kind": "domain", "value": "chatgpt.com", "state": "blocked", "detail": "Blocked in Chrome, Firefox."}])
    decisions.set_decision(db, 1, 7, "web_domain", "chatgpt.com", "rejected", True)
    db.commit()
    row = db.query(SoftwareAction).filter_by(asset_id=lin.id, kind="browser").one()
    assert row.state == "done" and json.loads(row.target)["values"] == [{"kind": "domain", "value": "chatgpt.com"}]
    lines = base64.b64decode(sent[-1][1]).decode().splitlines()
    assert "kind=browser" in lines and f"domain={base64.b64encode(b'chatgpt.com').decode()}" in lines
    b = db.query(SoftwareBlock).filter_by(asset_id=lin.id, target_key="web:chatgpt.com").one()
    assert (b.state, b.via) == ("blocked", "agentless")
    answer.update(values=[])
    decisions.set_decision(db, 1, 7, "web_domain", "chatgpt.com", "allowed")
    db.commit()
    assert db.query(SoftwareAction).filter_by(asset_id=lin.id, kind="browser").count() == 2
    assert db.query(SoftwareBlock).filter_by(asset_id=lin.id, target_key="web:chatgpt.com").one().state == "unblocked"


def test_preview_for_one_pc_judges_the_decision_being_made(db):
    # an earlier "allow again" on this PC must not make the preview of a new rejection for it say "not rejected"
    h = _pc(db, "win-agentless")
    decisions.set_decision(db, 1, 7, "web_domain", "chatgpt.com", "allowed", asset_id=h.id)
    org = sa.plan(db, 1, "web_domain", "chatgpt.com", [h.id], kind="keep", assume_rejected=True)["pcs"][0]
    assert not org["can"] and org["reason"] == sa.OWN_ALLOWED      # an organization-wide rejection keeps its exception
    mine = sa.plan(db, 1, "web_domain", "chatgpt.com", [h.id], kind="keep", assume_rejected=True, deciding_for=h.id)
    assert mine["pcs"][0]["can"] and mine["can_act"] == 1


def test_an_ai_tools_site_saves_its_ai_approval_too(db):
    from grc.modules.ai_inventory.models import AiApproval
    h = _pc(db, "win-agentless")
    with pytest.raises(ValueError):
        decisions.set_decision(db, 1, 7, "web_domain", "chatgpt.com", "rejected", True, "x", ai_tool_key="no-such-tool")
    with pytest.raises(ValueError):
        decisions.set_decision(db, 1, 7, "web_domain", "chatgpt.com", "rejected", True, "", ai_tool_key="chatgpt")
    decisions.set_decision(db, 1, 7, "web_domain", "chatgpt.com", "rejected", True, "no AI sites", h.id,
                           ai_tool_key="chatgpt")
    a = db.query(AiApproval).filter_by(catalogue_key="chatgpt").one()
    assert (a.status, a.conditions, a.asset_id, a.block_mode) == ("rejected", "no AI sites", h.id, None)
    decisions.set_decision(db, 1, 7, "web_domain", "chatgpt.com", "allowed", asset_id=h.id, ai_tool_key="chatgpt")
    db.refresh(a)
    assert a.status == "approved"
    with pytest.raises(ValueError):
        decisions.set_decision(db, 1, 7, "software", "slack|slack technologies", "rejected", reason="x",
                               ai_tool_key="chatgpt")


def test_an_organization_wide_plan_says_when_a_pcs_own_decision_allows_it(db):
    h = _pc(db, "win-agentless")
    decisions.set_decision(db, 1, 7, "software", "slack|slack technologies", "allowed", asset_id=h.id)
    pc = sa.plan(db, 1, "software", "slack|slack technologies", kind="stop", assume_rejected=True)["pcs"][0]
    assert not pc["can"] and pc["reason"] == sa.OWN_ALLOWED


def test_saving_an_ai_tools_approval_needs_the_ai_edit_permission(db, monkeypatch):
    from types import SimpleNamespace
    from fastapi import HTTPException
    from grc.modules.software_enforce import router
    from grc.routers import admin_router
    monkeypatch.setattr(router, "_tenant", lambda db, user: 1)
    monkeypatch.setattr(admin_router, "check_permission", lambda user, db, perm: perm != router.AI_APPROVAL_EDIT)
    body = router.DecisionIn(target_type="web_domain", target_key="chatgpt.com", status="rejected", keep_stopped=True,
                             reason="no", ai_tool_key="chatgpt")
    with pytest.raises(HTTPException) as e:
        router.post_decision(body, db, SimpleNamespace(id=7))
    assert e.value.status_code == 403
    monkeypatch.setattr(admin_router, "check_permission", lambda user, db, perm: True)
    assert router.post_decision(body, db, SimpleNamespace(id=7))["status"] == "rejected"
