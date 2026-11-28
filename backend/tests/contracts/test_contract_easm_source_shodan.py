"""Contract: Shodan REST API (developer.shodan.io/api). `?key=` on every call.
GET /api-info; GET /dns/domain/{domain}?page=n (100 a page, `more` flag);
GET /shodan/host/search?query=&page=n (100 matches a page, `total`)."""
import pytest

from tests.contracts._easm_kit import assert_server_error, assert_test_connection, collect
from tests.vendor_mock import VendorMock, query_key

KEY = "shodan-key-1"


@pytest.fixture()
def shodan(monkeypatch):
    state = {"fail": False}
    auth = query_key("key", KEY)
    m = VendorMock("api.shodan.io")

    def dns(r):
        if state["fail"]:
            return 500, {"error": "internal"}
        if r.query.get("page") in (None, "1"):
            return {"domain": "bank.com", "subdomains": ["www", "vpn"], "more": True,
                    "data": [{"subdomain": "vpn", "type": "A", "value": "203.0.113.7"},
                             {"subdomain": "www", "type": "CNAME", "value": "edge.cdn.net"}]}
        return {"domain": "bank.com", "subdomains": ["mail"], "more": False, "data": []}

    def search(r):
        if r.query["query"] != "hostname:bank.com":
            return 400, {"error": "bad query"}
        if r.query.get("page") in (None, "1"):
            return {"total": 101, "matches": [{"ip_str": "203.0.113.9", "port": 443, "transport": "tcp",
                                               "product": "nginx", "hostnames": ["www.bank.com"],
                                               "cpe23": ["cpe:2.3:a:f5:nginx"]}] * 100}
        return {"total": 101, "matches": [{"ip_str": "203.0.113.9", "port": 8443, "hostnames": ["www.bank.com"]}]}

    m.route("GET", "/api-info", auth=auth, query={"key"}, reply={"plan": "dev", "query_credits": 100})
    m.route("GET", "/dns/domain/bank.com", auth=auth, query={"key", "page", "history", "type"}, reply=dns)
    m.route("GET", "/shodan/host/search", auth=auth, required={"query"},
            query={"key", "page", "facets", "minify"}, reply=search)
    m.start(monkeypatch)
    yield m, state
    m.stop()


def test_test_connection(shodan):
    assert_test_connection("shodan", {"api_key": KEY}, {"api_key": "wrong-key"}, KEY)


def test_collector_follows_both_paged_endpoints(shodan, monkeypatch):
    m, _ = shodan
    obs = collect(monkeypatch, "shodan", {"api_key": KEY})
    assert set(obs) == {"www.bank.com", "vpn.bank.com", "mail.bank.com"}
    assert obs["vpn.bank.com"]["raw"]["ip_addresses"] == ["203.0.113.7"]
    assert obs["www.bank.com"]["raw"]["open_ports"] == [443, 8443]
    assert obs["www.bank.com"]["raw"]["cpes"] == ["cpe:2.3:a:f5:nginx"]
    assert len(m.requests_to("/dns/domain/bank.com")) == 2 and len(m.requests_to("/shodan/host/search")) == 2


def test_server_error_is_clean(shodan):
    _, state = shodan
    state["fail"] = True
    assert_server_error("shodan", {"api_key": KEY}, KEY)
