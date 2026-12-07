"""Owner rule 2026-12-07: no-login software is read by the host's own agent; only databases keep their own agent."""
from datetime import datetime, timedelta
from types import SimpleNamespace as NS

from grc.services.software_track import FACTS, ISSUED, host_agent_requests, host_facts, host_reads, store_host_facts


def test_only_databases_need_their_own_login():
    assert host_reads("Microsoft Edge") == "edge"
    assert host_reads("nginx") == "nginx"                       # web servers: config files, no login
    assert host_reads("PostgreSQL 16") is None                  # databases keep their own agent / login
    assert host_reads("Windows 11 Pro") is None                 # the OS is the host itself


def test_host_agent_reads_untracked_hourly_and_tracked_children():
    now = datetime(2026, 12, 7, 12, 0)
    agent = NS(id=62)
    host = NS(platform_properties={}, detected_software_json=[
        {"name": "Microsoft Edge", "version": "131"}, {"name": "Microsoft Edge", "version": "131", "scope": "user"},
        {"name": "PostgreSQL 16", "version": "16.2"}, {"name": "Google Chrome", "version": "130", "promoted_asset_id": 7}])
    chrome = NS(id=7, name="Google Chrome @ PC", platform_properties={})   # tracked without the host agent before
    reqs = host_agent_requests(agent, host, [chrome], now)
    assert [(r["asset_id"], r["software_key"]) for r in reqs] == [(7, "chrome"), (0, "edge")]   # one Edge read, no DB
    assert chrome.platform_properties["agent_software_scan"]["agent_id"] == 62                    # the host agent took it over
    assert host_agent_requests(agent, host, [chrome], now + timedelta(minutes=5)) == []           # stamped: not every poll
    assert len(host_agent_requests(agent, host, [chrome], now + timedelta(minutes=11))) == 1      # Chrome still waiting: retried
    later = now + timedelta(hours=2)
    assert {r["software_key"] for r in host_agent_requests(agent, host, [chrome], later)} == {"chrome", "edge"}


def test_an_agent_that_reads_itself_gets_only_just_tracked_software_on_the_poll():
    now = datetime(2026, 12, 7, 12, 0)
    agent = NS(id=62)
    host = NS(platform_properties={}, detected_software_json=[
        {"name": "Microsoft Edge", "version": "131"}, {"name": "PostgreSQL 16"}, {"name": "Google Chrome", "promoted_asset_id": 7}])
    chrome = NS(id=7, name="Google Chrome @ PC", platform_properties={"agent_software_scan": {
        "status": "waiting", "agent_id": 62, "software_key": "chrome", "name": "Google Chrome"}})
    assert [r["asset_id"] for r in host_agent_requests(agent, host, [chrome], now, mode="waiting")] == [7]  # no Edge: it self-reads that
    # the hourly self-read: everything readable, never throttled by the poll's stamps, still no database
    for _ in range(2):
        reqs = host_agent_requests(agent, host, [chrome], now + timedelta(minutes=1), mode="self")
        assert [(r["asset_id"], r["software_key"]) for r in reqs] == [(7, "chrome"), (0, "edge")]
    chrome.platform_properties["agent_software_scan"]["status"] = "landed"
    assert host_agent_requests(agent, host, [chrome], now + timedelta(hours=3), mode="waiting") == []


def test_app_specs_endpoint_sends_recipes_and_names_what_needs_a_login(monkeypatch):
    from grc.routers import agents_router as ar
    agent = NS(id=62, asset_id=5, tenant_id=1, agent_version="1.3.5")
    host = NS(id=5, tenant_id=1, platform_properties={}, detected_software_json=[
        {"name": "Microsoft Edge", "version": "131"}, {"name": "PostgreSQL 16"}])

    class Q:
        def filter(self, *a): return self
        def all(self): return []

    class DB:
        def get(self, _m, i): return host if i == 5 else None
        def query(self, *_a): return Q()
        def commit(self): pass

    monkeypatch.setattr(ar, "_agent_by_api_token", lambda db, auth: agent)
    out = ar.agent_app_specs("Bearer x", DB())
    assert [(r["asset_id"], r["library_key"], r["level"]) for r in out["software"]] == [(0, "edge", "app")]
    assert out["software"][0]["spec"]["win"]["display"]                    # the recipe the agent runs
    assert out["needs_login"] == ["PostgreSQL 16"]
    assert ar._software_requests(DB(), agent) == []                       # 1.3.5 polls carry only just-tracked software
    assert len(ar._software_requests(DB(), NS(**{**vars(agent), "agent_version": "1.3.4"}))) == 0   # stamped by the self-read


