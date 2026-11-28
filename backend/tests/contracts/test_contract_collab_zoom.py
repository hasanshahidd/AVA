"""Contract: Zoom API v2 with Server-to-Server OAuth (developers.zoom.us/docs/internal-apps/s2s-oauth/).
Token: POST https://zoom.us/oauth/token?grant_type=account_credentials&account_id=... with Basic
client_id:client_secret. GET /v2/users/{user}; POST /v2/chat/users/{user}/messages {message, to_channel};
POST /v2/users/{user}/meetings {topic, type, start_time, duration};
GET /v2/users/{user}/recordings?from&to&page_size[&next_page_token] (range at most one month).
Zoom answers 401 {"code":124} for an expired token."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import date, datetime, timedelta, timezone

import pytest

from grc.modules.connectors.base import CollabMessage, MeetingRequest
from grc.modules.connectors.providers.zoom import ZoomAdapter
from tests.vendor_mock import VendorMock, basic

ACCOUNT, CID, SECRET, USER = "acc-1", "cid-2", "zoom-SECRET", "sec@bank.example"
MSG = CollabMessage(title="Critical CVE", body_markdown="Patch web01", severity="critical")


@pytest.fixture()
def zoom(monkeypatch):
    st = {"issued": [], "expired": set(), "fail": False}
    m = VendorMock("zoom.us", "api.zoom.us")

    def token(r):
        if r.query.get("grant_type") != "account_credentials" or r.query.get("account_id") != ACCOUNT:
            return 400, {"reason": "unsupported grant type", "error": "invalid_request"}
        st["issued"].append(f"ztok{len(st['issued']) + 1}")
        return {"access_token": st["issued"][-1], "token_type": "bearer", "expires_in": 3599, "scope": "user:read:admin"}

    def live(r):
        h = r.headers.get("authorization", "")
        return h.startswith("Bearer ") and h[7:] in st["issued"] and h[7:] not in st["expired"]

    def recordings(r):
        if st["fail"]:
            return 500, {"code": 500, "message": "Internal error"}
        frm, to = date.fromisoformat(r.query["from"]), date.fromisoformat(r.query["to"])
        if frm > to or (to - frm).days > 31:
            return 400, {"code": 300, "message": "The date range must be within one month."}
        if int(r.query["page_size"]) > 300:
            return 400, {"code": 300, "message": "page_size max 300"}
        if r.query.get("next_page_token") == "np2":
            return {"from": r.query["from"], "to": r.query["to"], "next_page_token": "", "meetings": [
                {"uuid": "U2==", "id": 2, "topic": "Audit", "start_time": "2026-11-21T09:00:00Z",
                 "recording_files": [{"download_url": "https://zoom.us/rec/download/2",
                                      "recording_end": "2026-11-21T09:30:00Z"}]}]}
        return {"from": r.query["from"], "to": r.query["to"], "next_page_token": "np2", "meetings": [
            {"uuid": "U1==", "id": 1, "topic": "Risk", "start_time": "2026-11-20T09:00:00Z",
             "recording_files": [{"download_url": "https://zoom.us/rec/download/1a", "recording_end": "2026-11-20T09:50:00Z"},
                                 {"download_url": "https://zoom.us/rec/download/1b", "recording_end": "2026-11-20T10:00:00Z"}]}]}

    m.route("POST", "/oauth/token", auth=basic(CID, SECRET), query={"grant_type", "account_id"},
            required={"grant_type", "account_id"}, reply=token)
    m.route("GET", f"/v2/users/{USER}/recordings", auth=live, query={"next_page_token", "mc", "trash"},
            required={"from", "to", "page_size"}, reply=recordings)
    m.route("GET", f"/v2/users/{USER}", auth=live, reply={"id": "zu1", "email": USER, "account_id": ACCOUNT})
    m.route("POST", f"/v2/chat/users/{USER}/messages", auth=live, json={"message", "to_channel"},
            reply=lambda r: (201, {"id": "chat-1"}))
    m.route("POST", f"/v2/users/{USER}/meetings", auth=live, json={"topic", "type", "start_time", "duration"},
            reply=lambda r: (201, {"id": 8812, "join_url": "https://zoom.us/j/8812", "topic": r.json["topic"]}))
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(secret=SECRET):
    return ZoomAdapter(console_url=None, credentials={"client_id": CID, "client_secret": secret},
                       config={"zoom_account_id": ACCOUNT, "organiser_email": USER})


def test_test_connection_and_bad_secret(zoom):
    assert _a().test_connection().success
    bad = _a("wrong-SECRET").test_connection()
    assert not bad.success and "OAuth token request failed (401)" in bad.message and "wrong-SECRET" not in bad.message


def test_chat_and_meeting_with_token_reissue(zoom):
    m, st = zoom
    a = _a()
    assert a.send_message("chan-1", MSG) == "chat-1"
    st["expired"].add("ztok1")
    out = a.schedule_meeting(MeetingRequest(subject="Risk committee", body="Q4", duration_minutes=45,
                                            start_at=datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc),
                                            attendee_emails=["cro@bank.example"]))
    assert out["meeting_id"] == 8812 and out["join_url"] == "https://zoom.us/j/8812"
    body = m.requests_to(f"/v2/users/{USER}/meetings")[-1].json
    assert body["type"] == 2 and body["start_time"] == "2026-12-01T09:00:00Z" and body["settings"]["auto_recording"] == "cloud"
    assert st["issued"] == ["ztok1", "ztok2"]


def test_recordings_follow_next_page_token_within_a_month(zoom):
    m, _ = zoom
    recs = _a().list_recent_recordings(since=datetime.now(timezone.utc) - timedelta(days=90))
    assert [r["recording_id"] for r in recs] == ["U1==", "U2=="]
    assert recs[0]["ended_at"] == "2026-11-20T10:00:00Z" and recs[0]["download_url"] == "https://zoom.us/rec/download/1a"
    assert len(m.requests_to(f"/v2/users/{USER}/recordings")) == 2  # 90-day ask clamped to Zoom's one-month window


def test_server_error_is_clean(zoom):
    _, st = zoom
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"list recordings failed \(500\)"):
        _a().list_recent_recordings()
