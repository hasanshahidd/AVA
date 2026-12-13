"""Contract: FOFA API v1 (en.fofa.info/api). `?key=` on every call; FOFA answers HTTP 200 with
{"error": true, "errmsg"} for a bad key. GET /api/v1/info/my; GET /api/v1/search/all?qbase64=&fields=
&page=&size<=10000 -> {error, size (total), page, results: [[host, ip, port, protocol]]}."""
import base64

import pytest

from tests.contracts._easm_kit import assert_server_error, assert_test_connection, collect
from tests.vendor_mock import VendorMock

KEY = "fofa-key-1"
_INVALID = {"error": True, "errmsg": "[-700] Account Invalid"}


@pytest.fixture()
def fofa(monkeypatch):
    state = {"fail": False}
    m = VendorMock("fofa.info")

    def info(r):
        return {"error": False, "vip_level": 2, "fcoin": 0} if r.query.get("key") == KEY else _INVALID

    def search(r):
        if state["fail"]:
            return 500, {"error": True, "errmsg": "internal"}
        if r.query.get("key") != KEY:
            return _INVALID
        if base64.b64decode(r.query["qbase64"]).decode() != 'domain="bank.com"' or int(r.query["size"]) > 10000:
            return {"error": True, "errmsg": "[820000] query syntax error"}
        size, page = int(r.query["size"]), int(r.query.get("page") or 1)
        rows = [[f"https://h{i}.bank.com:8443", f"203.0.113.{i % 250}", "8443", "https"] for i in range(1002)]
        return {"error": False, "size": len(rows), "page": page, "mode": "extended", "query": 'domain="bank.com"',
                "results": rows[(page - 1) * size: page * size]}

    m.route("GET", "/api/v1/info/my", query={"key", "email"}, reply=info)
    m.route("GET", "/api/v1/search/all", required={"key", "qbase64"},
            query={"fields", "page", "size", "full", "email"}, reply=search)
    m.start(monkeypatch)
    yield m, state
    m.stop()


def test_test_connection(fofa):
    rejected = assert_test_connection("fofa", {"api_key": KEY}, {"api_key": "wrong-key"}, KEY)
    assert "Account Invalid" in rejected.message


def test_collector_pages_search_all(fofa, monkeypatch):
    m, _ = fofa
    obs = collect(monkeypatch, "fofa", {"api_key": KEY})
    # every documented field is asked for; `body` among them caps a page at 500 rows (FOFA's documented limit)
    assert len(obs) == 1002 and [r.query["size"] for r in m.requests_to("/api/v1/search/all")] == ["500"] * 3
    h1 = obs["h1.bank.com"]["raw"]
    assert h1["ip_addresses"] == ["203.0.113.1"] and h1["open_ports"] == [8443]
    assert h1["services"] == [{"port": 8443, "service_name": "https"}]


def test_bad_key_on_search_is_clean(fofa):
    with pytest.raises(RuntimeError, match="Account Invalid"):
        from grc.modules.asset_discovery.services import external_collect as ec
        ec.KEYED_SOURCES["fofa"]("bank.com", {"api_key": "wrong-key"}, 10)


def test_server_error_is_clean(fofa):
    _, state = fofa
    state["fail"] = True
    assert_server_error("fofa", {"api_key": KEY}, KEY)
