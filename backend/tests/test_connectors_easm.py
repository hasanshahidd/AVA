"""EASM passive-source connectors, offline.

The adapter only stores + health-checks the key; the real pull is the
asset-discovery collector (external_collect.KEYED_SOURCES), fed by
load_easm_source_creds from the tenant's easm_source connectors. So per source:
test_connection success + failure, and the collector's fetch mapping the
vendor's documented response into in-scope names (with IP / port enrichment),
plus an auth failure that drops only that source.
"""
import pytest

from grc.modules.asset_discovery.services import external_collect as ec
from grc.modules.connectors.base import EasmSourceAdapter
from grc.modules.connectors.registry import PROVIDER_REGISTRY

from tests.connector_http_fake import DENY_ALL, SECRET, FakeHTTP, FakeResp, assert_no_secret

D = "bank.com"


def _vt(url, kw):
    if kw.get("params", {}).get("cursor"):
        return FakeResp(200, {"data": [{"id": "vpn.bank.com", "attributes": {}}], "meta": {}})
    return FakeResp(200, {"data": [
        {"id": "www.bank.com", "type": "domain",
         "attributes": {"last_dns_records": [{"type": "A", "value": "203.0.113.10"}, {"type": "MX", "value": "mx"}]}},
        {"id": "evil.other.com", "attributes": {}}], "meta": {"cursor": "c2"}})


CASES = {
    "virustotal": dict(
        health=[("GET", "virustotal.com/api/v3/domains/virustotal.com", FakeResp(200, {"data": {"id": "virustotal.com"}}))],
        fetch=[("GET", "virustotal.com/api/v3/domains/bank.com/subdomains", _vt)],
        creds={"api_key": SECRET},
        want={"www.bank.com": {"203.0.113.10"}, "vpn.bank.com": set()}),
    "otx": dict(
        health=[("GET", "otx.alienvault.com/api/v1/users/me", FakeResp(200, {"username": "secops"}))],
        fetch=[("GET", "otx.alienvault.com/api/v1/indicators/domain/bank.com/passive_dns", FakeResp(200, {
            "passive_dns": [{"hostname": "mail.bank.com", "address": "198.51.100.2", "record_type": "A"},
                            {"hostname": "cdn.bank.com", "address": "cdn.akamai.net", "record_type": "CNAME"}]}))],
        creds={"api_key": SECRET},
        want={"mail.bank.com": {"198.51.100.2"}, "cdn.bank.com": set()}),
    "netlas": dict(
        health=[("GET", "app.netlas.io/api/users/current/", FakeResp(200, {"email": "secops@bank.com"}))],
        fetch=[("GET", "app.netlas.io/api/domains/", FakeResp(200, {"items": [
            {"data": {"domain": "api.bank.com", "a": ["203.0.113.30"], "level": 3, "zone": "com"}},
            {"data": {"domain": "old.bank.com", "level": 3}}]}))],
        creds={"api_key": SECRET},
        want={"api.bank.com": {"203.0.113.30"}, "old.bank.com": set()}),
    "urlscan": dict(
        health=[("GET", "urlscan.io/api/v1/quotas", FakeResp(200, {"limits": {}}))],
        fetch=[("GET", "urlscan.io/api/v1/search", FakeResp(200, {"total": 2, "has_more": False, "results": [
            {"page": {"domain": "promo.bank.com", "ip": "198.51.100.40"}, "sort": [1764000000000, "a1"]},
            {"page": {"domain": "bank-promo.net", "ip": "198.51.100.41"}, "sort": [1763000000000, "a2"]}]}))],
        creds={"api_key": SECRET},
        want={"promo.bank.com": {"198.51.100.40"}}),
    "fullhunt": dict(
        health=[("GET", "fullhunt.io/api/v1/auth/status", FakeResp(200, {"status": "ok"}))],
        fetch=[("GET", "fullhunt.io/api/v1/domain/bank.com/details", FakeResp(200, {
            "domain": "bank.com", "hosts": [{"host": "sso.bank.com", "domain": "bank.com"},
                                            {"host": "notbank.com", "domain": "notbank.com"}]}))],
        creds={"api_key": SECRET},
        want={"sso.bank.com": set()}),
    "fofa": dict(
        health=[("GET", "fofa.info/api/v1/info/my", FakeResp(200, {"error": False, "vip_level": 2}))],
        fetch=[("GET", "fofa.info/api/v1/search/all", FakeResp(200, {"error": False, "results": [
            ["https://portal.bank.com:8443", "203.0.113.20", "8443", "https"],
            ["ftp.bank.com", "203.0.113.21", "21", "ftp"]]}))],
        creds={"api_key": SECRET},
        want={"portal.bank.com": {"203.0.113.20"}, "ftp.bank.com": {"203.0.113.21"}}),
}


