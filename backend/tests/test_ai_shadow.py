"""Shadow AI: the AI website list (websites.py) and the Shadow AI view (shadow.py)."""
import json
import os
from collections import Counter
from datetime import date, datetime, timedelta

import pytest

from grc.models import ITAsset, NetFlowSeen, Tenant
from grc.modules.ai_inventory import catalogue, websites
from grc.modules.ai_inventory.approval import approval_for, set_approval
from grc.modules.ai_inventory.findings import approval_status, finding_rows
from grc.modules.ai_inventory.models import AiBrowserVisit, AiPcBlock, AiSaasUsage
from grc.modules.ai_inventory.shadow import shadow_view
from grc.modules.ai_keys.models import AiKeySighting
from grc.modules.ai_models.models import AiModelConnection
from grc.modules.ai_observability import net_usage
from grc.modules.ai_observability.models import AiObsNetUsage, AiObsSource
from grc.modules.netflow import ai_dest
from tests.ai_inventory_db import collect, host, make_db, stub_pentest

NOW = datetime(2026, 12, 21, 12, 0, 0)


# ─── the list ────────────────────────────────────────────────────────────────

_BEFORE = json.load(open(os.path.join(os.path.dirname(__file__), "fixtures", "ai_sites_before_merge.json"), encoding="utf-8"))


def _plain(v):
    return [_plain(x) for x in v] if isinstance(v, (list, tuple)) else {k: _plain(x) for k, x in v.items()} if isinstance(v, dict) else v


def test_every_catalogue_entry_from_before_the_merge_is_unchanged():
    # keys, names, categories, match rules and domains drive approvals and findings: all must stay as on main
    for key, before in _BEFORE["catalogue"].items():
        now = {k: v for k, v in _plain(catalogue.entry(key)).items() if k not in ("web_category", "risk")}
        assert now == before, key


def test_every_network_watch_service_from_before_the_merge_is_unchanged():
    for key, before in _BEFORE["net_services"].items():
        s = net_usage.AI_SERVICES[key]
        assert (s["name"], s["domains"], s.get("resolve", [])) == (before["name"], before["domains"], before["resolve"]), key


def _longest(name, table):
    best = max(((d, k) for k, ds in table.items() for d in ds if name == d or name.endswith("." + d)), key=lambda x: len(x[0]), default=None)
    return best[1] if best else None


def test_every_known_name_still_matches_the_same_tool_and_service():
    old_cat = {k: e["domains"] for k, e in _BEFORE["catalogue"].items()}
    old_net = {k: s["domains"] for k, s in _BEFORE["net_services"].items()}
    names = {n for ds in old_cat.values() for n in ds} | {n for s in _BEFORE["net_services"].values() for n in s["domains"] + s["resolve"]}
    for n in names:              # a name of a current tool or service still means it (a name nobody had may now be a new site)
        if _longest(n, old_cat):
            assert catalogue.match_domain(n) == _longest(n, old_cat), n
        if _longest(n, old_net):
            assert net_usage.service_of(n) == _longest(n, old_net), n


def test_approvals_and_findings_of_current_tools_are_kept(db):
    # approvals and findings hang on the catalogue key and category, which the tests above pin
    set_approval(db, 1, None, "chatgpt", "approved", None)
    set_approval(db, 1, None, "perplexity", "rejected", "no")
    for key, status, defs in (("chatgpt", "approved", set()), ("perplexity", "rejected", {"Rejected AI tool"}),
                              ("claude", "unreviewed", {"Unapproved AI tool"})):
        a = approval_for(db, 1, key, None)
        assert a["status"] == status, key
        item = {"key": key, "name": catalogue.entry(key)["name"], "category": catalogue.entry(key)["category"],
                "approval": {"status": a["status"], "conditions": a.get("conditions")}, "status": "present",
                "sources": {"agent": {}}, "users": [], "listen": [], "mcp_servers": [], "exposed": False}
        assert approval_status(item) == status
        assert {r["fields"]["title"].split(":")[0] for r in finding_rows(1, "ws01", item, "agent")} == defs, key


