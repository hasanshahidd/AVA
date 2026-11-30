"""Contract: Webex REST API v1 (developer.webex.com/docs/api). Bearer token.
GET /v1/people/me; POST /v1/messages {roomId, markdown}; POST /v1/meetings {title, start, end};
GET /v1/recordings?from&to&max paged by `Link: <...>; rel="next"` (from..to at most 30 days).
Webex answers 401 for a bad token."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timedelta, timezone

import pytest

from grc.modules.connectors.base import CollabMessage, MeetingRequest
from grc.modules.connectors.providers.webex import WebexAdapter
from tests.vendor_mock import VendorMock, bearer

TOKEN = "webex-SECRET"
API = "https://webexapis.com/v1"
MSG = CollabMessage(title="Critical CVE", body_markdown="Patch web01", link_url="https://caiva.example/v/7")


def _dt(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


@pytest.fixture()
def webex(monkeypatch):
    st = {"fail": False}
    m = VendorMock("webexapis.com")
    auth = bearer(TOKEN)

    def recordings(r):
        if st["fail"]:
            return 502, {"message": "Bad gateway", "trackingId": "t1"}
        if (_dt(r.query["to"]) - _dt(r.query["from"])).days > 30:
            return 400, {"message": "The interval between from and to must be within 30 days."}
        if r.query.get("cursor") == "c2":
            return {"items": [{"id": "rec2", "topic": "Audit", "timeRecorded": "2026-11-21T09:00:00Z",
                               "durationSeconds": 1800, "meetingId": "m2",
                               "temporaryDirectDownloadLinks": {"recordingDownloadLink": "https://dl.webex.com/2"}}]}
        nxt = f'<{API}/recordings?from={r.query["from"]}&to={r.query["to"]}&max=100&cursor=c2>; rel="next"'
        return 200, {"items": [{"id": "rec1", "topic": "Risk", "timeRecorded": "2026-11-20T09:00:00Z",
                                "durationSeconds": 3600, "meetingId": "m1", "playbackUrl": "https://bank.webex.com/p/1"}]}, {"Link": nxt}

    m.route("GET", "/v1/people/me", auth=auth, reply={"id": "p1", "displayName": "CAIVA Bot", "orgId": "o1"})
    m.route("POST", "/v1/messages", auth=auth, json={"roomId", "markdown"}, reply={"id": "wm1", "roomId": "R1"})
    m.route("POST", "/v1/meetings", auth=auth, json={"title", "start", "end"},
            reply=lambda r: {"id": "wmeet1", "title": r.json["title"], "webLink": "https://bank.webex.com/m/1"})
    m.route("GET", "/v1/recordings", auth=auth, query={"cursor", "hostEmail", "siteUrl"},
            required={"from", "to", "max"}, reply=recordings)
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(token=TOKEN):
    return WebexAdapter(console_url=None, credentials={"access_token": token}, config={"default_room_id": "R1"})


def test_test_connection_and_bad_token(webex):
    assert _a().test_connection().server_version == "CAIVA Bot"
    bad = _a("wrong-SECRET").test_connection()
    assert not bad.success and "authentication rejected (401)" in bad.message and "wrong-SECRET" not in bad.message


def test_message_and_meeting(webex):
    m, _ = webex
    assert _a().send_message("", MSG) == "wm1"
    assert m.requests_to("/v1/messages")[0].json["markdown"].endswith("[View in CAIVA](https://caiva.example/v/7)")
    out = _a().schedule_meeting(MeetingRequest(subject="Risk committee", body="Q4", duration_minutes=30,
                                               start_at=datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)))
    assert out["meeting_id"] == "wmeet1" and out["join_url"] == "https://bank.webex.com/m/1"
    body = m.requests_to("/v1/meetings")[0].json
    assert (body["start"], body["end"]) == ("2026-12-01T09:00:00Z", "2026-12-01T09:30:00Z")


def test_recordings_follow_link_header_within_30_days(webex):
    recs = _a().list_recent_recordings(since=datetime.now(timezone.utc) - timedelta(days=60))
    assert [r["recording_id"] for r in recs] == ["rec1", "rec2"]
    assert recs[0]["ended_at"] == "2026-11-20T10:00:00+00:00" and recs[0]["download_url"] == "https://bank.webex.com/p/1"
    assert recs[1]["download_url"] == "https://dl.webex.com/2"


def test_server_error_is_clean(webex):
    _, st = webex
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"list recordings failed \(502\)"):
        _a().list_recent_recordings()
