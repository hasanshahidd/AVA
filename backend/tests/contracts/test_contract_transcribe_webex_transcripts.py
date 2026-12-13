"""Contract: Webex meeting transcripts (developer.webex.com/docs/api/v1/meeting-transcripts). Bearer token.
GET /v1/people/me; GET /v1/meetingTranscripts?from&to&max (from..to at most 30 days) paged by
`Link: <...>; rel="next"`; GET /v1/meetingTranscripts/{id}/download?format=vtt. 401 for a bad token."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timedelta, timezone

import pytest

from grc.modules.connectors.providers.webex_transcripts import WebexTranscriptsAdapter
from tests.vendor_mock import VendorMock, bearer

TOKEN = "webext-SECRET"
API = "https://webexapis.com/v1"
VTT = "WEBVTT\n\n1\n00:00:00.000 --> 00:00:03.000\nAna Lee: Opening the risk committee.\n"


def _dt(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _item(n, status="available"):
    return {"id": f"wt{n}", "meetingId": f"m{n}", "meetingTopic": f"Risk committee {n}", "status": status,
            "startTime": "2026-11-20T09:00:00Z", "endTime": "2026-11-20T10:05:00Z", "siteUrl": "bank.webex.com"}


@pytest.fixture()
def webex(monkeypatch):
    st = {"fail": False}
    m = VendorMock("webexapis.com")
    auth = bearer(TOKEN)

    def listing(r):
        if st["fail"]:
            return 500, {"message": "Internal error", "trackingId": "t"}
        if (_dt(r.query["to"]) - _dt(r.query["from"])).days > 30:
            return 400, {"message": "The interval between from and to must be within 30 days."}
        if r.query.get("cursor") == "c2":
            return {"items": [_item(3)]}
        nxt = f'<{API}/meetingTranscripts?from={r.query["from"]}&to={r.query["to"]}&max={r.query["max"]}&cursor=c2>; rel="next"'
        return 200, {"items": [_item(1), _item(2, status="deleted")]}, {"Link": nxt}

    m.route("GET", "/v1/people/me", auth=auth, reply={"id": "p1", "displayName": "Board Sec", "emails": ["sec@bank.example"]})
    m.route("GET", "/v1/meetingTranscripts", auth=auth, query={"cursor", "meetingId", "hostEmail", "siteUrl"},
            required={"from", "to", "max"}, reply=listing)
    m.route("GET", r"/v1/meetingTranscripts/wt\d/download", auth=auth, required={"format"},
            reply=lambda r: (200, VTT.encode()) if r.query["format"] == "vtt" else (400, {"message": "bad format"}))
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(token=TOKEN):
    return WebexTranscriptsAdapter(console_url=None, credentials={"access_token": token}, config={})


def test_test_connection_and_bad_token(webex):
    assert _a().test_connection().details == {"user": "sec@bank.example", "display_name": "Board Sec"}
    bad = _a("wrong-SECRET").test_connection()
    assert not bad.success and "authentication rejected (401)" in bad.message and "wrong-SECRET" not in bad.message


def test_fetch_follows_link_skips_unavailable_and_maps(webex):
    m, _ = webex
    out = _a().fetch_transcripts(since=datetime.now(timezone.utc) - timedelta(days=90))
    assert [t.source_id for t in out] == ["wt1", "wt3"]  # a 90-day gap is read in 30-day windows, never cut
    t = out[0]
    assert t.title == "Risk committee 1" and t.duration_minutes == 65 and t.attendees == ["Ana Lee"]
    assert t.transcript_markdown == "**Ana Lee:**\nOpening the risk committee."
    windows = {(r.query["from"], r.query["to"]) for r in m.requests_to("/v1/meetingTranscripts") if "cursor" not in r.query}
    assert len(windows) in (3, 4) and all((_dt(b) - _dt(a)).days <= 30 for a, b in windows)
    assert t.raw["speaker_count"] == 1 and t.raw["meetingTopic"] == "Risk committee 1" and "vttDownloadLink" not in t.raw


def test_server_error_is_clean(webex):
    _, st = webex
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"list transcripts failed \(500\)"):
        _a().fetch_transcripts()