def test_one_list_feeds_the_catalogue_and_the_network_watch():
    assert net_usage.AI_SERVICES == websites.net_services()
    assert catalogue.entry("chatgpt")["domains"] == websites.domains("chatgpt")
    unmapped = {k for k in net_usage.AI_SERVICES if not websites.key_for_net(k)}
    assert unmapped == {"google-vertex", "azure-openai"}            # the bank's own cloud accounts: not shadow
    assert all(catalogue.entry(k) for k in websites.net_to_key().values())
    counts = Counter(d for e in catalogue.ENTRIES for d in e["domains"])
    assert [d for d, n in counts.items() if n > 1] == []


def test_new_sites_are_approvable_catalogue_entries_and_old_ones_keep_their_domains():
    poe = catalogue.entry("poe")
    assert poe["category"] == "cloud_ai_service" and poe["web"] and poe["risk"] == "high" and poe["web_category"] == "chat"
    assert catalogue.match_domain("app.otter.ai") == "otter" and catalogue.match_domain("chatgpt.com") == "chatgpt"
    assert catalogue.entry("chatgpt")["web_category"] == "chat" and not catalogue.entry("chatgpt").get("web")
    assert net_usage.service_of("otter.ai") == "otter"             # the agent's network watch gets the new sites
    assert net_usage.service_of("chatgpt.com") == "openai"         # old services unchanged


def test_netflow_address_matching_keeps_its_old_domains():
    asked = []
    ai_dest.clear_cache()
    ai_dest.resolve_map(lambda n: asked.append(n) or [])
    ai_dest.clear_cache()
    assert "chatgpt.com" in asked and "poe.com" not in asked


def test_extensions_and_key_providers_map_to_tools():
    assert websites.key_for_extension("Grammarly: AI Writing Assistant") == "grammarly"
    assert websites.key_for_extension("Claude") == "claude" and websites.key_for_extension("Dark Reader") is None
    assert websites.key_for_provider("openai") == "chatgpt" and websites.key_for_provider("nope") is None


# ─── the view ────────────────────────────────────────────────────────────────

@pytest.fixture()
def db(monkeypatch):
    stub_pentest(monkeypatch)
    s = make_db()
    ITAsset.__table__.metadata.create_all(s.get_bind(), tables=[
        AiObsNetUsage.__table__, AiKeySighting.__table__, AiSaasUsage.__table__, AiPcBlock.__table__,
        AiModelConnection.__table__, AiObsSource.__table__, AiBrowserVisit.__table__, NetFlowSeen.__table__])
    s.add(Tenant(id=1, name="Bank", slug="bank"))
    s.commit()
    yield s
    s.close()


def _net(db, h, service, user, process, day, minutes=5):
    t = datetime(day.year, day.month, day.day, 9)
    db.add(AiObsNetUsage(tenant_id=1, host_asset_id=h.id, day=day, service=service, user_name=user, process=process,
                         match="dns", origin="agent", first_seen=t, last_seen=t + timedelta(minutes=minutes),
                         minutes=minutes, connections=minutes))


def _estate(db):
    pc = host(db, name="fin-pc", host_name="fin-pc", department="Finance")
    collect(db, pc, [{"key": "chatgpt", "category": "desktop_app", "users": ["alice"]}], now=NOW - timedelta(days=2))
    today = NOW.date()
    _net(db, pc, "openai", "alice", "chrome.exe", today)
    _net(db, pc, "openai", "alice", "chrome.exe", today - timedelta(days=1))
    _net(db, pc, "poe", "bob", "msedge.exe", today - timedelta(days=3))
    _net(db, pc, "openai", "alice", "python.exe", today)                       # a program, not a browser
    db.add(AiKeySighting(tenant_id=1, host_asset_id=pc.id, provider="anthropic", fp="f" * 32, hint="abcd", kind="env",
                         where="ANTHROPIC_API_KEY", os_user="alice", origin="agent", first_seen=NOW, last_seen=NOW))
    pc.platform_properties = {**(pc.platform_properties or {}), "software_facts": {"chrome": {
        "product": "Google Chrome", "read_at": NOW.isoformat(),
        "properties": {"extensions": {"data": [{"name": "Grammarly: AI Writing", "user": "alice", "id": "KBFNBCAEPLBCIOAKKPCPGFKOBKGHLHEN"},
                                               {"name": "Dark Reader", "user": "alice"}]}}}}}
    db.add(AiSaasUsage(tenant_id=1, catalogue_key="deepseek", source="proxy:zscaler", user_ref="p:abc", day=today,
                       evidence={"requests": 7, "assets": [pc.id]}))
    db.add(AiSaasUsage(tenant_id=1, catalogue_key="copilot", source="identity:entra", user_ref="carol", day=today,
                       evidence={"assets": [999]}))
    db.commit()
    return pc


