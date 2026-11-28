"""Contract: Zoom cloud-recording transcripts (developers.zoom.us/docs/api/meetings/#tag/cloud-recording).
S2S OAuth token (POST zoom.us/oauth/token?grant_type=account_credentials&account_id, Basic client creds);
GET /v2/users/{user}; GET /v2/users/{user}/recordings?from&to&page_size[&next_page_token] (one-month range,
page_size at most 300); recording_files[file_type=TRANSCRIPT].download_url serves WebVTT with the bearer
token. Zoom answers 401 {"code":124} for an expired token."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import date, datetime, timedelta, timezone

import pytest

from grc.modules.connectors.providers.zoom_transcripts import ZoomTranscriptsAdapter
from tests.vendor_mock import VendorMock, basic

ACCOUNT, CID, SECRET, USER = "acc-1", "cid-2", "zoomt-SECRET", "board-sec@bank.example"
VTT = {"m1": "WEBVTT\n\n1\n00:00:01.000 --> 00:00:04.000\nAna Lee: Minutes of the last meeting approved.\n\n"
             "2\n00:00:05.000 --> 00:00:07.000\nBob: Seconded.\n",
       "m2": "WEBVTT\n\n1\n00:00:01.000 --> 00:00:03.000\nCara: Audit findings closed.\n"}


def _meeting(n, uuid, start, files):
    return {"uuid": uuid, "id": 100 + n, "topic": f"Board risk {n}", "start_time": start, "duration": 50,
            "recording_files": files}


@pytest.fixture()
def zoom(monkeypatch):
    st = {"issued": [], "expired": set(), "fail": False}
    m = VendorMock("zoom.us", "api.zoom.us")

    def token(r):
        if r.query.get("grant_type") != "account_credentials" or r.query.get("account_id") != ACCOUNT:
            return 400, {"error": "invalid_request"}
        st["issued"].append(f"ztok{len(st['issued']) + 1}")
        return {"access_token": st["issued"][-1], "token_type": "bearer", "expires_in": 3599}

    def live(r):
        h = r.headers.get("authorization", "")
        return h.startswith("Bearer ") and h[7:] in st["issued"] and h[7:] not in st["expired"]

    def recordings(r):
        if st["fail"]:
            return 500, {"code": 500, "message": "Internal error"}
        frm, to = date.fromisoformat(r.query["from"]), date.fromisoformat(r.query["to"])
        if frm > to or (to - frm).days > 31 or int(r.query["page_size"]) > 300:
            return 400, {"code": 300, "message": "Invalid range or page_size"}
        if r.query.get("next_page_token") == "np2":
            return {"next_page_token": "", "meetings": [_meeting(2, "U2==", "2026-11-21T09:00:00Z", [
                {"id": "f2", "file_type": "TRANSCRIPT", "download_url": "https://zoom.us/rec/download/m2",
                 "recording_end": "2026-11-21T09:40:00Z"}])]}
        return {"next_page_token": "np2", "meetings": [
            _meeting(1, "U1==", "2026-11-20T09:00:00Z", [
                {"id": "f0", "file_type": "MP4", "download_url": "https://zoom.us/rec/download/mp4"},
                {"id": "f1", "file_type": "TRANSCRIPT", "download_url": "https://zoom.us/rec/download/m1",
                 "recording_end": "2026-11-20T09:50:00Z"}]),
            _meeting(3, "U3==", "2026-11-20T15:00:00Z", [{"id": "f3", "file_type": "MP4",
                                                         "download_url": "https://zoom.us/rec/download/mp4b"}])]}

    m.route("POST", "/oauth/token", auth=basic(CID, SECRET), required={"grant_type", "account_id"}, reply=token)
    m.route("GET", f"/v2/users/{USER}/recordings", auth=live, query={"next_page_token", "mc", "trash"},
            required={"from", "to", "page_size"}, reply=recordings)
    m.route("GET", f"/v2/users/{USER}", auth=live, reply={"id": "zu1", "email": USER, "account_id": ACCOUNT})
    m.route("GET", r"/rec/download/(m\d)", auth=live, reply=lambda r: (200, VTT[r.match.group(1)].encode()))
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(secret=SECRET):
    return ZoomTranscriptsAdapter(console_url=None, credentials={"client_id": CID, "client_secret": secret},
                                  config={"zoom_account_id": ACCOUNT, "recording_user": USER})


def test_test_connection_and_bad_secret(zoom):
    assert _a().test_connection().details == {"user": USER, "account_id": ACCOUNT}
    bad = _a("wrong-SECRET").test_connection()
    assert not bad.success and "(401)" in bad.message and "wrong-SECRET" not in bad.message


def test_fetch_pages_downloads_vtt_and_reissues_token(zoom):
    m, st = zoom
    a = _a()
    a.test_connection()
    st["expired"].add("ztok1")  # the hour-long S2S token lapses mid-sync
    out = a.fetch_transcripts(since=datetime.now(timezone.utc) - timedelta(days=3))
    assert [t.source_id for t in out] == ["U1==", "U2=="] and st["issued"] == ["ztok1", "ztok2"]
    t = out[0]
    assert t.title == "Board risk 1" and t.duration_minutes == 50 and t.attendees == ["Ana Lee", "Bob"]
    assert t.started_at == datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc)
    assert t.ended_at == datetime(2026, 11, 20, 9, 50, tzinfo=timezone.utc)
    assert t.transcript_markdown == "**Ana Lee:**\nMinutes of the last meeting approved.\n\n**Bob:**\nSeconded."
    assert len(m.requests_to(r"/rec/download/m\d")) == 2  # MP4 files are never downloaded


def test_server_error_is_clean(zoom):
    _, st = zoom
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"list recordings failed \(500\)"):
        _a().fetch_transcripts()
