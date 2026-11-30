"""Contract: urlscan.io Search API v1 (docs.urlscan.io/apis/urlscan-openapi/search). `api-key` header.
GET /api/v1/quotas; GET /api/v1/search?q=&size=&search_after=&datasource= -> {results: [{page: {domain,
ip, apexDomain}, task, sort: [...]}], total, took, has_more}; the next, older batch is `search_after`
= the last result's sort values, comma-joined."""
import pytest

from tests.contracts._easm_kit import assert_server_error, assert_test_connection, collect
from tests.vendor_mock import VendorMock, header

KEY = "urlscan-key-1"


@pytest.fixture()
def urlscan(monkeypatch):
    state = {"fail": False}
    auth = header("api-key", KEY)
    m = VendorMock("urlscan.io")
    hits = [{"_id": f"id{i}", "page": {"domain": f"h{i}.bank.com", "ip": f"198.51.100.{i % 250}",
                                       "apexDomain": "bank.com"},
             "task": {"time": "2026-11-01T00:00:00Z"}, "sort": [1764000000000 - i, f"id{i}"]} for i in range(103)]

    def search(r):
        if state["fail"]:
            return 500, {"message": "error"}
        if r.query["q"] != "page.apexDomain:bank.com" or int(r.query.get("size") or 100) > 10000:
            return 400, {"message": "invalid query"}
        size = int(r.query.get("size") or 100)
        start = 0
        if r.query.get("search_after"):
            ts, rid = r.query["search_after"].split(",")
            start = next(i for i, h in enumerate(hits) if h["sort"] == [int(ts), rid]) + 1
        return {"results": hits[start:start + size], "total": len(hits), "took": 9, "has_more": False}

    m.route("GET", "/api/v1/quotas", auth=auth, reply={"limits": {"search": {"day": {"limit": 1000, "used": 3}}}})
    m.route("GET", "/api/v1/search", auth=auth, required={"q"}, query={"size", "search_after", "datasource"},
            reply=search)
    m.start(monkeypatch)
    yield m, state
    m.stop()


def test_test_connection(urlscan):
    assert_test_connection("urlscan", {"api_key": KEY}, {"api_key": "wrong-key"}, KEY)


def test_collector_follows_search_after(urlscan, monkeypatch):
    m, _ = urlscan
    obs = collect(monkeypatch, "urlscan", {"api_key": KEY})
    assert len(obs) == 103 and obs["h102.bank.com"]["raw"]["ip_addresses"] == ["198.51.100.102"]
    calls = m.requests_to("/api/v1/search")
    assert len(calls) == 2 and calls[1].query["search_after"] == "1763999999901,id99"


def test_server_error_is_clean(urlscan):
    _, state = urlscan
    state["fail"] = True
    assert_server_error("urlscan", {"api_key": KEY}, KEY)
