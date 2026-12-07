"""Proxy-log ingest (plan §8.12 phase 2): CEF (Zscaler, Netskope) and Squid parsing, AI-only aggregation, the
receiver never storing an access line, and the proxy_sources flag."""
from datetime import datetime, timedelta

import pytest

from grc.models import ITAsset, NetEvent, NetMonSettings, Tenant
from grc.modules.ai_inventory.models import AiSaasUsage
from grc.modules.netflow import proxy_parse as pp
from tests.ai_inventory_db import make_db

ZSCALER = ("<134>Dec  7 10:00:00 nss CEF:0|Zscaler|NSSWeblog|5.0|Allowed|Allowed|3|act=Allowed app=HTTPS "
           "dhost=api.openai.com dst=104.18.33.45 src=10.0.0.5 suser=amy@bank.com spriv=Bank "
           "request=https://api.openai.com/v1/chat/completions?secret\\=1 requestMethod=POST in=1200 out=34000 "
           "cat=Generative AI rt=1765101600000 reason=Allowed msg=hello world")
NETSKOPE = ("CEF:0|Netskope|Netskope|1.0|page|page|0|src=10.0.0.6 suser=bob@bank.com dhost=claude.ai "
            "request=https://claude.ai/chat/abc in=10 end=Dec 07 2025 10:00:00")
SQUID = "1765101600.123    245 10.0.0.5 TCP_TUNNEL/200 3456 CONNECT gemini.google.com:443 cat HIER_DIRECT/142.250.1.1 -"
SQUID_NOAUTH = "1765101600.500     12 10.0.0.9 TCP_MISS/200 512 GET http://perplexity.ai/search?q=payroll - HIER_DIRECT/1.2.3.4 text/html"


def test_cef_zscaler_keeps_only_host_user_bytes_time():
    r = pp.parse_proxy_line(ZSCALER)
    assert r == {"vendor": "zscaler", "host": "api.openai.com", "user": "amy@bank.com", "src": "10.0.0.5",
                 "bytes": 35200, "ts": datetime(2025, 12, 7, 10, 0)}
    assert "completions" not in str(r) and "secret" not in str(r)


def test_cef_netskope_and_fallbacks():
    r = pp.parse_proxy_line(NETSKOPE)
    assert (r["vendor"], r["host"], r["user"], r["bytes"], r["ts"]) == ("netskope", "claude.ai", "bob@bank.com", 10,
                                                                         datetime(2025, 12, 7, 10, 0))
    no_dhost = pp.parse_proxy_line("CEF:0|Acme|SWG|1|x|y|1|request=https://chat.deepseek.com/a suser=- src=10.1.1.1")
    assert no_dhost["host"] == "chat.deepseek.com" and no_dhost["user"] is None and no_dhost["vendor"] == "cef"
    assert no_dhost["bytes"] is None and no_dhost["ts"] is None


def test_squid_native_access_log():
    r = pp.parse_proxy_line(SQUID)
    assert (r["vendor"], r["host"], r["user"], r["src"], r["bytes"]) == ("squid", "gemini.google.com", "cat", "10.0.0.5", 3456)
    r2 = pp.parse_proxy_line(SQUID_NOAUTH)
    assert r2["user"] is None and r2["host"] == "perplexity.ai" and "payroll" not in str(r2)


def test_not_access_lines_and_look_alikes():
    for line in ("%LINK-3-UPDOWN: Interface Gi1/0/3, changed state to down", "", None, "CEF:0|broken",
                 "1765101600.1 1 10.0.0.5 TCP_TUNNEL/200 1 CONNECT [2606:4700::1]:443 - HIER_NONE/- -"):
        assert pp.ai_hit(line) == (None, None)
    for host in ("evilopenai.com", "openai.com.evil.net", "intranet.bank.local"):
        rec, key = pp.ai_hit(f"CEF:0|Zscaler|NSSWeblog|5|a|b|1|dhost={host} suser=x")
        assert rec is not None and key is None, host                                     # access line, not AI: dropped
    assert pp.ai_hit(ZSCALER)[1] == "chatgpt" and pp.ai_hit(SQUID)[1] == "gemini"


def test_aggregator_sums_per_user_service_day_and_clamps_bad_clocks():
    agg = pp.ProxyAggregator()
    now = datetime(2025, 12, 7, 12, 0)
    for _ in range(3):
        agg.add("bank", 1, pp.parse_proxy_line(ZSCALER), "chatgpt", 5, now=now)
    agg.add("bank", 1, {**pp.parse_proxy_line(SQUID_NOAUTH), "ts": datetime(1999, 1, 1)}, "perplexity", None, now=now)
    rows = agg.drain()[("bank", 1)]
    assert agg.drain() == {}
    by = {r["key"]: r for r in rows}
    assert by["chatgpt"] == {"key": "chatgpt", "source": "proxy:zscaler", "user": "amy@bank.com", "day": now.date(),
                             "bytes": 105600, "hits": 3, "assets": [5]}
    assert by["perplexity"]["user"] == "ip:10.0.0.9" and by["perplexity"]["day"] == now.date()


