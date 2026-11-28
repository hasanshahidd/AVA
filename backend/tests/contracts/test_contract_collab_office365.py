"""Contract: Microsoft 365 mail + calendar via Microsoft Graph v1.0 (application permissions).
Token: POST login.microsoftonline.com/{tenant}/oauth2/v2.0/token (form, client_credentials).
GET /users/{organiser}/calendar (connection test); POST /users/{sender}/sendMail {message, saveToSentItems}
-> 202 no body; POST /users/{organiser}/events {subject, start, end, attendees, isOnlineMeeting} -> 201.
No paginated path: this adapter only pushes (recordings live in the Teams connector)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest

from grc.modules.connectors.base import CollabMessage, MeetingRequest
from grc.modules.connectors.providers.office365 import Office365Adapter
from tests.vendor_mock import VendorMock

TENANT, CID, SECRET = "t-1111", "cid-2222", "o365-SECRET"
ORGANISER, SENDER = "board-sec@bank.example", "caiva-alerts@bank.example"
MSG = CollabMessage(title="Critical CVE on web01", body_markdown="Patch <now>", severity="critical",
                    link_url="https://caiva.example/vulns/7")


@pytest.fixture()
def graph(monkeypatch):
    st = {"issued": [], "expired": set(), "fail": False, "mails": [], "events": []}
    m = VendorMock("login.microsoftonline.com", "graph.microsoft.com")

    def token(r):
        if r.form.get("client_id") != CID or r.form.get("client_secret") != SECRET:
            return 401, {"error": "invalid_client", "error_description": "AADSTS7000215: Invalid client secret."}
        st["issued"].append(f"tok{len(st['issued']) + 1}")
        return {"token_type": "Bearer", "expires_in": 3599, "access_token": st["issued"][-1]}

    def live(r):
        h = r.headers.get("authorization", "")
        return h.startswith("Bearer ") and h[7:] in st["issued"] and h[7:] not in st["expired"]

    def send_mail(r):
        if st["fail"]:
            return 500, {"error": {"code": "ErrorInternalServerError"}}
        msg = r.json["message"]
        if not msg.get("toRecipients") or msg["body"].get("contentType") not in ("HTML", "Text"):
            return 400, {"error": {"code": "ErrorInvalidRecipients"}}
        st["mails"].append(msg)
        return 202, None

    def event(r):
        st["events"].append(r.json)
        return 201, {"id": "EV1", "subject": r.json["subject"],
                     "onlineMeeting": {"joinUrl": "https://teams.microsoft.com/l/meetup-join/ev1"}}

    m.route("POST", f"/{TENANT}/oauth2/v2.0/token",
            form={"grant_type": "client_credentials", "scope": "https://graph.microsoft.com/.default"}, reply=token)
    m.route("GET", f"/v1.0/users/{ORGANISER}/calendar", auth=live, reply={"id": "CAL1", "name": "Calendar"})
    m.route("POST", f"/v1.0/users/{SENDER}/sendMail", auth=live, json={"message"}, reply=send_mail)
    m.route("POST", f"/v1.0/users/{ORGANISER}/events", auth=live,
            json={"subject", "start", "end", "attendees", "isOnlineMeeting"}, reply=event)
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(secret=SECRET):
    return Office365Adapter(console_url=None, credentials={"client_id": CID, "client_secret": secret},
                            config={"ms_tenant_id": TENANT, "organiser_upn": ORGANISER,
                                    "notification_sender_upn": SENDER})


def test_test_connection_and_bad_secret(graph):
    ok = _a().test_connection()
    assert ok.success and ok.details["calendar"] == "Calendar"
    bad = _a("wrong-SECRET").test_connection()
    assert not bad.success and "invalid_client" in bad.message and "wrong-SECRET" not in bad.message


def test_send_mail_and_invite_with_token_reissue(graph):
    m, st = graph
    a = _a()
    assert a.send_message("ciso@bank.example", MSG) == "mailto:ciso@bank.example"
    mail = st["mails"][0]
    assert mail["toRecipients"] == [{"emailAddress": {"address": "ciso@bank.example"}}]
    assert mail["importance"] == "high" and "Patch &lt;now&gt;" in mail["body"]["content"]
    st["expired"].add("tok1")
    out = a.schedule_meeting(MeetingRequest(subject="Risk committee", body="Q4 review", duration_minutes=45,
                                            start_at=datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc),
                                            attendee_emails=["cro@bank.example"]))
    assert out == {"join_url": "https://teams.microsoft.com/l/meetup-join/ev1", "meeting_id": "EV1", "raw": out["raw"]}
    ev = st["events"][0]
    assert ev["start"] == {"dateTime": "2026-12-01T09:00:00", "timeZone": "UTC"}
    assert ev["end"]["dateTime"] == "2026-12-01T09:45:00" and ev["onlineMeetingProvider"] == "teamsForBusiness"
    assert st["issued"] == ["tok1", "tok2"]
    assert a.list_recent_recordings() == []


def test_server_error_is_clean(graph):
    _, st = graph
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"sendMail failed \(500\)"):
        _a().send_message("ciso@bank.example", MSG)
