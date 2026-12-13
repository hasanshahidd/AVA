"""Contract: Teams meeting transcripts via Microsoft Graph v1.0
(learn.microsoft.com/en-us/graph/api/onlinemeeting-getalltranscripts). Client-credentials token;
GET /users/{u}/onlineMeetings/getAllTranscripts(meetingOrganizerUserId='{u}',startDateTime=...) paged by
@odata.nextLink; GET /users/{u}/onlineMeetings/{id} (subject); GET .../transcripts/{tid}/content?$format=text/vtt
serves WebVTT with <v Speaker> voice tags. Graph answers 401 for an expired token."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest

from grc.modules.connectors.providers.msteams_transcripts import MsTeamsTranscriptsAdapter
from tests.vendor_mock import VendorMock

TENANT, CID, SECRET, ORG = "t-1111", "cid-2222", "teamst-SECRET", "22222222-bbbb"
GRAPH = "https://graph.microsoft.com/v1.0"
LIST = (rf"/v1\.0/users/{ORG}/onlineMeetings/getAllTranscripts\(meetingOrganizerUserId='{ORG}',"
        r"startDateTime=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\)")
VTT = ("WEBVTT\n\n00:00:01.000 --> 00:00:03.000\n<v Ana Lee>Quorum confirmed.</v>\n\n"
       "00:00:04.000 --> 00:00:06.000\n<v Bob>Moving to item two.</v>\n")


def _item(n):
    return {"id": f"tr{n}", "meetingId": f"MT{n}", "createdDateTime": f"2026-11-2{n}T09:00:00Z",
            "endDateTime": f"2026-11-2{n}T09:45:00Z", "meetingOrganizer": {"user": {"id": ORG}}}


@pytest.fixture()
def graph(monkeypatch):
    st = {"issued": [], "expired": set(), "fail": False}
    m = VendorMock("login.microsoftonline.com", "graph.microsoft.com")

    def token(r):
        if r.form.get("client_id") != CID or r.form.get("client_secret") != SECRET:
            return 401, {"error": "invalid_client", "error_description": "AADSTS7000215: Invalid client secret."}
        st["issued"].append(f"tok{len(st['issued']) + 1}")
        return {"token_type": "Bearer", "expires_in": 3599, "access_token": st["issued"][-1]}

    def live(r):
        h = r.headers.get("authorization", "")
        return h.startswith("Bearer ") and h[7:] in st["issued"] and h[7:] not in st["expired"]

    def listing(r):
        if st["fail"]:
            return 503, {"error": {"code": "ServiceUnavailable"}}
        if r.query.get("$skiptoken") == "p2":
            return {"value": [_item(2)]}
        nxt = (f"{GRAPH}/users/{ORG}/onlineMeetings/getAllTranscripts(meetingOrganizerUserId='{ORG}',"
               f"startDateTime=2026-11-01T00:00:00Z)?$skiptoken=p2")
        return {"value": [_item(1)], "@odata.nextLink": nxt}

    def content(r):
        if r.query.get("$format") != "text/vtt":
            return 400, {"error": {"code": "BadRequest", "message": "Unsupported format"}}
        return 200, VTT.encode()

    m.route("POST", f"/{TENANT}/oauth2/v2.0/token", form={"grant_type": "client_credentials"}, reply=token)
    m.route("GET", LIST, auth=live, query={"$skiptoken"}, reply=listing)
    m.route("GET", rf"/v1\.0/users/{ORG}/onlineMeetings/MT(\d)/transcripts/tr\d/content", auth=live,
            required={"$format"}, reply=content)
    m.route("GET", rf"/v1\.0/users/{ORG}/onlineMeetings/MT(\d)", auth=live,
            reply=lambda r: {"id": f"MT{r.match.group(1)}", "subject": f"Audit committee {r.match.group(1)}"})
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(secret=SECRET):
    return MsTeamsTranscriptsAdapter(console_url=None, credentials={"client_id": CID, "client_secret": secret},
                                     config={"ms_tenant_id": TENANT, "organiser_user_id": ORG})


def test_test_connection_and_bad_secret(graph):
    assert _a().test_connection().details == {"recent_transcripts": 1}
    bad = _a("wrong-SECRET").test_connection()
    assert not bad.success and "invalid_client" in bad.message and "wrong-SECRET" not in bad.message


def test_fetch_follows_next_link_and_reissues_token(graph):
    m, st = graph
    a = _a()
    a.test_connection()
    st["expired"].add("tok1")
    out = a.fetch_transcripts(since=datetime(2026, 11, 1, tzinfo=timezone.utc))
    assert [t.source_id for t in out] == ["tr1", "tr2"] and st["issued"] == ["tok1", "tok2"]
    t = out[0]
    assert t.title == "Audit committee 1" and t.duration_minutes == 45 and t.attendees == ["Ana Lee", "Bob"]
    assert t.transcript_markdown == "**Ana Lee:**\nQuorum confirmed.\n\n**Bob:**\nMoving to item two."
    assert t.raw == {"meeting_id": "MT1", "transcript_id": "tr1", "createdDateTime": "2026-11-21T09:00:00Z",
                     "endDateTime": "2026-11-21T09:45:00Z", "meeting": {"id": "MT1"}, "speaker_count": 2}


def test_server_error_is_clean(graph):
    _, st = graph
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"list transcripts failed \(503\)"):
        _a().fetch_transcripts()
