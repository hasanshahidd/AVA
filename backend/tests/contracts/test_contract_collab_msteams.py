"""Contract: Microsoft Teams via Microsoft Graph v1.0 + a Teams Workflows webhook.
Token: POST login.microsoftonline.com/{tenant}/oauth2/v2.0/token (form, client_credentials).
GET /organization; POST /teams/{team}/channels/{channel}/messages {body};
POST /users/{organiser}/onlineMeetings {subject, startDateTime, endDateTime};
GET /users/{u}/onlineMeetings/getAllRecordings(meetingOrganizerUserId='{u}',startDateTime=...) paged by
@odata.nextLink. Graph answers 401 for an expired token. Workflows webhook: POST .../invoke?sig=... -> 202."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest

from grc.modules.connectors.base import CollabMessage, MeetingRequest
from grc.modules.connectors.providers.msteams import MsTeamsAdapter
from tests.vendor_mock import VendorMock, query_key

TENANT, CID, SECRET, ORG = "t-1111", "cid-2222", "teams-SECRET", "11111111-aaaa"
GRAPH = "https://graph.microsoft.com/v1.0"
HOOK = "https://prod-12.westeurope.logic.azure.com/workflows/w1/triggers/manual/paths/invoke"
MSG = CollabMessage(title="Critical CVE on web01", body_markdown="CVE-2024-6387 <b>exploitable</b>",
                    severity="critical", link_url="https://caiva.example/vulns/7")
REC_PATH = (rf"/v1\.0/users/{ORG}/onlineMeetings/getAllRecordings\(meetingOrganizerUserId='{ORG}',"
            r"startDateTime=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\)")


@pytest.fixture()
def graph(monkeypatch):
    st = {"issued": [], "expired": set(), "fail": False, "posts": []}
    m = VendorMock("login.microsoftonline.com", "graph.microsoft.com", "prod-12.westeurope.logic.azure.com")

    def token(r):
        if r.form.get("client_id") != CID or r.form.get("client_secret") != SECRET:
            return 401, {"error": "invalid_client", "error_description": f"AADSTS7000215: Invalid client secret {r.form.get('client_secret')}"}
        st["issued"].append(f"tok{len(st['issued']) + 1}")
        return {"token_type": "Bearer", "expires_in": 3599, "access_token": st["issued"][-1]}

    def live(r):
        h = r.headers.get("authorization", "")
        return h.startswith("Bearer ") and h[7:] in st["issued"] and h[7:] not in st["expired"]

    def post(r):
        if st["fail"]:
            return 503, {"error": {"code": "ServiceUnavailable"}}
        if r.json["body"].get("contentType") != "html":
            return 400, {"error": {"code": "BadRequest"}}
        st["posts"].append(r.json)
        return 201, {"id": f"msg{len(st['posts'])}", "body": r.json["body"]}

    def recordings(r):
        if r.query.get("$skiptoken") == "p2":
            return {"value": [{"id": "R2", "meetingId": "MT2", "createdDateTime": "2026-11-21T09:00:00Z",
                               "endDateTime": "2026-11-21T09:40:00Z", "recordingContentUrl": f"{GRAPH}/r2/content"}]}
        return {"value": [{"id": "R1", "meetingId": "MT1", "createdDateTime": "2026-11-20T09:00:00Z",
                           "endDateTime": "2026-11-20T10:00:00Z", "recordingContentUrl": f"{GRAPH}/r1/content"}],
                "@odata.nextLink": f"{GRAPH}/users/{ORG}/onlineMeetings/getAllRecordings(meetingOrganizerUserId='{ORG}',startDateTime=2026-11-19T00:00:00Z)?$skiptoken=p2"}

    m.route("POST", f"/{TENANT}/oauth2/v2.0/token",
            form={"grant_type": "client_credentials", "scope": "https://graph.microsoft.com/.default"}, reply=token)
    m.route("GET", "/v1.0/organization", auth=live, reply={"value": [{"id": TENANT, "displayName": "Bank plc"}]})
    m.route("POST", "/v1.0/teams/T1/channels/C1/messages", auth=live, json={"body"}, reply=post)
    m.route("POST", f"/v1.0/users/{ORG}/onlineMeetings", auth=live, json={"subject", "startDateTime", "endDateTime"},
            reply=lambda r: (201, {"id": "OM1", "joinWebUrl": "https://teams.microsoft.com/l/meetup-join/1",
                                   "subject": r.json["subject"]}))
    m.route("GET", REC_PATH, auth=live, query={"$skiptoken"}, reply=recordings)
    m.route("POST", "/workflows/w1/triggers/manual/paths/invoke", auth=query_key("sig", "HOOK-SECRET"),
            query={"api-version", "sp", "sv", "sig"}, json={"type", "attachments"}, reply=(202, None))
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(secret=SECRET, **creds):
    return MsTeamsAdapter(console_url=None, credentials={"client_id": CID, "client_secret": secret, **creds},
                          config={"ms_tenant_id": TENANT, "team_id": "T1", "organiser_user_id": ORG})


def test_test_connection_and_bad_secret(graph):
    ok = _a().test_connection()
    assert ok.success and ok.server_version == "Bank plc"
    bad = _a("wrong-SECRET").test_connection()
    assert not bad.success and "invalid_client" in bad.message and "wrong-SECRET" not in bad.message


def test_channel_post_reissues_an_expired_token_once(graph):
    m, st = graph
    a = _a()
    assert a.send_message("C1", MSG) == "msg1"
    st["expired"].add("tok1")  # Graph revokes / expires the cached token
    assert a.send_message("C1", MSG) == "msg2"
    assert st["issued"] == ["tok1", "tok2"] and len(m.requests_to(f"/{TENANT}/oauth2/v2.0/token")) == 2
    assert "&lt;b&gt;exploitable" in st["posts"][0]["body"]["content"] and st["posts"][0]["importance"] == "high"


def test_meeting_and_paged_recordings(graph):
    a = _a()
    out = a.schedule_meeting(MeetingRequest(subject="Risk committee", body="Q4", duration_minutes=30,
                                            start_at=datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc),
                                            attendee_emails=["cro@bank.example"]))
    assert out["meeting_id"] == "OM1" and out["join_url"].startswith("https://teams.microsoft.com/")
    recs = a.list_recent_recordings(since=datetime(2026, 11, 19, tzinfo=timezone.utc))
    assert [r["recording_id"] for r in recs] == ["R1", "R2"]
    raw = recs[1].pop("raw")  # the whole callRecording, minus the organiser
    assert recs[1] == {"recording_id": "R2", "subject": None, "meeting_id": "MT2", "started_at": "2026-11-21T09:00:00Z",
                       "ended_at": "2026-11-21T09:40:00Z", "download_url": f"{GRAPH}/r2/content"}
    assert raw["id"] == "R2" and "meetingOrganizer" not in raw


def test_webhook_posts_adaptive_card(graph):
    m, _ = graph
    url = f"{HOOK}?api-version=2016-06-01&sp=%2Ftriggers%2Fmanual%2Frun&sv=1.0&sig=HOOK-SECRET"
    assert _a(webhook_url=url).send_message("", MSG) == "webhook"
    card = m.requests_to("/workflows/w1/triggers/manual/paths/invoke")[0].json["attachments"][0]
    assert card["contentType"] == "application/vnd.microsoft.card.adaptive"
    assert card["content"]["actions"][0]["url"] == MSG.link_url
    with pytest.raises(RuntimeError, match="authentication rejected"):
        _a(webhook_url=url.replace("HOOK-SECRET", "stale")).send_message("", MSG)


def test_server_error_is_clean(graph):
    _, st = graph
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"send_message failed \(503\)"):
        _a().send_message("C1", MSG)
