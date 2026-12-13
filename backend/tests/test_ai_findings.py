"""AI findings (F8): definitions, severities, link target, and open -> close on the next collection."""
from datetime import datetime, timedelta

import pytest

from grc.models import ITAsset, Vulnerability, VulnerabilityAssetLink
from grc.modules.ai_inventory.findings import finding_label, finding_rows, vuln_id
from grc.modules.ai_inventory.service import ingest_ai_items, sync_ai_findings
from tests.ai_inventory_db import collect, host, make_db, stub_pentest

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
    collect(db, a, [{"key": "ollama", "listen": [{"port": 11434, "bind": "0.0.0.0"}]}], "agent", now=T0)
    v = _open(db, a.id)
    exp = v["AI runtime exposed on the network: Ollama"]
    assert exp.status == "open" and exp.severity == "high" and exp.source == "agent:ai" and exp.affected_host == "ws01"
    assert v["Unapproved AI tool: Ollama"].severity == "low"
    collect(db, a, [{"key": "ollama", "listen": [{"port": 11434, "bind": "127.0.0.1"}]}], "agent",
            now=T0 + timedelta(hours=1))
    v = _open(db, a.id)
    assert v["AI runtime exposed on the network: Ollama"].status == "auto_closed_fixed"
    assert v["Unapproved AI tool: Ollama"].status == "open"
    # rebinding to the network reopens the same finding (same vuln_id), never a duplicate
    collect(db, a, [{"key": "ollama", "listen": [{"port": 11434, "bind": "0.0.0.0"}]}], "agent",
            now=T0 + timedelta(hours=2))
    assert db.query(Vulnerability).count() == 2 and _open(db, a.id)["AI runtime exposed on the network: Ollama"].status == "open"


def test_accepted_finding_is_never_closed(db):
    a = host(db)
    collect(db, a, [{"key": "ollama", "listen": [{"port": 11434, "bind": "0.0.0.0"}]}], "agent", now=T0)
    _open(db, a.id)["AI runtime exposed on the network: Ollama"].status = "accepted"
    db.commit()
    collect(db, a, [{"key": "ollama", "listen": []}], "agent", now=T0 + timedelta(hours=1))
    assert _open(db, a.id)["AI runtime exposed on the network: Ollama"].status == "accepted"


def test_tracked_item_findings_link_to_the_child(db):
    a = host(db)
    child = ITAsset(tenant_id=1, name="Ollama @ ws01", asset_type="application", parent_asset_id=a.id, os_normalized="ollama")
    db.add(child)
    db.commit()
    collect(db, a, [{"key": "ollama", "listen": [{"port": 11434, "bind": "0.0.0.0"}]},
                    {"key": "cursor", "user": "alice"}], "agent", now=T0)
    assert set(_open(db, child.id)) == {"AI runtime exposed on the network: Ollama", "Unapproved AI tool: Ollama"}
    assert set(_open(db, a.id)) == {"Unapproved AI tool: Cursor"}
    assert all(v.affected_host == "ws01" for v in _open(db, child.id).values())


EXPOSED = [{"key": "ollama", "listen": [{"port": 11434, "bind": "0.0.0.0"}]}]
LOOPBACK = [{"key": "ollama", "listen": [{"port": 11434, "bind": "127.0.0.1"}]}]


def test_ingest_inside_a_savepoint_never_commits(db):
    a = host(db)

    def _no_commit():
        raise AssertionError("ingest_ai_items committed")

    db.commit = _no_commit
    sp = db.begin_nested()
    out = ingest_ai_items(db, a, EXPOSED, "agent", now=T0)
    assert db.in_nested_transaction() and out["findings_due"] is True and out["ids"] == [f"{a.id}:ollama"]
    assert "ai_items" in a.platform_properties and db.query(Vulnerability).count() == 0  # findings are not written here
    sp.rollback()  # the caller's savepoint fails: every AI change goes with it
    del db.commit
    db.commit()
    assert "ai_items" not in (db.get(ITAsset, a.id).platform_properties or {})
    # the same collection committed by its caller, then findings synced at top level
    with db.begin_nested():
        ingest_ai_items(db, a, EXPOSED, "agent", now=T0)
    db.commit()
    assert sync_ai_findings(db, a) == 2 and len(_open(db, a.id)) == 2


def test_nothing_collected_is_not_findings_due(db):
    a = host(db)
    assert ingest_ai_items(db, a, [], "agent", now=T0) == {"created": 0, "updated": 0, "removed": 0, "ids": [],
                                                           "findings_due": False}


def test_last_finding_closes_after_approval(db):
    from grc.modules.ai_inventory.approval import set_approval
    a = host(db)
    collect(db, a, LOOPBACK, now=T0)
    (only,) = _open(db, a.id).values()
    assert only.title == "Unapproved AI tool: Ollama" and only.status == "open"
    set_approval(db, 1, 7, "ollama", "approved")
    v = _open(db, a.id)["Unapproved AI tool: Ollama"]
    assert v.status == "auto_closed_fixed" and v.closed_by == "AI_DISCOVERY"
    assert v.closure_evidence["basis"] == "ai_condition_no_longer_true"
    # rejecting it later reopens the same finding (same vuln_id), never a duplicate
    set_approval(db, 1, 7, "ollama", "rejected", "not allowed")
    v = _open(db, a.id)["Rejected AI tool: Ollama"]
    assert v.status == "open" and v.severity == "medium" and db.query(Vulnerability).count() == 1


