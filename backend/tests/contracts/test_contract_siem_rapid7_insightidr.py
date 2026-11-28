"""Contract: Rapid7 InsightIDR v2 investigations (help.rapid7.com/insightidr/en-us/api/v2/docs.html).
`X-Api-Key` header; GET https://{region}.api.insight.rapid7.com/validate; GET /idr/v2/investigations
(Accept-version: investigations-preview) with statuses/start_time/index/size/sort, paged by `index`
until metadata.total_pages."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest

from grc.modules.connectors.providers.rapid7_insightidr import InsightIdrAdapter
from tests.vendor_mock import VendorMock, header

KEY = "r7-SECRET-key"
INVS = [
    {"rrn": "rrn:investigation:eu:org:investigation:A1", "title": "CVE-2023-4966 Citrix Bleed session hijack",
     "priority": "CRITICAL", "status": "OPEN", "source": "ALERT", "disposition": "UNDECIDED",
     "created_time": "2026-11-27T08:15:00.000Z"},
    {"rrn": "rrn:investigation:eu:org:investigation:A2", "title": "Lateral movement - domain admin",
     "priority": "HIGH", "status": "INVESTIGATING", "source": "ALERT", "created_time": "2026-11-27T07:00:00.000Z"},
    {"rrn": "rrn:investigation:eu:org:investigation:A3", "title": "Suspicious authentication", "priority": "LOW",
     "status": "OPEN", "source": "USER", "created_time": "2026-11-27T06:00:00.000Z"},
]


@pytest.fixture()
def idr(monkeypatch):
    state = {"fail": False}
    m = VendorMock("eu.api.insight.rapid7.com")
    auth = header("X-Api-Key", KEY)

    def investigations(r):
        if r.headers.get("accept-version") != "investigations-preview":
            return 400, {"message": "Accept-version header required"}
        if state["fail"]:
            return 503, {"message": "Service Unavailable"}
        size, index = int(r.query.get("size", 20)), int(r.query.get("index", 0))
        if size > 100:
            return 400, {"message": "size must be <= 100"}
        rows = [i for i in INVS if i["status"] in r.query["statuses"].split(",")]
        pages = max(1, -(-len(rows) // size))
        return {"data": rows[index * size:(index + 1) * size],
                "metadata": {"index": index, "size": size, "total_data": len(rows), "total_pages": pages}}

    m.route("GET", "/validate", auth=auth, reply={"message": "Authorized"})
    m.route("GET", "/idr/v2/investigations", auth=auth, required={"statuses"},
            query={"index", "size", "sort", "start_time", "end_time", "sources", "priorities", "assignee.email"},
            reply=investigations)
    m.start(monkeypatch)
    yield m, state
    m.stop()


def _a(key=KEY):
    return InsightIdrAdapter(console_url=None, credentials={"api_key": key}, config={"region": "eu"})


def test_test_connection(idr):
    assert _a().test_connection().success
    bad = _a("wrong-SECRET").test_connection()
    assert not bad.success and "rejected the credentials (401)" in bad.message and "SECRET" not in bad.message


def test_fetch_pages_by_index_and_maps(idr):
    m, _ = idr
    events = _a().fetch_events(since=datetime(2026, 11, 27, tzinfo=timezone.utc), limit=2)
    assert len(events) == 2
    events = _a().fetch_events(since=datetime(2026, 11, 27, tzinfo=timezone.utc), limit=150)
    calls = m.requests_to("/idr/v2/investigations")
    assert [c.query["index"] for c in calls[-1:]] == ["0"] and calls[-1].query["size"] == "100"
    assert calls[-1].query["start_time"] == "2026-11-27T00:00:00Z" and calls[-1].query["statuses"] == "OPEN,INVESTIGATING"
    assert [e.source_event_id for e in events] == [i["rrn"] for i in INVS]
    citrix = events[0]
    assert (citrix.severity, citrix.cve_ids, citrix.affected_ip) == ("critical", ["CVE-2023-4966"], None)
    assert citrix.timestamp == datetime(2026, 11, 27, 8, 15, tzinfo=timezone.utc)


def test_fetch_follows_second_page(idr, monkeypatch):
    m, _ = idr
    from grc.modules.connectors.providers import rapid7_insightidr
    monkeypatch.setattr(rapid7_insightidr, "_PAGE", 2)
    events = _a().fetch_events(limit=10)
    assert [c.query["index"] for c in m.requests_to("/idr/v2/investigations")] == ["0", "1"]
    assert [e.severity for e in events] == ["critical", "high", "low"]


def test_server_error_is_clean(idr):
    _, state = idr
    state["fail"] = True
    with pytest.raises(RuntimeError, match=r"Rapid7 InsightIDR investigations returned 503"):
        _a().fetch_events()
