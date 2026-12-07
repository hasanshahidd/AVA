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


def test_untracked_read_is_kept_hidden_on_the_host():
    host = NS(platform_properties={"cpu": {}})
    store_host_facts(host, "edge", {"product": "Microsoft Edge", "version": "131", "properties": {"extensions": []}, "junk": 1})
    f = host_facts(host, "edge")
    assert f["version"] == "131" and f["software_key"] == "edge" and "junk" not in f
    assert set(host.platform_properties) == {"cpu", FACTS}
    assert ISSUED.endswith("_at")       # volatile section: the history never journals the stamps
