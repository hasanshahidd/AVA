"""AI ingest (F5): items on the host, allow-list, merge and per-source removal, tags, tracked children."""
import json
from datetime import datetime, timedelta

import pytest

from grc.models import ITAsset
from grc.modules.ai_inventory.service import MAX_ITEMS, ingest_ai_items
from tests.ai_inventory_db import host, make_db, stub_pentest

T0 = datetime(2026, 12, 7, 10, 0, 0)


@pytest.fixture()
def db(monkeypatch):
    stub_pentest(monkeypatch)
    s = make_db()
    yield s
    s.close()


def _items(a):
    return {i["key"]: i for i in a.platform_properties["ai_items"]}


def _run(db, a, items, source="agent", n=0, **kw):
    return ingest_ai_items(db, a, items, source, now=T0 + timedelta(hours=n), **kw)


OLLAMA = {"key": "ollama", "name": "Ollama", "version": "0.5.7", "running": True,
          "listen": [{"port": 11434, "bind": "0.0.0.0"}],
          "models": [{"name": "llama3:8b", "size_bytes": 4661224676, "sha256": None}],
          "evidence": ["path:C:\\Users\\bob\\AppData\\Local\\Programs\\Ollama\\ollama.exe"], "source": "agent"}


def test_host_without_ai_is_left_untouched(db):
    a = host(db, detected_software_json=[{"name": "Google Chrome", "version": "120"}])
    assert _run(db, a, None) == {"created": 0, "updated": 0, "removed": 0, "ids": [], "findings_due": False}
    assert "ai_items" not in (a.platform_properties or {})


def test_derived_item_from_installed_software_and_ai_badge(db):
    sw = [{"name": "Ollama version 0.5.7", "version": "0.5.7", "software_key": "ollama", "promoted_asset_id": None,
           "benchmark_available": False}, {"name": "Google Chrome", "version": "120"}]
    a = host(db, detected_software_json=sw)
    out = _run(db, a, None)
    assert out["created"] == 1 and out["ids"] == [f"{a.id}:ollama"]
    it = _items(a)["ollama"]
    assert set(it["sources"]) == {"inventory"} and it["status"] == "present" and it["version"] == "0.5.7"
    tagged = a.detected_software_json
    assert tagged[0]["ai_key"] == "ollama" and tagged[0]["ai_category"] == "local_model_server"
    assert tagged[0]["benchmark_available"] is False and "promoted_asset_id" in tagged[0]   # nothing dropped
    assert "ai_key" not in tagged[1]
    assert a.platform_properties["ai_rollup"]["riskiest_key"] == "ollama"


def test_agent_software_row_gets_the_catalogue_key_so_track_as_asset_finds_it(db):
    from grc.services.software_setup import find_entry
    a = host(db, detected_software_json=[{"name": "Ollama version 0.5.7", "version": "0.5.7", "publisher": "Ollama"},
                                         {"name": "LM Studio", "software_key": "lm-studio"}])
    _run(db, a, None)
    inv = a.detected_software_json
    assert inv[0]["software_key"] == "ollama" and inv[0]["publisher"] == "Ollama"
    assert inv[1]["software_key"] == "lm-studio" and inv[1]["ai_key"] == "lmstudio"   # an existing key is never changed
    assert find_entry(inv, "ollama") is inv[0]


def test_allow_list_drops_secrets_paths_and_unknown_products(db):
    a = host(db)
    item = {**OLLAMA, "user": "alice", "prompt": "my secret prompt", "api_key": "sk-123",
            "models": [{"name": "C:\\Users\\bob\\models\\mistral.gguf", "size_bytes": 7, "root_label": "/home/bob/x"}],
            "mcp_servers": [{"name": "fs", "command": "npx", "env": {"TOKEN": "sk-xyz"},
                             "args": ["-y", "@modelcontextprotocol/server-filesystem", "/Users/bob/private"]}]}
    _run(db, a, [item, {"key": "not-a-product", "name": "x"}, "garbage"])
    dump = json.dumps(a.platform_properties)
    for leaked in ("secret prompt", "sk-123", "sk-xyz", "bob", "private", "evidence", "api_key"):
        assert leaked not in dump, leaked
    it = _items(a)["ollama"]
    assert it["users"] == ["alice"] and "user" not in it
    assert it["models"] == [{"name": "mistral.gguf", "size_bytes": 7, "root_label": "x"}]
    assert it["mcp_servers"] == [{"name": "fs", "command": "npx @modelcontextprotocol/server-filesystem"}]
    assert len(a.platform_properties["ai_items"]) == 1