def _rows(view, **kw):
    return [r for r in view["rows"] if all(r.get(k) == v for k, v in kw.items())]


def test_every_place_ai_is_seen_becomes_a_row(db):
    pc = _estate(db)
    v = shadow_view(db, 1, 30, now=NOW)
    seen = {(r["key"], r["where"]) for r in v["rows"]}
    assert seen == {("chatgpt", "desktop_app"), ("chatgpt", "browser_site"), ("poe", "browser_site"),
                    ("claude", "api_key"), ("grammarly", "browser_ext"), ("deepseek", "connector"),
                    ("copilot", "connector")}
    site = _rows(v, key="chatgpt", where="browser_site")[0]
    assert site["user"] == "alice" and site["count"] == 10 and site["via"] == ["chrome"] and site["host_id"] == pc.id
    app = _rows(v, key="chatgpt", where="desktop_app")[0]
    assert set(app["via"]) == {"agent", "python"}                              # register item + its traffic, one row
    assert _rows(v, key="copilot")[0]["host_id"] is None and _rows(v, key="copilot")[0]["account"] == "company"
    assert _rows(v, key="deepseek")[0]["host_id"] == pc.id and _rows(v, key="deepseek")[0]["count"] == 7
    assert all(r["status"] == "unreviewed" and r["department"] in ("Finance", None) for r in v["rows"])
    assert v["counts"]["by_where"]["browser_site"] == 2 and v["counts"]["pcs"] == 1
    assert v["trend"][-1]["browser_site"] == 1 and v["trend"][-1]["connector"] == 2
    assert "chatgpt.com" in site["targets"]                    # network watch names no site: the tool's own domains
    assert _rows(v, where="browser_ext")[0]["targets"] == ["kbfnbcaeplbcioakkpcpgfkobkghlhen"]
    assert app["targets"] == []
    key_row = _rows(v, where="api_key")[0]
    assert key_row["via"] == ["anthropic key in a variable (…abcd)"] and "f" * 32 not in str(key_row)   # never the fp


def test_approving_a_tool_clears_every_path_of_it(db):
    _estate(db)
    set_approval(db, 1, None, "chatgpt", "approved")
    v = shadow_view(db, 1, 30, now=NOW)
    assert not _rows(v, key="chatgpt")
    set_approval(db, 1, None, "grammarly", "approved_with_conditions", "work account only")
    assert not _rows(shadow_view(db, 1, 30, now=NOW), key="grammarly")


def test_a_rejected_tool_still_seen_is_a_broken_rule_and_one_no_longer_seen_is_gone(db, monkeypatch):
    _estate(db)
    import grc.modules.ai_inventory.approval as appr

    class _Clock(datetime):
        @classmethod
        def utcnow(cls):
            return NOW - timedelta(days=2)
    monkeypatch.setattr(appr, "datetime", _Clock)
    set_approval(db, 1, None, "deepseek", "rejected", "data leaves for China")   # seen today: after the rejection
    set_approval(db, 1, None, "poe", "rejected", "no enterprise terms")          # last seen 3 days ago: before it
    v = shadow_view(db, 1, 30, now=NOW)
    ds = _rows(v, key="deepseek")[0]
    assert ds["status"] == "rule_broken" and ds["risk"] == "high" and ds["approval"]["reason"] == "data leaves for China"
    assert not _rows(v, key="poe")
    assert v["tools"][0]["key"] == "deepseek" and v["counts"]["rule_broken"] == 1


