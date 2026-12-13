"""F13 Shadow AI from the network (plan §8.12): domain -> address map, NetFlowSeen matching, the daily netflow
ingest onto devices, and the SaaS-only finding rule. No real DNS: every test injects a resolver."""
from datetime import datetime, timedelta

import pytest

from grc.models import ITAsset, NetFlowSeen, Tenant, Vulnerability
from grc.modules.ai_inventory.approval import set_approval
from grc.modules.ai_inventory.models import AiSaasUsage
from grc.modules.netflow import ai_dest
from grc.modules.netflow.ai_sync import sync_ai_items
from tests.ai_inventory_db import collect, host, make_db, stub_pentest

T0 = datetime(2026, 12, 7, 10, 0, 0)
OPENAI_IP, CLAUDE_IP, SHARED_IP = "104.18.33.45", "160.79.104.10", "172.64.1.1"
DNS = {"openai.com": [OPENAI_IP], "api.openai.com": [OPENAI_IP, "2606:4700::6812:1"], "chatgpt.com": [OPENAI_IP],
       "claude.ai": [CLAUDE_IP], "perplexity.ai": [SHARED_IP], "mistral.ai": [SHARED_IP],       # one CDN address, two services
       "deepseek.com": ["0.0.0.0"], "gemini.google.com": ["10.9.9.9"]}                        # DNS-filter sinkholes


def resolver(name):
    return DNS.get(name, [])


@pytest.fixture(autouse=True)
def _fresh_cache():
    ai_dest.clear_cache()
    yield
    ai_dest.clear_cache()


@pytest.fixture()
def db(monkeypatch):
    stub_pentest(monkeypatch)
    s = make_db()
    ITAsset.__table__.metadata.create_all(s.get_bind(), tables=[NetFlowSeen.__table__, AiSaasUsage.__table__])
    yield s
    s.close()


_ids = iter(range(1, 10_000))


def seen(db, src, dst, b=1000, last=T0, first=None, tid=1):
    db.add(NetFlowSeen(id=next(_ids), tenant_id=tid, src_ip=src, dst_ip=dst, first_seen=first or last - timedelta(days=2),
                       last_seen=last, bytes=b))
    db.commit()


def test_resolve_map_keeps_only_unambiguous_public_addresses():
    m = ai_dest.resolve_map(resolver)
    assert m[OPENAI_IP] == "chatgpt" and m["2606:4700::6812:1"] == "chatgpt" and m[CLAUDE_IP] == "claude"
    assert SHARED_IP not in m                     # perplexity and mistral share it: says nothing
    assert "0.0.0.0" not in m and "10.9.9.9" not in m


def test_resolve_map_is_cached_but_an_empty_answer_is_not():
    calls = []
    ai_dest.resolve_map(lambda n: calls.append(n) or [], now=0)
    assert calls and ai_dest.resolve_map(resolver, now=1)          # empty first answer was not cached
    calls.clear()
    assert ai_dest.resolve_map(lambda n: calls.append(n) or [], now=100)[OPENAI_IP] == "chatgpt"
    assert calls == []                                              # served from the cache
    assert ai_dest.resolve_map(lambda n: [], now=1 + ai_dest.CACHE_SECONDS + 1) == {}   # expired + DNS down: no guess
    assert ai_dest.resolve_map(lambda n: [], now=2)[CLAUDE_IP] == "claude"             # the good map was kept


def test_look_alike_addresses_do_not_match(db):
    """evilopenai.com resolves to its own address: not in the map, so its traffic is never AI traffic."""
    DNS["evilopenai.com"] = ["198.51.100.7"]
    try:
        host(db, ip_address="10.0.0.5")
        seen(db, "10.0.0.5", "198.51.100.7")
        assert ai_dest.ai_traffic(db, [1], 24, resolver=resolver, now=T0) == []
    finally:
        DNS.pop("evilopenai.com")


def test_ai_traffic_reads_netflow_seen_per_device_and_service(db):
    a = host(db, ip_address="10.0.0.5")
    seen(db, "10.0.0.5", OPENAI_IP, 5000, last=T0 - timedelta(hours=1))
    seen(db, "10.0.0.5", "2606:4700::6812:1", 700, last=T0 - timedelta(hours=2))
    seen(db, "10.0.0.5", CLAUDE_IP, 300, last=T0 - timedelta(hours=30))        # outside a 24 h window
    seen(db, "10.0.0.77", CLAUDE_IP, 900, last=T0)                              # not in the inventory
    seen(db, "10.0.0.5", "8.8.8.8", 99_999, last=T0)                            # not AI
    seen(db, "10.0.0.5", OPENAI_IP, 50, last=T0, tid=2)                         # another tenant
    rows = ai_dest.ai_traffic(db, [1], 24, resolver=resolver, now=T0)
    assert [(r["src_ip"], r["key"], r["bytes"]) for r in rows] == [("10.0.0.5", "chatgpt", 5700), ("10.0.0.77", "claude", 900)]
    r = rows[0]
    assert r["asset"] == {"id": a.id, "name": "ws01"} and r["confidence"] == "likely"
    assert r["destinations"] == ["104.18.33.45", "2606:4700::6812:1"] and r["last_seen"] == (T0 - timedelta(hours=1)).isoformat() + "Z"
    svc = ai_dest.services(rows)
    assert [(s["key"], len(s["devices"])) for s in svc] == [("chatgpt", 1), ("claude", 1)]