def test_collector_and_derived_merge_into_one_item_collector_wins(db):
    a = host(db, detected_software_json=[{"name": "Ollama", "version": "0.4.0"}])
    _run(db, a, [OLLAMA])
    (it,) = a.platform_properties["ai_items"]
    assert set(it["sources"]) == {"agent", "inventory"}
    assert it["version"] == "0.5.7" and it["exposed"] is True and it["running"] is True
    assert it["models"] == [{"name": "llama3:8b", "size_bytes": 4661224676, "root_label": None}]


def test_one_item_per_key_users_merged_per_source(db):
    a = host(db, detected_software_json=[{"name": "Cursor (User)", "version": "0.42"}])
    _run(db, a, [{"key": "cursor", "user": "alice", "running": True}, {"key": "cursor", "user": "Bob"},
                 {"key": "cursor", "user": "ALICE"}])
    (it,) = a.platform_properties["ai_items"]
    assert it["key"] == "cursor" and set(it["sources"]) == {"agent", "inventory"}
    assert it["users"] == ["alice", "Bob"]
    _run(db, a, [{"key": "cursor", "users": ["carol"]}], source="netflow", n=1)
    assert _items(a)["cursor"]["users"] == ["alice", "Bob", "carol"]
    _run(db, a, [{"key": "cursor", "user": "alice"}], n=2)          # the agent no longer sees Bob
    assert _items(a)["cursor"]["users"] == ["alice", "carol"]
    _run(db, a, [{"key": "cursor", "users": [f"u{i:03d}" for i in range(80)]}], n=3)
    assert len(_items(a)["cursor"]["users"]) == 50


def test_removal_is_per_source_after_three_misses_and_never_deletes(db):
    a = host(db, detected_software_json=[{"name": "Ollama", "version": "0.5.7"}])
    _run(db, a, [OLLAMA])
    for n in (1, 2):
        _run(db, a, [], n=n)
        assert _items(a)["ollama"]["sources"]["agent"]["last_missed_count"] == n
    _run(db, a, None, n=3)                                   # not a collection: no miss counted
    assert _items(a)["ollama"]["sources"]["agent"]["last_missed_count"] == 2
    _run(db, a, [], n=4)
    it = _items(a)["ollama"]
    assert set(it["sources"]) == {"inventory"} and it["status"] == "present"   # still installed
    a.detected_software_json = []
    db.commit()
    for n in (5, 6, 7):
        out = _run(db, a, [], n=n)
    it = _items(a)["ollama"]
    assert out["removed"] == 1 and it["status"] == "removed" and it["removed_at"] and it["sources"] == {}
    assert it["factor_scores"] == {} and a.platform_properties["ai_rollup"]["riskiest_key"] is None
    _run(db, a, [OLLAMA], n=8)                               # re-sighting brings it back
    it = _items(a)["ollama"]
    assert it["status"] == "present" and it["removed_at"] is None and it["sources"]["agent"]["last_missed_count"] == 0


def test_probe_sighting_is_network_exposure(db):
    a = host(db)
    _run(db, a, [{"key": "ollama", "listen": [{"port": 11434}]}], source="probe")
    it = _items(a)["ollama"]
    assert it["listen"] == [{"port": 11434, "bind": "network"}] and it["exposed"] is True


def test_gpu_and_cloud_extras(db):
    a = host(db)
    _run(db, a, [{"key": "chatgpt", "bytes": 12345, "last_seen": "2026-12-07T09:00:00Z", "confidence": "likely",
                  "repo_path": "/etc/passwd"}], source="netflow",
         gpu=[{"model": "NVIDIA RTX 4090", "vram_mb": 24564, "ai_processes": ["ollama"]}])
    items = _items(a)
    c = items["chatgpt"]
    assert (c["bytes"], c["last_seen"], c["confidence"]) == (12345, "2026-12-07T09:00:00Z", "likely")
    assert "repo_path" not in c                               # absolute path refused
    g = items["gpu"]
    assert g["gpus"] == [{"model": "NVIDIA RTX 4090", "vram_mb": 24564, "ai_processes": ["ollama"]}]


def test_unknown_source_is_refused(db):
    with pytest.raises(ValueError):
        _run(db, host(db), [], source="bogus")


