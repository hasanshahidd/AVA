"""Contract: VirusTotal API v3 (docs.virustotal.com/reference/domains-relationships). `x-apikey` header.
GET /api/v3/domains/{domain}; GET /api/v3/domains/{domain}/subdomains?limit<=40&cursor= ->
{data: [{id, type: "domain", attributes: {last_dns_records}}], meta: {cursor}}."""
import pytest

from tests.contracts._easm_kit import assert_server_error, assert_test_connection, collect
from tests.vendor_mock import VendorMock, header

KEY = "vt-key-1"


@pytest.fixture()
def vt(monkeypatch):
    state = {"fail": False}
    auth = header("x-apikey", KEY)
    m = VendorMock("www.virustotal.com")

    def subs(r):
        if state["fail"]:
            return 500, {"error": {"code": "TransientError"}}
        if int(r.query.get("limit") or 10) > 40:
            return 400, {"error": {"code": "InvalidArgumentError"}}
        if not r.query.get("cursor"):
            return {"meta": {"count": 2, "cursor": "c2"}, "data": [
                {"id": "www.bank.com", "type": "domain", "attributes": {"last_dns_records": [
                    {"type": "A", "value": "203.0.113.10", "ttl": 300}, {"type": "MX", "value": "mx.bank.com"}]}}]}
        assert r.query["cursor"] == "c2"
        return {"meta": {"count": 2}, "data": [{"id": "vpn.bank.com", "type": "domain", "attributes": {}}]}

    m.route("GET", "/api/v3/domains/virustotal.com", auth=auth, reply={"data": {"id": "virustotal.com"}})
    m.route("GET", "/api/v3/domains/bank.com/subdomains", auth=auth, query={"limit", "cursor"}, reply=subs)
    m.start(monkeypatch)
    yield m, state
    m.stop()


def test_test_connection(vt):
    assert_test_connection("virustotal", {"api_key": KEY}, {"api_key": "wrong-key"}, KEY)


def test_collector_follows_cursor(vt, monkeypatch):
    m, _ = vt
    obs = collect(monkeypatch, "virustotal", {"api_key": KEY})
    assert {k: o["raw"]["ip_addresses"] for k, o in obs.items()} == {"www.bank.com": ["203.0.113.10"],
                                                                     "vpn.bank.com": []}
    assert len(m.requests_to("/api/v3/domains/bank.com/subdomains")) == 2


def test_server_error_is_clean(vt):
    _, state = vt
    state["fail"] = True
    assert_server_error("virustotal", {"api_key": KEY}, KEY)
