"""Contract: JumpCloud Directory Insights (docs.jumpcloud.com/api/insights/directory/1.0/index.html).
`x-api-key` header (+ `x-org-id` for MSP keys). POST /insights/directory/v1/events with
{"service": [...], "start_time": iso, "limit": n, "sort": "DESC"} returns a JSON array; when more
remain, the `X-Search_after` response header holds the cursor sent back as `search_after`."""
import json
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest

from grc.modules.connectors.providers import jumpcloud
from grc.modules.connectors.providers.jumpcloud import JumpCloudAdapter
from tests.vendor_mock import VendorMock, header

KEY = "jc-SECRET-key"
SINCE = datetime(2026, 11, 27, tzinfo=timezone.utc)
CURSOR = [1764231360000, "j2"]
EVENTS = [
    {"id": "j1", "event_type": "sso_auth", "service": "sso", "success": True, "mfa": True,
     "client_ip": "203.0.113.9", "timestamp": "2026-11-27T08:15:00.123Z",
     "initiated_by": {"id": "u1", "type": "user", "username": "ana"}},
    {"id": "j2", "event_type": "admin_login_attempt", "service": "directory", "success": True, "mfa": False,
     "client_ip": "198.51.100.4", "timestamp": "2026-11-27T08:16:00.000Z",
     "initiated_by": {"id": "a1", "type": "admin", "email": "root@bank.example", "username": "root"}},
    {"id": "j3", "event_type": "login_attempt", "service": "systems", "success": False,
     "client_ip": "192.0.2.7", "timestamp": "2026-11-27T08:17:00.000Z",
     "initiated_by": {"type": "user", "username": "bob"}, "system": {"id": "s1", "hostname": "WS-BOB-01"}},
]


@pytest.fixture()
def jc(monkeypatch):
    st = {"fail": False}
    m = VendorMock("api.jumpcloud.com")
    monkeypatch.setattr(jumpcloud, "_PAGE", 2)  # two-event pages so the cursor is exercised

    def events(r):
        if st["fail"]:
            return 502, {"message": "bad gateway"}
        q = r.json
        if q.get("sort") not in ("ASC", "DESC") or not isinstance(q.get("service"), list) or q.get("limit", 0) < 1:
            return 400, {"message": "invalid query"}
        if "search_after" not in q:
            rows = EVENTS[:q["limit"]]
            return 200, rows, ({"X-Search_after": json.dumps(CURSOR)} if len(rows) == 2 else {})
        if q["search_after"] == CURSOR:
            return 200, EVENTS[2:2 + q["limit"]]
        return 400, {"message": "bad search_after"}

    m.route("POST", "/insights/directory/v1/events", auth=header("x-api-key", KEY),
            json={"service", "start_time", "limit", "sort"}, reply=events)
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(key=KEY):
    return JumpCloudAdapter(console_url=None, credentials={"api_key": key})


def test_test_connection(jc):
    assert _a().test_connection().success
    bad = _a("wrong-SECRET").test_connection()
    assert not bad.success and "rejected the credentials (401)" in bad.message and "SECRET" not in bad.message


def test_fetch_follows_search_after_and_maps(jc):
    m, _ = jc
    events = _a().fetch_events(since=SINCE)
    assert [e.source_event_id for e in events] == ["j1", "j2", "j3"]
    sent = [c.json for c in m.requests_to("/insights/directory/v1/events")]
    assert len(sent) == 2 and sent[0]["start_time"] == "2026-11-27T00:00:00Z" and sent[1]["search_after"] == CURSOR
    sso, admin, failed = events
    assert (sso.user, sso.affected_ip, sso.mfa, sso.privileged) == ("ana", "203.0.113.9", True, False)
    assert sso.timestamp == datetime(2026, 11, 27, 8, 15, 0, 123000, tzinfo=timezone.utc)
    assert (admin.user, admin.mfa, admin.privileged) == ("root", False, True)
    assert (failed.affected_host, failed.severity, failed.mfa) == ("WS-BOB-01", "low", None)


def test_server_error_is_clean(jc):
    _, st = jc
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"JumpCloud Directory Insights read failed \(502\)"):
        _a().fetch_events()