def test_host_cap(db, monkeypatch):
    from grc.modules.ai_inventory import service
    monkeypatch.setattr(service, "MAX_ITEMS", 3)
    a = host(db)
    _run(db, a, [{"key": k} for k in ("py-torch", "py-openai", "py-mcp", "py-cohere", "py-litellm")])
    assert len(a.platform_properties["ai_items"]) == 3
    assert MAX_ITEMS == 200


def test_tracked_child_gets_its_item_and_no_child_is_created(db):
    a = host(db)
    child = ITAsset(tenant_id=1, name="Ollama @ ws01", asset_type="application", parent_asset_id=a.id,
                    os_normalized="ollama")
    db.add(child)
    db.commit()
    a.detected_software_json = [{"name": "Ollama", "version": "0.5.7", "software_key": "ollama",
                                 "promoted_asset_id": child.id}]
    db.commit()
    before = db.query(ITAsset).count()
    _run(db, a, [OLLAMA, {"key": "cursor", "user": "alice"}])
    assert db.query(ITAsset).count() == before
    blk = child.platform_properties["ai"]
    assert blk["key"] == "ollama" and blk["host_asset_id"] == a.id and blk["exposed"] is True
    assert blk["factor_scores"]["exposure"] == 1.0
    assert a.detected_software_json[0]["promoted_asset_id"] == child.id


def test_api_rows_filters_counts_and_item_lookup(db, monkeypatch):
    from grc.modules.ai_inventory import router as r
    monkeypatch.setattr(r, "get_user_primary_tenant", lambda u, d: 1)
    a, b = host(db), host(db, name="ws02", host_name="ws02")
    _run(db, a, [OLLAMA, {"key": "cursor", "user": "alice"}])
    _run(db, b, [{"key": "cursor", "user": "bob"}])
    args = dict(q=None, category=None, approval=None, running=None, exposed=None, host_asset_id=None,
                status="present", page=1, limit=50, sort="-risk", db=db, user=None)
    out = r.list_items(**args)
    assert out["total"] == 3 and out["rows"][0]["key"] == "ollama"          # riskiest first
    assert out["counts"]["exposed"] == 1 and out["counts"]["by_category"] == {"local_model_server": 1, "coding_tool": 2}
    assert out["counts"]["by_approval"] == {"unreviewed": 3} and out["counts"]["hosts"] == 2
    assert r.list_items(**{**args, "category": "coding_tool"})["total"] == 2
    assert r.list_items(**{**args, "q": "bob"})["rows"][0]["host_asset_id"] == b.id
    assert r.list_items(**{**args, "exposed": True, "limit": 1})["rows"][0]["id"] == f"{a.id}:ollama"
    row = r.get_item(f"{a.id}:cursor", db=db, user=None)
    assert row["users"] == ["alice"] and row["approval"] == {"status": "unreviewed", "conditions": None}
    assert row["tracked_asset_id"] is None and row["approval_detail"]["status"] == "unreviewed"
    assert len(r.by_host(a.id, db=db, user=None)["rows"]) == 2
    assert all(x["software_key"] is None for x in out["rows"])                # agent items, no software entry


def test_api_rows_carry_the_software_entry_key(db, monkeypatch):
    from grc.modules.ai_inventory import router as r
    monkeypatch.setattr(r, "get_user_primary_tenant", lambda u, d: 1)
    a = host(db, detected_software_json=[{"name": "Cursor", "version": "0.45"},                  # raw agent row
                                         {"name": "Ollama", "version": "0.5.7", "software_key": "ollama-app"}])
    _run(db, a, [{"key": "chatgpt", "user": "alice"}], source="netflow")                         # network-only item
    rows = {x["key"]: x for x in r.by_host(a.id, db=db, user=None)["rows"]}
    assert rows["cursor"]["software_key"] == "cursor"          # tagged keyless row got the catalogue key
    assert rows["ollama"]["software_key"] == "ollama-app"      # an entry's own key is kept and returned
    assert rows["chatgpt"]["software_key"] is None
    assert {x["key"]: x["software_key"] for x in r.list_items(
        q=None, category=None, approval=None, running=None, exposed=None, host_asset_id=None, status="present",
        page=1, limit=50, sort="-risk", db=db, user=None)["rows"]} == {"cursor": "cursor", "ollama": "ollama-app",
                                                                        "chatgpt": None}


