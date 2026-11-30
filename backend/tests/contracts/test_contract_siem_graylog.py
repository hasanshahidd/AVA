"""Contract: Graylog REST API (go2docs.graylog.org/current/setting_up_graylog/rest_api.html).
Access token as HTTP basic `<token>:token`; POSTs need `X-Requested-By`; GET /api/system;
POST /api/events/search {query, page, per_page, filter, timerange, sort_by, sort_direction}
-> {"events": [{"event": {...}}], "total_events", "context": {"event_definitions": {...}}}."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest

from grc.modules.connectors.providers import graylog
from grc.modules.connectors.providers.graylog import GraylogAdapter
from tests.vendor_mock import VendorMock, basic

TOKEN = "gl-SECRET-token"
EVENTS = [
    {"id": "01JA", "event_definition_id": "d1", "priority": 3, "alert": True, "source": "conf01",
     "message": "Possible exploit of CVE-2022-26134", "timestamp": "2026-11-27T08:15:00.000Z",
     "fields": {"src_ip": "198.51.100.4", "user_name": "confluence"}},
    {"id": "01JB", "event_definition_id": "d2", "priority": 4, "alert": True, "source": "vpn01",
     "message": "Admin login from new country", "timestamp": "2026-11-27T08:10:00.000Z", "fields": {}},
    {"id": "01JC", "event_definition_id": "d2", "priority": 1, "alert": True, "source": "vpn01",
     "message": "Admin login from new country", "timestamp": "2026-11-27T08:05:00.000Z",
     "fields": {"source_ip": "192.0.2.10"}},
]
DEFS = {"d1": {"id": "d1", "title": "Confluence OGNL injection"}, "d2": {"id": "d2", "title": "Geo anomaly"}}
REQUIRED = {"query", "page", "per_page", "filter", "timerange"}
ALLOWED = REQUIRED | {"sort_by", "sort_direction"}


@pytest.fixture()
def gl(monkeypatch):
    monkeypatch.setattr(graylog, "_PAGE", 2)
    state = {"fail": False}
    m = VendorMock()
    auth = basic(TOKEN, "token")

    def search(r):
        if not r.headers.get("x-requested-by"):
            return 400, {"type": "ApiError", "message": "CSRF protection: X-Requested-By header missing"}
        if set(r.json) - ALLOWED or r.json["timerange"].get("type") != "absolute":
            return 400, {"type": "ApiError", "message": "Unable to map property"}
        if state["fail"]:
            return 500, {"type": "ApiError", "message": "Elasticsearch exception"}
        page, per = r.json["page"], r.json["per_page"]
        rows = EVENTS[(page - 1) * per:page * per]
        return {"events": [{"event": e, "index_name": "gl-events_0"} for e in rows],
                "used_indices": ["gl-events_0"], "parameters": {"page": page, "per_page": per},
                "total_events": len(EVENTS), "duration": 3, "context": {"event_definitions": DEFS, "streams": {}}}

    m.route("GET", "/api/system", auth=auth, reply={"version": "6.1.2+a1b2c3", "hostname": "graylog01"})
    m.route("POST", "/api/events/search", auth=auth, json=REQUIRED, reply=search)
    m.start(monkeypatch)
    yield m, state
    m.stop()


def _a(base, token=TOKEN):
    return GraylogAdapter(console_url=base, credentials={"api_token": token})


def test_test_connection(gl):
    m, _ = gl
    assert _a(m.base).test_connection().server_version == "6.1.2+a1b2c3"
    bad = _a(m.base, "wrong-SECRET").test_connection()
    assert not bad.success and "rejected the credentials (401)" in bad.message and "SECRET" not in bad.message


def test_fetch_pages_until_total_and_maps(gl):
    m, _ = gl
    events = _a(m.base).fetch_events(since=datetime(2026, 11, 27, tzinfo=timezone.utc))
    calls = m.requests_to("/api/events/search")
    assert [c.json["page"] for c in calls] == [1, 2] and calls[0].json["filter"] == {"alerts": "only"}
    assert calls[0].json["timerange"]["from"].startswith("2026-11-27T00:00:00")
    ognl, geo, geo2 = events
    assert (ognl.rule_name, ognl.severity, ognl.cve_ids, ognl.affected_host, ognl.affected_ip, ognl.user) == (
        "Confluence OGNL injection", "high", ["CVE-2022-26134"], "conf01", "198.51.100.4", "confluence")
    assert ognl.timestamp == datetime(2026, 11, 27, 8, 15, tzinfo=timezone.utc)
    assert (geo.severity, geo.affected_ip, geo2.severity, geo2.affected_ip) == ("critical", None, "low", "192.0.2.10")


def test_server_error_is_clean(gl):
    m, state = gl
    state["fail"] = True
    with pytest.raises(RuntimeError, match=r"Graylog events search returned 500"):
        _a(m.base).fetch_events()