def test_a_sensitive_department_raises_the_risk(db):
    _estate(db)
    before = _rows(shadow_view(db, 1, 30, now=NOW), key="chatgpt", where="browser_site")[0]
    assert before["risk"] == "medium"
    t = db.query(Tenant).get(1)
    t.settings = {"ai_shadow_sensitive_departments": ["finance"]}
    db.commit()
    after = _rows(shadow_view(db, 1, 30, now=NOW), key="chatgpt", where="browser_site")[0]
    assert after["risk"] == "high" and "sensitive department" in after["risk_reasons"]


def test_tools_carry_their_gate(db, monkeypatch):
    pc = _estate(db)
    db.add(AiPcBlock(tenant_id=1, asset_id=pc.id, catalogue_key="chatgpt", state="blocked"))
    db.commit()
    from grc.ai_gateway.customer import bypass
    monkeypatch.setattr(bypass, "services", lambda db, tid: ["openai"])   # the tenant has an OpenAI model connection
    tools = {t["key"]: t for t in shadow_view(db, 1, 30, now=NOW)["tools"]}
    assert tools["chatgpt"]["gate"]["pc_blocked"] == 1 and tools["chatgpt"]["gate"]["gateway"]
    assert tools["copilot"]["gate"]["network_only"] and not tools["chatgpt"]["gate"]["network_only"]
    assert tools["poe"]["new"] and tools["poe"]["category"] == "chat"


def test_the_window_leaves_older_use_out(db):
    _estate(db)
    assert not _rows(shadow_view(db, 1, 2, now=NOW), key="poe")


def test_on_the_caiva_server_only_a_browser_counts(db, monkeypatch):
    pc = _estate(db)
    from grc.ai_gateway.customer import bypass
    monkeypatch.setattr(bypass, "server_hosts", lambda db, tid: {pc.id})
    v = shadow_view(db, 1, 30, now=NOW)
    assert _rows(v, key="chatgpt", where="browser_site")                   # a person browsing on the server
    assert "python" not in _rows(v, key="chatgpt", where="desktop_app")[0]["via"]   # the server's own API calls


def test_people_on_connector_rows_need_the_per_person_permission(db):
    _estate(db)
    v = shadow_view(db, 1, 30, now=NOW, connector_people=False)
    assert _rows(v, key="deepseek")[0]["user"] is None and _rows(v, key="copilot")[0]["user"] is None
    assert _rows(v, key="chatgpt", where="browser_site")[0]["user"] == "alice"     # PC users: as on the PCs view


def test_service_accounts_are_not_counted_as_people():
    from grc.modules.ai_inventory.shadow import _Rows
    rows = _Rows()
    for u in ("S-1-5-18", "NT AUTHORITY\\SYSTEM", "systemd-coredump", "systemd+", "PC01$", "999", "ollama", "alice"):
        rows.add("ollama", "desktop_app", 1, u, NOW, NOW, "agent")
    assert sorted(r["user"] or "" for r in rows.by.values()) == ["", "alice"]


def test_connector_use_on_the_day_of_the_rejection_breaks_the_rule(db, monkeypatch):
    _estate(db)                                                                  # proxy: deepseek used today (day only)
    import grc.modules.ai_inventory.approval as appr

    class _Clock(datetime):
        @classmethod
        def utcnow(cls):
            return NOW                                                           # rejected at noon, same day
    monkeypatch.setattr(appr, "datetime", _Clock)
    set_approval(db, 1, None, "deepseek", "rejected", "no")
    assert [r["status"] for r in _rows(shadow_view(db, 1, 30, now=NOW), key="deepseek", where="connector")] == ["rule_broken"]


def test_a_tool_links_to_its_observability_sessions_only_when_there_are_some(db):
    _estate(db)
    db.add(AiObsSource(tenant_id=1, fingerprint="f1", service_name="deepseek-cli", catalogue_key="deepseek"))
    db.commit()
    tools = {t["key"]: t for t in shadow_view(db, 1, 30, now=NOW)["tools"]}
    assert tools["deepseek"]["sessions"] is True and tools["poe"]["sessions"] is False