def test_tenant_switch_defaults_on(db):
    from grc.models import Tenant
    from grc.modules.ai_inventory.service import ai_discovery_enabled
    assert ai_discovery_enabled(db, 1) is True                        # no tenant row: on
    db.add(Tenant(id=1, name="Bank", slug="bank", settings={}))
    db.commit()
    assert ai_discovery_enabled(db, 1) is True
    db.get(Tenant, 1).settings = {"ai_discovery_enabled": False}
    db.commit()
    assert ai_discovery_enabled(db, 1) is False


def test_same_model_from_two_endpoints_is_one_row_with_its_size():
    from grc.modules.ai_inventory.service import clean_item
    # live WSL run: /api/tags gives the size, /v1/models repeats the name without one
    it = clean_item({"key": "ollama", "models": [{"name": "qwen2:0.5b", "size_bytes": None},
                                                {"name": "qwen2:0.5b", "size_bytes": 352164041},
                                                {"name": "llama3:8b"}]}, "agentless")
    assert it["models"] == [{"name": "qwen2:0.5b", "size_bytes": 352164041, "root_label": None},
                            {"name": "llama3:8b", "size_bytes": None, "root_label": None}]


@pytest.mark.parametrize("command,args,expected", [
    ("npx", ["-y", "@modelcontextprotocol/server-filesystem", "/home/a"], "npx @modelcontextprotocol/server-filesystem"),
    ("python", ["--api-key", "live-123"], "python"),                 # value of a secret-named flag
    ("node", ["sk-abcdef123", "srv"], "node srv"),                   # token-shaped argument
    (r"C:\Program Files\nodejs\npx.cmd", ["mcp-server-git"], "npx.cmd mcp-server-git"),
    ("uvx mcp-server-fetch", None, "uvx mcp-server-fetch"),
    ("/usr/bin/docker", ["run", "-e", "TOKEN=x", "ghcr.io/x/y"], "docker run"),
])
def test_mcp_command_keeps_no_secret_and_whole_windows_paths(command, args, expected):
    from grc.modules.ai_inventory.service import _mcp_command
    assert _mcp_command(command, args) == expected


def test_ai_browser_extensions_from_the_host_agents_browser_reads(db):
    # shape written by software_track.store_host_facts (host agent, no-login browser read)
    facts = {"chrome": {"product": "Google Chrome", "properties": {"extensions": {"data": [
                {"id": "abc", "name": "ChatGPT for Google", "version": "3.1", "user": "alice", "profile": "Default"},
                {"id": "def", "name": "uBlock Origin", "version": "1.5", "user": "alice", "profile": "Default"}]}}},
             "edge": {"properties": {"extensions": {"data": [
                {"id": "ghi", "name": "Claude", "version": "1.0", "user": "bob", "profile": "Profile 1"}]}}},
             "firefox": {"properties": {"extensions": None}}}
    a = host(db, detected_software_json=[{"name": "Google Chrome", "version": "120"}],
             platform_properties={"software_facts": facts})
    out = _run(db, a, None)
    assert out["ids"] == [f"{a.id}:browser-ai-assistant"]
    it = _items(a)["browser-ai-assistant"]
    assert it["category"] == "browser_extension" and sorted(it["users"]) == ["alice", "bob"]
    assert set(it["sources"]) == {"inventory"} and "uBlock" not in json.dumps(a.platform_properties["ai_items"])
    # no installed-software list at all: extensions alone still count
    b = host(db, name="ws02", host_name="ws02", ip_address="10.0.0.6", platform_properties={"software_facts": facts})
    assert _run(db, b, None)["ids"] == [f"{b.id}:browser-ai-assistant"]


def test_ai_item_for_finds_the_item_behind_an_installed_program(db):
    from grc.modules.ai_inventory.service import ai_item_for
    a = host(db, detected_software_json=[{"name": "Ollama", "version": "0.4.0"}, {"name": "7-Zip", "version": "23"}])
    _run(db, a, None)
    sw = {s["name"]: s for s in a.detected_software_json}
    it = ai_item_for(a, sw["Ollama"]["software_key"])
    assert it["key"] == "ollama" and it["row_id"] == f"{a.id}:ollama"
    assert ai_item_for(a, "ollama")["key"] == "ollama"          # a catalogue key works too
    assert ai_item_for(a, sw["7-Zip"].get("software_key")) is None and ai_item_for(a, None) is None