def _items(a):
    return {i["key"]: i for i in a.platform_properties["ai_items"]}


def test_daily_sync_puts_likely_items_on_devices_and_drops_them_after_three_quiet_days(db):
    a = host(db, ip_address="10.0.0.5")
    kid = ITAsset(tenant_id=1, name="chrome", ip_address="10.0.0.5", parent_asset_id=a.id, asset_type="application")
    db.add(kid)
    db.commit()
    seen(db, "10.0.0.5", OPENAI_IP, 5000, last=T0 - timedelta(hours=1))
    out = sync_ai_items(db, 1, resolver=resolver, now=T0)
    assert out["hosts"] == 1 and out["items"] == 1
    db.refresh(a)
    it = _items(a)["chatgpt"]
    assert it["sources"]["netflow"]["last_missed_count"] == 0 and it["confidence"] == "likely"
    assert it["bytes"] == 5000 and it["last_seen"] == (T0 - timedelta(hours=1)).isoformat() and it["status"] == "present"
    assert "ai_items" not in (kid.platform_properties or {})                    # the host carries it, not the child
    assert db.query(Vulnerability).count() == 0                                 # unreviewed SaaS: no finding
    seen(db, "10.0.0.5", "8.8.8.8", 10, last=T0 + timedelta(days=3))            # flow data keeps arriving, no AI
    for d in (1, 2, 3):
        db.query(NetFlowSeen).filter(NetFlowSeen.dst_ip == "8.8.8.8").update({"last_seen": T0 + timedelta(days=d)})
        db.commit()
        sync_ai_items(db, 1, resolver=resolver, now=T0 + timedelta(days=d))
    db.refresh(a)
    assert _items(a)["chatgpt"]["status"] == "removed"


def test_no_flow_data_or_switch_off_or_no_dns_is_not_a_collection(db):
    a = host(db, ip_address="10.0.0.5")
    seen(db, "10.0.0.5", OPENAI_IP, last=T0)
    sync_ai_items(db, 1, resolver=resolver, now=T0)
    assert sync_ai_items(db, 1, resolver=resolver, now=T0 + timedelta(days=5))["skipped"] == "no_flow_data"
    ai_dest.clear_cache()
    seen(db, "10.0.0.5", "8.8.8.8", last=T0 + timedelta(days=5))
    assert sync_ai_items(db, 1, resolver=lambda n: [], now=T0 + timedelta(days=5))["skipped"] == "ai_domains_unresolved"
    db.refresh(a)
    assert _items(a)["chatgpt"]["sources"]["netflow"]["last_missed_count"] == 0      # nothing counted missing
    db.add(Tenant(id=1, name="Bank", slug="bank", settings={"ai_discovery_enabled": False}))
    db.commit()
    assert sync_ai_items(db, 1, resolver=resolver, now=T0)["skipped"] == "ai_discovery_disabled"


def test_rejected_service_raises_a_netflow_finding_unreviewed_does_not(db):
    a = host(db, ip_address="10.0.0.5")
    seen(db, "10.0.0.5", CLAUDE_IP, last=T0)
    sync_ai_items(db, 1, resolver=resolver, now=T0)
    assert db.query(Vulnerability).count() == 0
    set_approval(db, 1, 7, "claude", "rejected", "not allowed")
    (v,) = db.query(Vulnerability).all()
    assert v.source == "netflow:ai" and v.severity == "medium" and v.title == "Rejected AI tool: Claude"
    set_approval(db, 1, 7, "claude", "approved")
    db.refresh(v)
    assert v.status == "auto_closed_fixed"


def test_traffic_to_an_installed_tool_keeps_the_host_finding(db):
    """ChatGPT installed (agent host) has an unreviewed finding; its traffic must not turn it SaaS-only."""
    a = host(db, ip_address="10.0.0.5", platform_properties={"agent": {"agent_id": 1}},
             detected_software_json=[{"name": "ChatGPT", "publisher": "OpenAI"}])
    collect(db, a, [], "agent", now=T0)
    before = {v.vuln_id: v.status for v in db.query(Vulnerability).all()}
    assert list(before.values()) == ["open"]
    seen(db, "10.0.0.5", OPENAI_IP, last=T0)
    sync_ai_items(db, 1, resolver=resolver, now=T0 + timedelta(hours=1))
    after = {v.vuln_id: (v.status, v.source) for v in db.query(Vulnerability).all()}
    assert after == {k: ("open", "agent:ai") for k in before}


def test_proxy_confirmation_upgrades_confidence(db):
    a = host(db, ip_address="10.0.0.5")
    seen(db, "10.0.0.5", OPENAI_IP, last=T0)
    db.add(AiSaasUsage(tenant_id=1, catalogue_key="chatgpt", source="proxy:zscaler", user_ref="p:x", day=T0.date(),
                       evidence={"assets": [a.id], "requests": 3}))
    db.commit()
    sync_ai_items(db, 1, resolver=resolver, now=T0)
    db.refresh(a)
    assert _items(a)["chatgpt"]["confidence"] == "confirmed"


def test_no_two_catalogue_items_claim_one_domain():
    from grc.modules.ai_inventory.catalogue import ENTRIES
    owner = {}
    for e in ENTRIES:
        for d in e["domains"]:
            assert owner.setdefault(d, e["key"]) == e["key"], f"{d}: {owner[d]} and {e['key']} (its addresses would be dropped)"
