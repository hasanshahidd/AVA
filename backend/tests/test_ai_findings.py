"""AI findings (F8): definitions, severities, link target, and open -> close on the next collection."""
from datetime import datetime, timedelta

import pytest

from grc.models import ITAsset, Vulnerability, VulnerabilityAssetLink
from grc.modules.ai_inventory.findings import finding_label, finding_rows, vuln_id
from grc.modules.ai_inventory.service import ingest_ai_items
from tests.ai_inventory_db import host, make_db, stub_pentest

T0 = datetime(2026, 12, 7, 10, 0, 0)


def _it(**kw):
    base = {"key": "ollama", "category": "local_model_server", "name": "Ollama", "version": "0.5.7", "users": [],
            "listen": [], "mcp_servers": [], "approval": {"status": "unreviewed", "conditions": None},
            "sources": {"agent": {}}, "status": "present", "exposed": False}
    return {**base, **kw}


def _defs(rows):
    return {r["fields"]["title"].split(":")[0]: r["fields"]["severity"] for r in rows}


def test_definitions_and_severities():
    exp = _it(exposed=True, listen=[{"port": 11434, "bind": "0.0.0.0"}])
    rows = finding_rows(1, "ws01", exp, "agent")
    assert _defs(rows) == {"AI runtime exposed on the network": "high", "Unapproved AI tool": "low"}
    e = next(r for r in rows if r["fields"]["severity"] == "high")
    assert e["affected_port"] == 11434 and e["fields"]["source"] == "agent:ai" and e["vid"] == vuln_id(1, "EXPOSED", "ollama")
    assert _defs(finding_rows(1, "ws01", _it(approval={"status": "rejected"}), "agent")) == {"Rejected AI tool": "medium"}
    assert finding_rows(1, "ws01", _it(approval={"status": "approved"}), "agent") == []
    assert finding_rows(1, "ws01", _it(approval={"status": "approved_with_conditions"}), "agent") == []
    assert finding_rows(1, "ws01", _it(key="py-torch", category="python_library"), "agent") == []  # facts, not tools
    mcp = _it(key="claude", category="desktop_app", approval={"status": "approved"},
              mcp_servers=[{"name": "fs", "command": "npx @modelcontextprotocol/server-filesystem"}, {"name": "git", "command": "uvx mcp-server-git"}])
    (m,) = finding_rows(1, "ws01", mcp, "agent")
    assert m["fields"]["severity"] == "high" and "fs" in m["fields"]["evidence"] and "git" not in m["fields"]["evidence"]
    assert finding_rows(1, "ws01", _it(status="removed", exposed=True), "agent") == []


def test_saas_sightings_raise_only_rejected():
    seen = _it(key="chatgpt", category="desktop_app", sources={"netflow": {}})
    assert finding_label(seen, {}) == "netflow"
    assert finding_rows(1, "ws01", seen, "netflow") == []
    (r,) = finding_rows(1, "ws01", {**seen, "approval": {"status": "rejected"}}, "netflow")
    assert r["fields"]["source"] == "netflow:ai" and r["fields"]["severity"] == "medium"


def test_labels():
    assert finding_label(_it(sources={"probe": {}, "agentless": {}}), {}) == "agentless"
    assert finding_label(_it(sources={"inventory": {}}), {"agent": {"agent_id": 1}}) == "agent"
    assert finding_label(_it(sources={"inventory": {}}), {}) == "agentless"
    assert finding_label(_it(sources={"repo": {}}), {}) is None and finding_label(_it(sources={"cloud": {}}), {}) is None


@pytest.fixture()
def db(monkeypatch):
    stub_pentest(monkeypatch)
    s = make_db()
    yield s
    s.close()


def _open(db, asset_id):
    return {v.title: v for v in db.query(Vulnerability).join(VulnerabilityAssetLink, VulnerabilityAssetLink.vulnerability_id == Vulnerability.id)
            .filter(VulnerabilityAssetLink.asset_id == asset_id).all()}


def test_exposed_opens_then_closes_after_rebind(db):
    a = host(db)
    ingest_ai_items(db, a, [{"key": "ollama", "listen": [{"port": 11434, "bind": "0.0.0.0"}]}], "agent", now=T0)
    v = _open(db, a.id)
    exp = v["AI runtime exposed on the network: Ollama"]
    assert exp.status == "open" and exp.severity == "high" and exp.source == "agent:ai" and exp.affected_host == "ws01"
    assert v["Unapproved AI tool: Ollama"].severity == "low"
    ingest_ai_items(db, a, [{"key": "ollama", "listen": [{"port": 11434, "bind": "127.0.0.1"}]}], "agent",
                    now=T0 + timedelta(hours=1))
    v = _open(db, a.id)
    assert v["AI runtime exposed on the network: Ollama"].status == "auto_closed_fixed"
    assert v["Unapproved AI tool: Ollama"].status == "open"
    # rebinding to the network reopens the same finding (same vuln_id), never a duplicate
    ingest_ai_items(db, a, [{"key": "ollama", "listen": [{"port": 11434, "bind": "0.0.0.0"}]}], "agent",
                    now=T0 + timedelta(hours=2))
    assert db.query(Vulnerability).count() == 2 and _open(db, a.id)["AI runtime exposed on the network: Ollama"].status == "open"


def test_accepted_finding_is_never_closed(db):
    a = host(db)
    ingest_ai_items(db, a, [{"key": "ollama", "listen": [{"port": 11434, "bind": "0.0.0.0"}]}], "agent", now=T0)
    _open(db, a.id)["AI runtime exposed on the network: Ollama"].status = "accepted"
    db.commit()
    ingest_ai_items(db, a, [{"key": "ollama", "listen": []}], "agent", now=T0 + timedelta(hours=1))
    assert _open(db, a.id)["AI runtime exposed on the network: Ollama"].status == "accepted"


def test_tracked_item_findings_link_to_the_child(db):
    a = host(db)
    child = ITAsset(tenant_id=1, name="Ollama @ ws01", asset_type="application", parent_asset_id=a.id, os_normalized="ollama")
    db.add(child)
    db.commit()
    ingest_ai_items(db, a, [{"key": "ollama", "listen": [{"port": 11434, "bind": "0.0.0.0"}]},
                            {"key": "cursor", "user": "alice"}], "agent", now=T0)
    assert set(_open(db, child.id)) == {"AI runtime exposed on the network: Ollama", "Unapproved AI tool: Ollama"}
    assert set(_open(db, a.id)) == {"Unapproved AI tool: Cursor"}
    assert all(v.affected_host == "ws01" for v in _open(db, child.id).values())
