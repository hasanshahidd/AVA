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


def test_newest_result_keeps_a_request_summary_without_cookies(urlscan, monkeypatch):
    m, _ = urlscan
    m.route("GET", r"/api/v1/result/id0/", auth=header("api-key", KEY), reply={
        "task": {"uuid": "id0"}, "page": {"domain": "h0.bank.com"}, "verdicts": {"overall": {"score": 0}},
        "data": {"cookies": [{"name": "session", "value": "s3cr3t"}],
                 "requests": [{"request": {"type": "Document", "request": {"url": "https://h0.bank.com/?token=abc",
                                                                           "method": "GET", "headers": {"Cookie": "s3cr3t"}}},
                               "response": {"dataLength": 1200, "encodedDataLength": 600, "type": "Document",
                                            "asn": {"asn": "64500", "name": "BANK-AS"}, "geoip": {"country": "PK"},
                                            "response": {"url": "https://h0.bank.com/", "status": 200,
                                                         "mimeType": "text/html", "remoteIPAddress": "198.51.100.0",
                                                         "remotePort": 443, "protocol": "h2"}}},
                              {"request": {"type": "Script", "request": {"url": "https://cdn.example/x.js"}},
                               "response": {"response": {"status": 404}}}]}})
    card = collect(monkeypatch, "urlscan", {"api_key": KEY})["h0.bank.com"]["raw"]["connectors"]["urlscan"]
    assert card["data"] == {"overall_score": 0}  # Risk Posture fields only; the summary stays in the raw record
    assert (card["raw"]["request_count"], card["raw"]["failed_request_count"]) == (2, 1)
    assert card["raw"]["request_types"] == ["Document", "Script"]
    first = card["raw"]["requests"][0]
    assert first == {"url": "https://h0.bank.com/", "method": "GET", "type": "Document", "status": 200,
                     "mime_type": "text/html", "protocol": "h2", "ip": "198.51.100.0", "port": 443, "size": 1200,
                     "transfer_size": 600, "asn": "64500", "asn_name": "BANK-AS", "country": "PK"}
    assert "s3cr3t" not in str(card) and "token=abc" not in str(card)