def test_last_finding_closes_after_rebind(db):
    from grc.modules.ai_inventory.approval import set_approval
    a = host(db)
    set_approval(db, 1, 7, "ollama", "approved")
    collect(db, a, EXPOSED, now=T0)
    (only,) = _open(db, a.id).values()
    assert only.title == "AI runtime exposed on the network: Ollama" and only.status == "open"
    collect(db, a, LOOPBACK, now=T0 + timedelta(hours=1))
    assert _open(db, a.id)["AI runtime exposed on the network: Ollama"].status == "auto_closed_fixed"


def test_last_finding_closes_when_mcp_server_removed(db):
    from grc.modules.ai_inventory.approval import set_approval
    a = host(db)
    set_approval(db, 1, 7, "claude", "approved")
    fs = {"name": "fs", "command": "npx @modelcontextprotocol/server-filesystem"}
    collect(db, a, [{"key": "claude", "mcp_servers": [fs]}], now=T0)
    (only,) = _open(db, a.id).values()
    assert only.title.startswith("AI agent tool with shell or file access") and only.status == "open"
    collect(db, a, [{"key": "claude", "mcp_servers": []}], now=T0 + timedelta(hours=1))
    assert db.get(Vulnerability, only.id).status == "auto_closed_fixed"


def test_last_finding_closes_when_item_removed(db):
    a = host(db)
    collect(db, a, LOOPBACK, now=T0)
    for n in range(1, 4):   # removed after MISSES_TO_DROP full collections without it
        collect(db, a, [], now=T0 + timedelta(hours=n))
    assert db.get(ITAsset, a.id).platform_properties["ai_items"][0]["status"] == "removed"
    assert _open(db, a.id)["Unapproved AI tool: Ollama"].status == "auto_closed_fixed"


def test_other_hosts_ai_findings_are_untouched(db):
    a, b = host(db), host(db, name="ws02", host_name="ws02", ip_address="10.0.0.6")
    collect(db, a, LOOPBACK, now=T0)
    collect(db, b, LOOPBACK, now=T0)
    for n in range(1, 4):
        collect(db, a, [], now=T0 + timedelta(hours=n))
    assert _open(db, a.id)["Unapproved AI tool: Ollama"].status == "auto_closed_fixed"
    assert _open(db, b.id)["Unapproved AI tool: Ollama"].status == "open"


# ─── integration: agentless/probe callers ingest inside their transaction, then sync after commit ───
def test_sync_after_commit_writes_findings_skips_hosts_without_ai_and_survives_a_failing_host(monkeypatch):
    from grc.modules.ai_inventory import service
    stub_pentest(monkeypatch)
    db = make_db()
    a, b, c = host(db), host(db, name="ws02", host_name="ws02", ip_address="10.0.0.6"), \
        host(db, name="ws03", host_name="ws03", ip_address="10.0.0.7")
    with db.begin_nested():                      # what deep_collect / resolver do: ingest inside their own savepoint
        ingest_ai_items(db, a, [{"key": "ollama", "listen": [{"port": 11434, "bind": "0.0.0.0"}]}], "agentless", now=T0)
        ingest_ai_items(db, c, [{"key": "ollama", "listen": [{"port": 11434, "bind": "0.0.0.0"}]}], "probe", now=T0)
    db.commit()
    real = service.sync_ai_findings

    def flaky(db_, h):
        if h.id == c.id:
            raise RuntimeError("one host's sync fails")
        return real(db_, h)

    monkeypatch.setattr(service, "sync_ai_findings", flaky)
    service.sync_after_commit(db, [a, b, c, None])          # b has no AI items: skipped; c fails: logged, others kept
    titles = {v.title.split(":")[0] for v in db.query(Vulnerability).all()}
    assert "AI runtime exposed on the network" in titles
    linked = {l.asset_id for l in db.query(VulnerabilityAssetLink).all()}
    assert a.id in linked and b.id not in linked and c.id not in linked


def test_resolver_returns_the_ingested_host_for_the_post_commit_sync(monkeypatch):
    import types
    from contextlib import contextmanager
    from grc.modules.asset_discovery.services import resolver
    from grc.modules.asset_discovery.services import ai_probe
    from grc.modules.ai_inventory import service
    monkeypatch.setattr(ai_probe, "ai_discovery_on", lambda db, t: True)
    monkeypatch.setattr(service, "ingest_ai_items", lambda *a, **k: {"findings_due": True})

    class DB:
        def get(self, model, id_):
            return types.SimpleNamespace(id=id_)

        @contextmanager
        def begin_nested(self):
            yield

    obs = types.SimpleNamespace(id=5, tenant_id=1, resolved_asset_id=42,
                                raw={"fingerprint": {"surface_scan": {"ai_services": [{"key": "ollama"}]}}})
    assert resolver._ingest_probed_ai(DB(), obs).id == 42
    obs.raw = {"fingerprint": {"surface_scan": {"ai_services": []}}}
    assert resolver._ingest_probed_ai(DB(), obs) is None
