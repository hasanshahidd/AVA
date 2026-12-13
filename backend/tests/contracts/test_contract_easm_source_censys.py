"""Contract: Censys Platform API v3 (docs.censys.com/reference). Bearer Personal Access Token;
organisation accounts add `?organization_id=`. POST /v3/global/search/query {query, page_size<=100,
page_token} -> result{hits[].host_v1.resource | hits[].webproperty_v1.resource, next_page_token, total_hits}
(SearchQueryHit, github.com/censys/censys-sdk-python docs/models); web properties are hostname:port;
GET /v3/accounts/organizations/{org}/credits | /v3/accounts/users/credits."""
import pytest

from tests.contracts._easm_kit import assert_server_error, assert_test_connection, collect
from tests.vendor_mock import VendorMock, bearer

PAT, ORG = "censys-pat-1", "11111111-2222-3333-4444-555555555555"


def _host(ip, names, services):
    return {"host_v1": {"resource": {"ip": ip, "dns": {"names": names}, "services": services},
                        "matched_services": []}}


@pytest.fixture()
def censys(monkeypatch):
    state = {"fail": False}
    auth = bearer(PAT)
    m = VendorMock("api.platform.censys.io")

    def search(r):
        if state["fail"]:
            return 503, {"error": "unavailable"}
        if r.query.get("organization_id") != ORG:
            return 403, {"error": "organization_id required for this account"}
        body = r.json
        if body["query"].startswith("web.hostname"):  # the web property dataset, one hit per hostname:port
            assert body["query"] == 'web.hostname: "bank.com" or web.hostname=~`\\.bank\\.com$`'
            return {"result": {"total_hits": 1, "next_page_token": "", "hits": [{"webproperty_v1": {"resource": {
                "hostname": "shop.bank.com", "port": 443, "labels": [{"value": "LOGIN_PAGE"}],
                "software": [{"vendor": "f5", "product": "nginx", "version": "1.24.0"}],
                "vulns": [{"id": "CVE-2023-44487", "severity": "high", "metrics": {"cvss_v31": {"score": 7.5}}}],
                "cert": {"parsed": {"validity_period": {"not_after": "2025-01-01T00:00:00Z"}}}}}}]}}
        if int(body.get("page_size") or 0) > 100 or "host.dns.names" not in body["query"]:
            return 400, {"error": "invalid request"}
        if not body.get("page_token"):
            return {"result": {"total_hits": 2, "next_page_token": "p2", "previous_page_token": "",
                               "query_duration_millis": 5, "hits": [_host(
                                   "203.0.113.9", ["www.bank.com", "shared.example.org"],
                                   [{"port": 443, "protocol": "HTTP", "transport_protocol": "tcp",
                                     "software": [{"cpe": "cpe:2.3:a:f5:nginx:1.24.0:*:*:*:*:*:*:*",
                                                   "product": "nginx"}]}])]}}
        assert body["page_token"] == "p2"
        return {"result": {"total_hits": 2, "next_page_token": "", "previous_page_token": "p1",
                           "query_duration_millis": 4,
                           "hits": [_host("203.0.113.10", ["vpn.bank.com"], [{"port": 22, "protocol": "SSH"}])]}}

    m.route("GET", f"/v3/accounts/organizations/{ORG}/credits", auth=auth, reply={"result": {"balance": 500}})
    m.route("GET", "/v3/accounts/users/credits", auth=auth, reply={"result": {"balance": 50}})
    m.route("POST", "/v3/global/search/query", auth=auth, query={"organization_id"}, json={"query"}, reply=search)
    m.start(monkeypatch)
    yield m, state
    m.stop()


CREDS = {"personal_access_token": PAT, "organization_id": ORG}


def test_test_connection_org_and_free_accounts(censys):
    m, _ = censys
    assert_test_connection("censys", CREDS, {"personal_access_token": "wrong-pat", "organization_id": ORG}, PAT)
    from tests.contracts._easm_kit import adapter
    assert adapter("censys", {"personal_access_token": PAT}).test_connection().success
    assert m.requests_to("/v3/accounts/users/credits")


def test_collector_pages_platform_search(censys, monkeypatch):
    m, _ = censys
    obs = collect(monkeypatch, "censys", CREDS)
    assert set(obs) == {"www.bank.com", "vpn.bank.com", "shop.bank.com"}  # shared.example.org is out of scope
    www = obs["www.bank.com"]["raw"]
    assert www["ip_addresses"] == ["203.0.113.9"] and www["open_ports"] == [443]
    assert www["services"] == [{"port": 443, "service_name": "HTTP"}]
    assert www["cpes"] == ["cpe:2.3:a:f5:nginx:1.24.0:*:*:*:*:*:*:*"]
    assert obs["vpn.bank.com"]["raw"]["open_ports"] == [22]
    assert len(m.requests_to("/v3/global/search/query")) == 3  # two host pages + the web property search
    shop = obs["shop.bank.com"]["raw"]
    card = shop["connectors"]["censys"]
    assert shop["open_ports"] == [443] and card["data"]["web_labels"] == ["LOGIN_PAGE"]
    assert card["data"]["web_vuln_count"] == 1 and [c["cve"] for c in card["cves"]] == ["CVE-2023-44487"]
    assert card["raw"]["web_properties"][0]["port"] == 443


def test_server_error_is_clean(censys):
    _, state = censys
    state["fail"] = True
    assert_server_error("censys", CREDS, PAT, status="503")