def test_netflow_from_a_device_not_in_the_inventory_is_one_row_per_tool(db, monkeypatch):
    """Ported from the ai-gov-gaps branch: unmanaged devices talking to AI services show, without a PC."""
    from grc.modules.netflow import ai_dest as AD
    pc = _estate(db)
    db.add(NetFlowSeen(id=1, tenant_id=1, src_ip="10.9.9.9", dst_ip="1.2.3.4", last_seen=datetime.utcnow(), bytes=10))
    db.commit()
    seen = NOW.isoformat() + "Z"
    monkeypatch.setattr(AD, "ai_traffic", lambda db, tids, hours, resolver=None: [
        {"key": "deepseek", "src_ip": "10.9.9.9", "asset": None, "first_seen": seen, "last_seen": seen},
        {"key": "deepseek", "src_ip": "10.9.9.8", "asset": None, "first_seen": seen, "last_seen": seen},
        {"key": "poe", "src_ip": "10.0.0.5", "asset": {"id": pc.id, "name": "fin-pc"}, "first_seen": seen, "last_seen": seen}])
    v = shadow_view(db, 1, 30, now=NOW)
    r = _rows(v, key="deepseek", where="connector", host_id=None)
    assert len(r) == 1 and sorted(r[0]["via"]) == ["NetFlow: 10.9.9.8 (not in the inventory)", "NetFlow: 10.9.9.9 (not in the inventory)"]
    assert not any("NetFlow" in x for row in _rows(v, key="poe") for x in row["via"])   # inventory devices come via their items
    assert v["setup"]["netflow"] is True


def test_setup_says_which_sources_are_connected(db):
    """Ported from the ai-gov-gaps branch (setup), plus the network watch and browser history."""
    _estate(db)
    s = shadow_view(db, 1, 30, now=NOW)["setup"]
    assert s["network_watch"] is True and s["browser_history"] is False and s["netflow"] is False
    assert s["proxy"] is True and s["identity"] is True             # their rows are still kept


def test_rows_of_a_deleted_pc_are_not_shown(db):
    _estate(db)
    db.add(AiKeySighting(tenant_id=1, host_asset_id=4242, provider="groq", fp="g" * 32, hint="wxyz", kind="file",
                         where="x", os_user="alice", origin="agent", first_seen=NOW, last_seen=NOW))
    db.commit()
    assert not [r for r in shadow_view(db, 1, 30, now=NOW)["rows"] if r["host_id"] == 4242]


def test_a_rejected_site_blocked_in_the_browsers_shows_rejected_with_its_block_result(db):
    """One list: the AI approval is the status; the browser block (software enforcement) is its enforcement tag."""
    from sqlalchemy import text
    pc = _estate(db)
    assert all(t["blocks"] == {} for t in shadow_view(db, 1, 30, now=NOW)["tools"])     # no enforcement table: no tags
    db.execute(text("CREATE TABLE grc_software_blocks (id INTEGER PRIMARY KEY, tenant_id INTEGER, asset_id INTEGER, "
                    "target_key VARCHAR(300), state VARCHAR(24), detail VARCHAR(500))"))
    db.execute(text("INSERT INTO grc_software_blocks (tenant_id, asset_id, target_key, state, detail) VALUES "
                    "(1, :pc, 'web:chatgpt.com', 'blocked', 'Blocked in Chrome, Edge.'), "
                    "(1, 77, 'web:chatgpt.com', 'needs_admin', NULL), (1, 78, 'web:example.org', 'blocked', NULL), "
                    "(2, :pc, 'web:poe.com', 'blocked', NULL)"), {"pc": pc.id})
    db.commit()
    set_approval(db, 1, None, "chatgpt", "rejected", "not allowed at the bank")             # after every use
    v = shadow_view(db, 1, 30, now=NOW)
    chat = _rows(v, key="chatgpt")
    assert [(r["where"], r["status"], r["block"]["state"]) for r in chat] == [("browser_site", "rejected", "blocked")]
    assert chat[0]["approval"]["reason"] == "not allowed at the bank"
    tool = next(t for t in v["tools"] if t["key"] == "chatgpt")
    assert tool["status"] == "rejected" and tool["blocks"] == {"blocked": 1, "needs_admin": 1}   # every PC it covers
    assert _rows(v, key="poe")[0]["block"] is None                                             # another tenant's result
    set_approval(db, 1, None, "chatgpt", "unreviewed")                                         # allowed again
    assert [r["status"] for r in _rows(shadow_view(db, 1, 30, now=NOW), key="chatgpt")] == ["unreviewed", "unreviewed"]
