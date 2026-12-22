"""Uninstall on PCs (phase 3): off until the organization turns it on, only after a check on the PC showed the exact
command, confirmed by name, and the PC is sent that exact command inside the signed target (it runs only that).
Agent and agentless get the same row and store the same result."""
import json
from datetime import datetime

import pytest

from grc.models import Tenant
from grc.modules.ai_inventory import pc_block
from grc.modules.software_enforce import actions as sa, decisions, protected
from grc.modules.software_enforce.models import SoftwareAction
from tests.test_software_enforce_agentless import (SLACK, _decoded_win, _pc, db, pc_runs)  # noqa: F401 (fixtures)

CMD = r'"D:\Apps\Slack\unins000.exe" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART'


def _switch(db, on):
    t = db.get(Tenant, 1)
    t.settings = {**(t.settings or {}), protected.SETTING: {**protected.settings_of(t.settings), "uninstall": on}}
    db.commit()


def _checked(db, pc_runs, command=CMD):
    sent, answer = pc_runs
    answer.update({"uninstall": command, "uninstall_why": ""})
    sa.request(db, 1, 7, "software", SLACK, "preview")
    row = db.query(SoftwareAction).filter_by(kind="preview").order_by(SoftwareAction.id.desc()).first()
    db.refresh(row)
    assert row.state == "done" and row.result.get("uninstall", "") == command
    return row


def test_the_switch_is_off_by_default_and_kept_when_left_out():
    assert protected.settings_of(None)["uninstall"] is False
    assert protected.clean_settings({"categories": [], "items": []})["uninstall"] is False
    assert protected.clean_settings({"categories": [], "items": [], "uninstall": True})["uninstall"] is True


def test_uninstall_needs_the_switch_then_a_check(db, pc_runs):
    decisions.set_decision(db, 1, 7, "software", SLACK, "rejected", False, "no", None)
    _pc(db, "win")
    pc = sa.plan(db, 1, "software", SLACK, kind="uninstall")["pcs"][0]
    assert not pc["can"] and pc["reason"] == sa.UNINSTALL_OFF
    with pytest.raises(ValueError, match="off for your organization"):
        sa.request(db, 1, 7, "software", SLACK, "uninstall", confirm="Slack")
    _switch(db, True)
    pc = sa.plan(db, 1, "software", SLACK, kind="uninstall")["pcs"][0]
    assert not pc["can"] and pc["reason"] == sa.CHECK_FIRST
    # a check that found no clean uninstall says why, per PC
    pc_runs[1]["uninstall_why"] = "no silent switch"
    sa.request(db, 1, 7, "software", SLACK, "preview")
    assert sa.plan(db, 1, "software", SLACK, kind="uninstall")["pcs"][0]["reason"] == "no silent switch"


def test_an_ai_tool_is_uninstalled_from_its_software_entry(db):
    _switch(db, True)
    with pytest.raises(ValueError):
        sa.request(db, 1, 7, "ai", "cursor", "uninstall", confirm="Cursor")


def test_uninstall_sends_exactly_the_checked_command_and_stores_the_result(db, pc_runs):
    sent, answer = pc_runs
    decisions.set_decision(db, 1, 7, "software", SLACK, "rejected", False, "no", None)
    _pc(db, "win")
    _switch(db, True)
    _checked(db, pc_runs)
    assert sa.plan(db, 1, "software", SLACK, kind="uninstall")["pcs"][0]["command"] == CMD
    with pytest.raises(ValueError, match="type the name"):
        sa.request(db, 1, 7, "software", SLACK, "uninstall", confirm="slack app")
    answer.update({"state": "done", "detail": "Uninstalled (exit code 0).", "exit_code": 0, "uninstall": CMD})
    out = sa.request(db, 1, 7, "software", SLACK, "uninstall", confirm="Slack")
    assert out["queued"] == 1
    row = db.query(SoftwareAction).filter_by(kind="uninstall").one()
    db.refresh(row)
    assert json.loads(row.target)["expect"] == CMD                  # signed with the row (sha256 of the target)
    assert _decoded_win(sent[-1][1])["expect"] == CMD and _decoded_win(sent[-1][1])["kind"] == "uninstall"
    assert row.state == "done" and row.result["exit_code"] == 0 and row.result["uninstall"] == CMD


def test_the_agent_gets_the_command_in_its_signed_target(db):
    from grc.models._37_artifact_catalog_tenant_artifacts import ComplianceAgent
    decisions.set_decision(db, 1, 7, "software", SLACK, "rejected", False, "no", None)
    h = _pc(db, "win-agent", agent=True)
    _switch(db, True)
    now = datetime.utcnow()
    db.add(SoftwareAction(tenant_id=1, asset_id=h.id, target_type="software", target_key=SLACK, target_name="Slack",
                          kind="preview", via="agent", state="done", requested_at=now, expires_at=now,
                          finished_at=now, result={"uninstall": CMD}))
    db.commit()
    sa.request(db, 1, 7, "software", SLACK, "uninstall", confirm="Slack")
    agent = db.query(ComplianceAgent).filter_by(asset_id=h.id).one()
    got = sa.for_agent(db, agent)
    assert [a["kind"] for a in got] == ["uninstall"] and json.loads(got[0]["target"])["expect"] == CMD
    # the switch turned off before the PC asks: the agent never gets it
    db.query(SoftwareAction).filter_by(kind="uninstall").update({"state": "queued"})
    db.commit()
    _switch(db, False)
    assert sa.for_agent(db, agent) == []
    assert db.query(SoftwareAction).filter_by(kind="uninstall").one().state == "cancelled"
    assert pc_block  # the AI switch stays separate