def _adapter(key, creds):
    return PROVIDER_REGISTRY[key].adapter_cls(console_url=None, credentials=creds)


@pytest.mark.parametrize("key", CASES)
def test_easm_registered_non_beta_and_wired(key):
    meta = PROVIDER_REGISTRY[key]
    assert meta.category == "easm_source" and meta.beta is False and meta.docs_url
    assert issubclass(meta.adapter_cls, EasmSourceAdapter)
    assert key in ec.KEYED_SOURCES  # the collector actually pulls it


@pytest.mark.parametrize("key", CASES)
def test_easm_test_connection_ok(key, monkeypatch):
    FakeHTTP(CASES[key]["health"]).install(monkeypatch)
    res = _adapter(key, CASES[key]["creds"]).test_connection()
    assert res.success, res.message


@pytest.mark.parametrize("key", CASES)
def test_easm_test_connection_rejected(key, monkeypatch):
    FakeHTTP(DENY_ALL).install(monkeypatch)
    res = _adapter(key, CASES[key]["creds"]).test_connection()
    assert not res.success and "401" in res.message
    assert_no_secret(res.message)


@pytest.mark.parametrize("key", CASES)
def test_easm_missing_key_does_nothing(key, monkeypatch):
    FakeHTTP([]).install(monkeypatch)  # any HTTP call would raise
    assert not _adapter(key, {}).test_connection().success


@pytest.mark.parametrize("key", CASES)
def test_easm_fetch_feeds_collect_domain(key, monkeypatch):
    case = CASES[key]
    FakeHTTP(case["fetch"] + [("GET", "crt.sh", FakeResp(200, []))]).install(monkeypatch)
    obs = ec.collect_domain(D, resolve=False, sources={key: case["creds"]})
    got = {o["fqdn"]: set(o["raw"]["ip_addresses"]) for o in obs}
    assert got == case["want"]  # out-of-scope names dropped by the shared scope guard
    assert all(key in o["raw"]["evidence"] for o in obs)


def test_fofa_ports_become_enrichment(monkeypatch):
    FakeHTTP(CASES["fofa"]["fetch"] + [("GET", "crt.sh", FakeResp(200, []))]).install(monkeypatch)
    obs = {o["fqdn"]: o for o in ec.collect_domain(D, resolve=False, sources={"fofa": {"api_key": SECRET}})}
    assert obs["portal.bank.com"]["raw"]["open_ports"] == [8443]
    assert obs["ftp.bank.com"]["raw"]["services"] == [{"port": 21, "service_name": "ftp"}]


@pytest.mark.parametrize("key", CASES)
def test_easm_auth_failure_drops_only_that_source(key, monkeypatch):
    FakeHTTP([("GET", "crt.sh", FakeResp(200, [{"name_value": "www.bank.com"}]))] + DENY_ALL).install(monkeypatch)
    obs = ec.collect_domain(D, resolve=False, sources={key: CASES[key]["creds"]})
    assert [o["fqdn"] for o in obs] == ["www.bank.com"]  # crt.sh survived; the rejected source was isolated


def test_easm_all_sources_failing_is_an_honest_failure(monkeypatch):
    FakeHTTP(DENY_ALL).install(monkeypatch)
    with pytest.raises(RuntimeError, match="all 3 external source"):
        ec.collect_domain(D, resolve=False, sources={"otx": {"api_key": SECRET}, "fullhunt": {"api_key": SECRET}})


def test_fofa_error_body_rejected(monkeypatch):
    FakeHTTP([("GET", "fofa.info", FakeResp(200, {"error": True, "errmsg": "[-700] Account Invalid"}))]).install(monkeypatch)
    res = _adapter("fofa", {"api_key": SECRET}).test_connection()
    assert not res.success and "Account Invalid" in res.message
