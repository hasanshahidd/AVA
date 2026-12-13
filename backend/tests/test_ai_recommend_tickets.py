"""AI tools: the rules-based suggestion (recommend.py) and the Help Desk ticket of a rejected tool still on a PC
(tickets.py): one per tool per PC, never twice on a rescan, resolved when the tool is gone or no longer rejected."""
import pytest

from grc.models import IntegrationConnection, VulnRemediationPlan, VulnTicketLink
from grc.modules.ai_inventory import recommend as R
from grc.modules.ai_inventory.approval import set_approval
from tests.ai_inventory_db import collect, host, make_db, stub_pentest


def _t(**kw):
    return {"key": "x", "name": "X", "category": "desktop_app", "provider": "Acme", "deployment": "local", "known": True,
            "hosts": 1, "users": 1, "exposed_hosts": 0, "shell_hosts": 0, "rule_hits": 0, "sdk": False, **kw}


def test_suggestion_is_deterministic_with_plain_reasons():
    ok = R.recommend(_t())
    assert ok["suggested"] == "approved" and ok["points"] == 0 and ok["conditions"] is None
    assert ok["reasons"] == ["Runs on the PC: prompts stay on the machine.", "A known vendor (Acme) with nothing risky seen.",
                             "Used on 1 PC by 1 person."]
    cloud = R.recommend(_t(deployment="cloud", hosts=3, users=4))
    assert cloud["suggested"] == "approved_with_conditions"
    assert cloud["reasons"] == ["Prompts and anything pasted go to Acme's cloud.", "Used on 3 PCs by 4 persons."]
    assert cloud["conditions"] == "No customer or confidential data in prompts"
    bad = R.recommend(_t(known=False, exposed_hosts=2, shell_hosts=1, rule_hits=5, deployment="cloud"))
    assert bad["suggested"] == "rejected" and bad["points"] == 11 and bad["conditions"] is None
    assert len(bad["reasons"]) == 4 and bad["reasons"][0].startswith("Not a vendor CAIVA knows")
    assert "open to the network on 2 PCs" in bad["reasons"][1]
    assert R.recommend(_t(category="browser_extension", sdk=True))["points"] == 2
    assert R.recommend(_t(provider="various", deployment="cloud"))["reasons"][0] == "Prompts and anything pasted go to the vendor's cloud."


@pytest.fixture()
def db(monkeypatch):
    stub_pentest(monkeypatch)
    s = make_db()
    IntegrationConnection.__table__.metadata.create_all(s.get_bind(), tables=[
        IntegrationConnection.__table__, VulnTicketLink.__table__, VulnRemediationPlan.__table__])
    s.add(IntegrationConnection(tenant_id=1, integration_type="native_helpdesk", connection_name="Help Desk",
                                category="ticketing", console_url="internal://helpdesk-native", is_active=True, status="connected"))
    s.commit()
    yield s
    s.close()


@pytest.fixture()
def hd(monkeypatch):
    """The Help Desk side: push_finding links a ticket (as the native path does), resolve() records the note."""
    from grc.modules.helpdesk_native import tickets as hd_tickets
    from grc.services import itsm_service
    made, resolved = [], []

    def push(db, vuln, conn, user_id=None):
        made.append((vuln.vuln_id, db.query(VulnRemediationPlan).filter_by(vulnerability_id=vuln.id).one().fix_artifact))
        db.add(VulnTicketLink(tenant_id=vuln.tenant_id, vulnerability_id=vuln.id, connection_id=conn.id,
                              kind="vulnerability", external_ticket_id=f"T{len(made)}"))
        return {"created": True, "external_ticket_id": f"T{len(made)}"}

    monkeypatch.setattr(itsm_service, "push_finding", push)
    monkeypatch.setattr(hd_tickets, "resolve", lambda db, tid, name, code, notes, **kw: resolved.append((name, notes)) or {"ok": True})
    return made, resolved


def test_rejected_tool_on_a_pc_gets_one_ticket_closed_when_unrejected(db, hd):
    made, resolved = hd
    a, b = host(db, name="ws01"), host(db, name="ws02", host_name="ws02")
    for h in (a, b):
        collect(db, h, [{"key": "cursor", "user": "alice"}], "agent")
    assert made == []                                                     # unreviewed: no ticket
    set_approval(db, 1, 7, "cursor", "rejected", "sends code to an unvetted cloud")
    assert len(made) == 2                                                 # one per PC
    assert "Remove Cursor from ws01" in made[0][1] and "Reason: sends code to an unvetted cloud" in made[0][1]
    collect(db, a, [{"key": "cursor", "user": "alice"}], "agent")         # rescan: still there, no second ticket
    assert len(made) == 2 and resolved == []
    set_approval(db, 1, 7, "cursor", "approved_with_conditions", "Business plan only", asset_id=b.id)
    assert resolved == [("T2", "Cursor is no longer rejected in AI inventory (decision now: approved with conditions).")]


def test_ticket_resolves_when_a_later_scan_no_longer_finds_the_tool(db, hd):
    made, resolved = hd
    a = host(db)
    collect(db, a, [{"key": "cursor", "user": "alice"}], "agent")
    set_approval(db, 1, 7, "cursor", "rejected", "not allowed")
    assert len(made) == 1
    for _ in range(3):                                                    # uninstalled: gone after three misses
        assert resolved == []
        collect(db, a, [], "agent")
    assert resolved == [("T1", "Cursor is no longer found on ws01 by the latest scan.")]
    collect(db, a, [], "agent")
    assert len(resolved) == 1                                             # resolved once


@pytest.mark.parametrize("source", ["agent", "agentless"])
def test_agent_and_agentless_items_give_the_same_decision_results(db, hd, source):
    """Owner rule: an item the agentless scan (WinRM / SSH) found behaves exactly like one the agent found."""
    from grc.models import Vulnerability
    from grc.modules.ai_inventory.router import _rows
    from grc.modules.ai_inventory.service import hosts_with_ai
    from grc.modules.risk_posture.telemetry import _attr_factor
    made, _ = hd
    a = host(db)
    collect(db, a, [{"key": "cursor", "user": "alice"}], source)
    (tool,) = R.tools(db, 1, _rows(db, hosts_with_ai(db, 1), tracked_ids=False))
    assert (tool["key"], tool["hosts"], tool["users"], tool["recommendation"]["suggested"]) == ("cursor", 1, 1, "approved_with_conditions")
    set_approval(db, 1, 7, "cursor", "rejected", "sends code to an unvetted cloud")
    db.refresh(a)
    v = db.query(Vulnerability).filter(Vulnerability.title == "Rejected AI tool: Cursor").one()
    assert (v.severity, v.source) == ("medium", f"{source}:ai")
    assert v.description == "Cursor (ai coding tool) is in use on ws01 (users: alice); its approval is rejected — reason: sends code to an unvetted cloud."
    assert _attr_factor("ai", "approval", a, {}, False)[:2] == (1.0, "AI tool rejected: Cursor — reason: sends code to an unvetted cloud")
    assert len(made) == 1 and "Remove Cursor from ws01 (uninstall the app, or remove the extension / CLI) for: alice." in made[0][1]
