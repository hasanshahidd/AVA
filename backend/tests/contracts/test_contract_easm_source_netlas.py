"""Contract: Netlas API v1 (docs.netlas.io/automation, cdn.netlas.io/netlas-openapi-3.0.json).
`Authorization: Bearer <key>`. GET /api/users/current/; GET /api/domains/?q=&start=&indices=&fields=
&source_type= -> {items: [{data: {domain, a[], level, zone, last_updated}}]}, 20 a call, offset `start`."""
import pytest

from tests.contracts._easm_kit import assert_server_error, assert_test_connection, collect
from tests.vendor_mock import VendorMock, bearer

KEY = "netlas-key-1"


@pytest.fixture()
def netlas(monkeypatch):
    state = {"fail": False}
    auth = bearer(KEY)
    m = VendorMock("app.netlas.io")
    docs = [{"data": {"domain": f"h{i}.bank.com", "a": [f"203.0.113.{i}"], "level": 3, "zone": "com",
                      "last_updated": "2026-11-01T00:00:00Z"}} for i in range(25)]
    docs.append({"data": {"domain": "bank.com.attacker.net", "a": ["192.0.2.9"], "level": 4}})

    def search(r):
        if state["fail"]:
            return 500, {"detail": "server error"}
        if "domain:*.bank.com" not in r.query["q"]:
            return 400, {"detail": "invalid query"}
        start = int(r.query.get("start") or 0)
        return {"items": docs[start:start + 20], "took": 12, "timestamp": 1764000000}

    m.route("GET", "/api/users/current/", auth=auth, reply={"email": "secops@bank.com", "plan": {"name": "Business"}})
    m.route("GET", "/api/domains/", auth=auth, required={"q"}, query={"start", "indices", "fields", "source_type"},
            reply=search)
    m.start(monkeypatch)
    yield m, state
    m.stop()


def test_test_connection(netlas):
    assert_test_connection("netlas", {"api_key": KEY}, {"api_key": "wrong-key"}, KEY)


def test_collector_pages_by_start_offset(netlas, monkeypatch):
    m, _ = netlas
    obs = collect(monkeypatch, "netlas", {"api_key": KEY})
    assert len(obs) == 25 and "bank.com.attacker.net" not in obs
    assert obs["h7.bank.com"]["raw"]["ip_addresses"] == ["203.0.113.7"]
    assert [c.query["start"] for c in m.requests_to("/api/domains/")] == ["0", "20"]


def test_server_error_is_clean(netlas):
    _, state = netlas
    state["fail"] = True
    assert_server_error("netlas", {"api_key": KEY}, KEY)
