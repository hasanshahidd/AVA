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


def test_host_summary_per_name(netlas, monkeypatch):
    """GET /api/host/{name}/ -> HostResponseByDomain (cdn.netlas.io/netlas-openapi-3.0.json examples)."""
    from grc.modules.asset_discovery.services import external_collect as ec
    m, _ = netlas
    monkeypatch.setattr(ec, "_NETLAS_HOST_SPACING_S", 0)
    m.route("GET", r"/api/host/h\d+\.bank\.com/", auth=bearer(KEY), reply=lambda r: {
        "type": "domain", "domain": r.path.split("/")[3], "related_domains": [], "related_domains_count": 0,
        "dns": {}, "ports": [{"protocol": "https", "prot4": "tcp", "port": 443, "prot7": "http"}],
        "software": [{"tag": [{"name": "nginx", "fullname": "Nginx", "category": ["Web servers"]}], "uri": "https://x/"}],
        "ioc": [{"lseen": "2024-01-19T00:00Z", "fseen": "2024-01-19T00:00Z", "domain": "h7.bank.com", "tags": ["malware"]}],
        "source": []})
    obs = collect(monkeypatch, "netlas", {"api_key": KEY})
    card = obs["h7.bank.com"]["raw"]["connectors"]["netlas"]
    assert "host_ports" not in card["data"] and "host_software" not in card["data"]  # risk fields only
    assert (card["data"]["ioc_count"], card["data"]["ioc_tags"]) == (1, ["malware"])
    assert card["raw"]["host"]["type"] == "domain"
    assert len(m.requests_to(r"/api/host/.*")) == 25           # every name, the attacker's name never asked