def test_flush_writes_pseudonymised_aggregates_and_honours_the_switch():
    db = make_db()
    ITAsset.__table__.metadata.create_all(db.get_bind(), tables=[AiSaasUsage.__table__])
    agg = pp.ProxyAggregator()
    agg.add("bank", 1, pp.parse_proxy_line(ZSCALER), "chatgpt", 5)
    agg.add("bank", 2, pp.parse_proxy_line(ZSCALER), "chatgpt", 5)
    db.add(Tenant(id=2, name="Off", slug="off", settings={"ai_discovery_enabled": False}))
    db.commit()
    assert pp.flush(agg, lambda slug: _NoClose(db)) == 1
    (r,) = db.query(AiSaasUsage).all()
    assert r.tenant_id == 1 and r.user_ref.startswith("p:") and r.evidence == {"requests": 1, "assets": [5]}
    assert "amy" not in str(r.evidence) and r.bytes == 35200


class _NoClose:
    def __init__(self, db):
        self._db = db

    def close(self):
        pass

    def __getattr__(self, name):
        return getattr(self._db, name)


@pytest.fixture()
def rx(monkeypatch):
    from grc.modules.netmon import receiver
    r = receiver.Receiver()
    proxy = receiver.Target("bank", 1, 50, "zscaler-nss")
    proxy.proxy = True
    laptop = receiver.Target("bank", 1, 7, "ws07")
    switch = receiver.Target("bank", 1, 60, "core-sw")
    r.directory = {"10.0.0.250": [proxy], "10.0.0.5": [laptop], "10.0.0.1": [switch]}
    r.refreshed = 1e18
    stored = []
    monkeypatch.setattr(receiver, "apply_syslog", lambda db, t, ip, parsed: stored.append((t.asset_id, parsed["message"])))
    r.open_session = lambda slug: _NoClose(type("D", (), {"commit": lambda s: None, "rollback": lambda s: None})())
    return r, stored


def test_receiver_keeps_ai_aggregates_drops_other_access_lines_and_stores_device_messages(rx):
    r, stored = rx
    r.handle("syslog", ZSCALER.encode(), "10.0.0.250")
    r.handle("syslog", b"<134>CEF:0|Zscaler|NSSWeblog|5|a|b|1|dhost=intranet.bank.local suser=amy@bank.com request=https://intranet.bank.local/hr", "10.0.0.250")
    r.handle("syslog", b"<11>nss: disk failure on /var", "10.0.0.250")            # the proxy's own message
    r.handle("syslog", ZSCALER.encode(), "10.0.0.1")                                 # not flagged: ordinary syslog
    assert r.stats["proxy_ai"] == 1 and r.stats["proxy_dropped"] == 1
    assert [a for a, _ in stored] == [50, 60]
    assert not any("intranet" in m for _, m in stored)
    (rows,) = r.proxy.drain().values()
    assert rows[0]["assets"] == [7] and rows[0]["key"] == "chatgpt"                 # client 10.0.0.5 -> ws07


def test_proxy_sources_rate_limit_is_higher(rx):
    from grc.modules.netmon import receiver
    r, _ = rx
    for _ in range(receiver.MAX_PER_SOURCE_PER_SEC + 10):
        r.offer("syslog", b"<134>x", "10.0.0.250")
        r.offer("syslog", b"<134>x", "10.0.0.1")
    assert r.stats["rate_limited"] == 10                                              # only the switch was limited


def test_proxy_sources_setting_is_validated_and_read_by_the_directory():
    from grc.modules.netmon import alarms, receiver
    db = make_db()
    from grc.models import IntegrationConnection
    ITAsset.__table__.metadata.create_all(db.get_bind(), tables=[NetMonSettings.__table__, IntegrationConnection.__table__])
    a = ITAsset(tenant_id=1, name="nss", ip_address="10.0.0.250", asset_type="server")
    other = ITAsset(tenant_id=2, name="theirs", ip_address="10.9.9.9", asset_type="server")
    db.add_all([a, other])
    db.commit()
    for bad in ([other.id], "1", [True], list(range(60)), ["x"]):
        with pytest.raises(ValueError):
            alarms._proxy_sources(db, 1, bad)
    db.add(NetMonSettings(tenant_id=1, data={"proxy_sources": alarms._proxy_sources(db, 1, [a.id, str(a.id)])}))
    db.commit()
    assert alarms.settings(db, 1)["proxy_sources"] == [a.id]
    directory, _ = receiver.build_directory(["bank"], lambda slug: _NoClose(db))
    assert directory["10.0.0.250"][0].proxy is True and directory["10.9.9.9"][0].proxy is False