def test_untracked_read_is_kept_hidden_on_the_host():
    host = NS(platform_properties={"cpu": {}})
    store_host_facts(host, "edge", {"product": "Microsoft Edge", "version": "131", "properties": {"extensions": []}, "junk": 1})
    f = host_facts(host, "edge")
    assert f["version"] == "131" and f["software_key"] == "edge" and "junk" not in f
    assert set(host.platform_properties) == {"cpu", FACTS}
    assert ISSUED.endswith("_at")       # volatile section: the history never journals the stamps


def test_untracked_software_lists_reads_and_databases_but_not_tracked_ones():
    from grc.services.software_track import untracked_software
    host = NS(detected_software_json=[
        {"name": "Microsoft Edge", "version": "131"}, {"name": "Google Chrome", "version": "130", "promoted_asset_id": 7},
        {"name": "PostgreSQL 16", "version": "16.2"}, {"name": "7-Zip 23.01", "version": "23.01"}],
        platform_properties={FACTS: {
            "edge": {"product": "Microsoft Edge", "version": "131.0", "edition": "Microsoft Corporation", "config_paths": ["C:\Edge"],
                     "properties": {"extensions": {"data": []}}, "read_at": "2026-12-07T10:00:00"},
            "chrome": {"product": "Google Chrome", "version": "130", "properties": {}}}})
    rows = {r["name"]: r for r in untracked_software(host)}
    assert list(rows) == ["Microsoft Edge", "PostgreSQL 16", "7-Zip 23.01"]   # read first, then databases, then the rest
    assert rows["7-Zip 23.01"]["read_by"] is None                             # Chrome is an asset: not listed
    assert rows["Microsoft Edge"]["publisher"] == "Microsoft Corporation" and rows["Microsoft Edge"]["install_path"] == "C:\Edge"
    assert rows["PostgreSQL 16"]["needs_login"] is True


def test_untracked_software_page_has_the_tracked_profile_shape():
    from grc.routers.assets_router import get_software_read
    from unittest.mock import patch
    host = NS(id=5, name="PC", host_name="PC", ip_address="10.0.0.5", os_version="Windows 11", os_family="windows",
              detected_software_json=[{"name": "Microsoft Edge", "version": "131", "software_key": "edge"}],
              platform_properties={FACTS: {"edge": {"product": "Microsoft Edge", "version": "131.0.1", "properties": {
                  "summary": {"status": "discovered", "data": {"publisher": "Microsoft Corporation"}}}}}})
    with patch("grc.routers.assets_router._tenant_asset_or_404", return_value=host):
        out = get_software_read(5, "edge", db=None, current_user=None)
    p = out["profile"]
    assert p["asset_id"] == 0 and p["kind"] == "browser" and p["version"] == "131.0.1" and p["publisher"] == "Microsoft Corporation"
    assert p["version_from"] == "PC's CAIVA agent" and "summary" in out["pp"]


def test_library_lists_only_login_products_as_their_own_agents():
    from grc.routers.software_agents_router import LIB, _read_by
    by = {k: _read_by(e) for k, e in LIB.items()}
    assert by["windows"] == by["postgresql"] == by["oracle"] == by["sharepoint"] == "own"     # OS, databases, SharePoint admin
    assert by["chrome"] == by["nginx"] == by["safari"] == by["websphere"] == "host"            # no login, built or not
