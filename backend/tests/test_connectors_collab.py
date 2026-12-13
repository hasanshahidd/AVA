"""Collaboration connectors: Slack, Webex, Mattermost, Rocket.Chat, SMTP email
(new) plus the fixed Microsoft Teams / Zoom / Office 365 adapters. Offline:
HTTP via tests/_connector_fakes.FakeHTTP, SMTP via a fake smtplib class."""
import smtplib
from datetime import datetime, timezone

import pytest

from grc.modules.connectors.base import CollabMessage, MeetingRequest
from grc.modules.connectors.providers.mattermost import MattermostAdapter
from grc.modules.connectors.providers.msteams import MsTeamsAdapter
from grc.modules.connectors.providers.office365 import Office365Adapter
from grc.modules.connectors.providers.rocketchat import RocketChatAdapter
from grc.modules.connectors.providers.slack import SlackAdapter
from grc.modules.connectors.providers.smtp_email import SmtpEmailAdapter, build_invite
from grc.modules.connectors.providers.webex import WebexAdapter
from grc.modules.connectors.providers.zoom import ZoomAdapter
from grc.modules.connectors.providers import mattermost, msteams, office365, rocketchat, slack, smtp_email, webex, zoom

from tests._connector_fakes import FakeHTTP, FakeResp

SECRET = "s3cr3t-token-value"
MSG = CollabMessage(title="Critical CVE on web01", body_markdown="CVE-2024-6387 <b>exploitable</b>",
                    severity="critical", link_url="https://caiva.example/vulns/7")
MEETING = MeetingRequest(subject="Risk committee", body="Q4 review; quorum, please",
                         start_at=datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc), duration_minutes=45,
                         attendee_emails=["ceo@bank.example", "cro@bank.example"])


@pytest.fixture()
def fake(monkeypatch):
    return FakeHTTP(monkeypatch)


def test_metas_are_collab_not_beta_and_secrets_marked():
    for mod, secret_keys in ((slack, {"bot_token"}), (webex, {"access_token"}),
                             (mattermost, {"access_token"}), (rocketchat, {"auth_token", "user_id"}),
                             (smtp_email, {"password", "username"}), (msteams, {"client_secret", "webhook_url"})):
        meta = mod.META
        assert meta.category == "collab" and meta.beta is False and meta.docs_url
        creds = {f.key for f in meta.fields if f.is_credential}
        assert secret_keys <= creds
        for f in meta.fields:
            if f.kind == "password":
                assert f.is_credential
    for mod in (zoom, office365, msteams):
        assert "Beta" not in (mod.__doc__ or "")


# ── Slack ─────────────────────────────────────────────────────────────

def _slack(**cfg):
    return SlackAdapter(console_url=None, credentials={"bot_token": SECRET}, config=cfg)


def test_slack_test_connection(fake):
    fake.add("POST", "/api/auth.test", json={"ok": True, "team": "Bank", "user": "caiva"})
    r = _slack().test_connection()
    assert r.success and r.server_version == "Bank"
    _, kw = fake.last("POST", "auth.test")
    assert kw["headers"]["Authorization"] == f"Bearer {SECRET}"


def test_slack_bad_token_is_clean_failure(fake):
    fake.add("POST", "/api/auth.test", json={"ok": False, "error": "invalid_auth"})
    r = _slack().test_connection()
    assert not r.success and "authentication rejected" in r.message and SECRET not in r.message


def test_slack_send_message(fake):
    fake.add("POST", "/api/chat.postMessage", json={"ok": True, "ts": "1700000000.0001"})
    assert _slack().send_message("C123", MSG) == "1700000000.0001"
    _, kw = fake.last("POST", "chat.postMessage")
    body = kw["json"]
    assert body["channel"] == "C123" and "Critical CVE" in body["text"]
    assert body["blocks"][0]["text"]["type"] == "mrkdwn" and "<https://caiva.example/vulns/7|" in body["blocks"][0]["text"]["text"]


def test_slack_ok_false_raises_and_no_meetings(fake):
    fake.add("POST", "/api/chat.postMessage", json={"ok": False, "error": "channel_not_found"})
    with pytest.raises(RuntimeError, match="channel_not_found"):
        _slack().send_message("C404", MSG)
    with pytest.raises(RuntimeError, match="no meeting-scheduling API"):
        _slack().schedule_meeting(MEETING)
    assert _slack().list_recent_recordings() == []


# ── Webex ─────────────────────────────────────────────────────────────

def _webex(**cfg):
    return WebexAdapter(console_url=None, credentials={"access_token": SECRET}, config=cfg)


def test_webex_test_connection_and_auth_failure(fake):
    fake.add("GET", "/v1/people/me", json={"id": "P1", "displayName": "CAIVA Bot", "orgId": "O1"})
    r = _webex().test_connection()
    assert r.success and r.server_version == "CAIVA Bot"
    fake.routes.clear()
    fake.add("GET", "/v1/people/me", status=401, json={"message": "invalid token"})
    r = _webex().test_connection()
    assert not r.success and "authentication rejected (401)" in r.message and SECRET not in r.message


def test_webex_send_message_and_schedule_meeting(fake):
    fake.add("POST", "/v1/messages", json={"id": "M1"})
    fake.add("POST", "/v1/meetings", json={"id": "MT1", "webLink": "https://bank.webex.com/m/abc"})
    assert _webex().send_message("R1", MSG) == "M1"
    _, kw = fake.last("POST", "/v1/messages")
    assert kw["json"]["roomId"] == "R1" and "**Critical CVE on web01**" in kw["json"]["markdown"]
    out = _webex(host_email="sec@bank.example").schedule_meeting(MEETING)
    assert out == {"join_url": "https://bank.webex.com/m/abc", "meeting_id": "MT1", "raw": out["raw"]}
    _, kw = fake.last("POST", "/v1/meetings")
    assert kw["json"]["start"] == "2026-12-01T09:00:00Z" and kw["json"]["end"] == "2026-12-01T09:45:00Z"
    assert kw["json"]["invitees"] == [{"email": "ceo@bank.example"}, {"email": "cro@bank.example"}]
    assert kw["json"]["hostEmail"] == "sec@bank.example"


def test_webex_recordings_mapping(fake):
    fake.add("GET", "/v1/recordings", json={"items": [{
        "id": "REC1", "topic": "Risk committee", "meetingId": "MT1",
        "timeRecorded": "2026-11-20T09:00:00Z", "durationSeconds": 1800,
        "downloadUrl": "https://bank.webex.com/dl", "playbackUrl": "https://bank.webex.com/play"}]})
    recs = _webex().list_recent_recordings(since=datetime(2026, 11, 19))
    assert recs[0]["recording_id"] == "REC1" and recs[0]["download_url"] == "https://bank.webex.com/dl"
    assert recs[0]["ended_at"].startswith("2026-11-20T09:30:00")
    url, kw = fake.last("GET", "/v1/recordings")
    assert kw["params"]["from"] == "2026-11-19T00:00:00Z"


# ── Mattermost ────────────────────────────────────────────────────────

def _mm(url="https://mm.bank.example"):
    return MattermostAdapter(console_url=url, credentials={"access_token": SECRET}, config={})


def test_mattermost_test_connection_and_failures(fake):
    fake.add("GET", "/api/v4/users/me", json={"id": "U1", "username": "caiva-bot"}, headers={"X-Version-Id": "9.11"})
    r = _mm().test_connection()
    assert r.success and r.details["username"] == "caiva-bot" and r.server_version == "9.11"
    fake.routes.clear()
    fake.add("GET", "/api/v4/users/me", status=401, json={"message": "Invalid or expired session"})
    r = _mm().test_connection()
    assert not r.success and "authentication rejected" in r.message and SECRET not in r.message
    bad = _mm("ftp://mm.bank.example").test_connection()
    assert not bad.success and "http(s)" in bad.message


def test_mattermost_send_message(fake):
    fake.add("POST", "/api/v4/posts", status=201, json={"id": "POST1"})
    assert _mm().send_message("CH1", MSG) == "POST1"
    url, kw = fake.last("POST", "/posts")
    assert url == "https://mm.bank.example/api/v4/posts"
    assert kw["json"]["channel_id"] == "CH1" and kw["json"]["message"].startswith("#### Critical CVE")
    with pytest.raises(RuntimeError, match="no meeting-scheduling API"):
        _mm().schedule_meeting(MEETING)


# ── Rocket.Chat ───────────────────────────────────────────────────────

def _rc():
    return RocketChatAdapter(console_url="https://chat.bank.example",
                             credentials={"auth_token": SECRET, "user_id": "UID1"}, config={})


def test_rocketchat_test_connection_and_auth_failure(fake):
    fake.add("GET", "/api/v1/me", json={"_id": "UID1", "username": "caiva"})
    r = _rc().test_connection()
    assert r.success and r.details["username"] == "caiva"
    _, kw = fake.last("GET", "/me")
    assert kw["headers"]["X-Auth-Token"] == SECRET and kw["headers"]["X-User-Id"] == "UID1"
    fake.routes.clear()
    fake.add("GET", "/api/v1/me", status=401, json={"status": "error", "message": "You must be logged in"})
    r = _rc().test_connection()
    assert not r.success and "authentication rejected" in r.message and SECRET not in r.message


def test_rocketchat_send_message_room_vs_channel(fake):
    fake.add("POST", "/api/v1/chat.postMessage", json={"success": True, "message": {"_id": "MSG1"}})
    assert _rc().send_message("#security", MSG) == "MSG1"
    assert fake.last("POST", "chat.postMessage")[1]["json"]["channel"] == "#security"
    _rc().send_message("GENERALROOMID", MSG)
    assert fake.last("POST", "chat.postMessage")[1]["json"]["roomId"] == "GENERALROOMID"


# ── SMTP email ────────────────────────────────────────────────────────

class FakeSMTP:
    instances = []
    reject_login = False

    def __init__(self, host, port, timeout=None, context=None):
        self.host, self.port, self.timeout = host, port, timeout
        self.log, self.sent = [], []
        FakeSMTP.instances.append(self)

    def ehlo(self):
        self.log.append("ehlo")

    def starttls(self, context=None):
        self.log.append("starttls")

    def login(self, user, pwd):
        if FakeSMTP.reject_login:
            raise smtplib.SMTPAuthenticationError(535, b"5.7.8 Authentication failed")
        self.log.append(("login", user))

    def noop(self):
        return 250, b"OK"

    def send_message(self, msg, to_addrs=None):
        self.sent.append((msg, to_addrs))

    def quit(self):
        self.log.append("quit")


@pytest.fixture()
def smtp(monkeypatch):
    FakeSMTP.instances, FakeSMTP.reject_login = [], False
    from grc.modules.connectors.providers import smtp_email
    monkeypatch.setattr(smtp_email, "_PinnedSMTP", FakeSMTP)  # the adapter's guarded SMTP classes
    monkeypatch.setattr(smtp_email, "_PinnedSMTPSSL", FakeSMTP)
    return FakeSMTP


def _mail(**cfg):
    config = {"smtp_host": "smtp.bank.example", "from_address": "caiva@bank.example", **cfg}
    return SmtpEmailAdapter(console_url=None, credentials={"username": "caiva", "password": SECRET}, config=config)


def test_smtp_test_connection_starttls_login(smtp):
    r = _mail().test_connection()
    assert r.success and r.details == {"host": "smtp.bank.example", "port": 587, "security": "starttls"}
    s = smtp.instances[0]
    assert s.timeout and s.log == ["ehlo", "starttls", "ehlo", ("login", "caiva"), "quit"]


def test_smtp_auth_failure_is_clean(smtp):
    smtp.reject_login = True
    r = _mail().test_connection()
    assert not r.success and "authentication rejected (535)" in r.message and SECRET not in r.message
    assert not _mail(security="tls13").test_connection().success


def test_smtp_send_message_escapes_html(smtp):
    msg_id = _mail().send_message("a@bank.example, b@bank.example", MSG)
    msg, to = smtp.instances[-1].sent[0]
    assert to == ["a@bank.example", "b@bank.example"] and msg["Message-ID"] == msg_id
    html_part = msg.get_body(preferencelist=("html",)).get_content()
    assert "&lt;b&gt;exploitable&lt;/b&gt;" in html_part and "<b>exploitable" not in html_part
    with pytest.raises(RuntimeError, match="invalid recipient"):
        _mail().send_message("evil@x.example\r\nBcc: all@bank.example", MSG)


def test_smtp_schedule_meeting_sends_ical_request(smtp):
    out = _mail(security="ssl").schedule_meeting(MEETING)
    assert out["join_url"] is None and out["meeting_id"].endswith("@caiva")
    assert smtp.instances[-1].port == 465
    msg, to = smtp.instances[-1].sent[0]
    assert to == ["ceo@bank.example", "cro@bank.example"]
    cal = next(p for p in msg.walk() if p.get_content_type() == "text/calendar")
    assert cal.get_param("method") == "REQUEST"
    ics = cal.get_content()
    for line in ("METHOD:REQUEST", f"UID:{out['meeting_id']}", "DTSTART:20261201T090000Z",
                 "DTEND:20261201T094500Z", "ORGANIZER:mailto:caiva@bank.example",
                 "DESCRIPTION:Q4 review\\; quorum\\, please"):
        assert line in ics


def test_ical_folds_long_lines():
    ics = build_invite(uid="u@caiva", organizer="o@x.example", attendees=[], subject="é" * 100,
                       description="", start=datetime(2026, 1, 1), minutes=30)
    for line in ics.split("\r\n"):
        assert len(line.encode("utf-8")) <= 75


# ── Microsoft Teams (fixed) ───────────────────────────────────────────

def _teams(creds=None, **cfg):
    return MsTeamsAdapter(console_url=None, credentials={"client_id": "c", "client_secret": SECRET, **(creds or {})},
                          config={"ms_tenant_id": "t", **cfg},
                          oauth_tokens={"access_token": "tok", "expires_at": 9999999999})


def test_teams_webhook_posts_adaptive_card(fake):
    fake.add("POST", "logic.azure.com", status=202, text="")
    assert _teams({"webhook_url": "https://prod.westeurope.logic.azure.com/workflows/x"}).send_message("ignored", MSG) == "webhook"
    _, kw = fake.last("POST", "logic.azure.com")
    att = kw["json"]["attachments"][0]
    assert att["contentType"] == "application/vnd.microsoft.card.adaptive"
    assert att["content"]["body"][0]["color"] == "Attention"
    assert att["content"]["actions"][0]["url"] == MSG.link_url


def test_teams_graph_post_escapes_html(fake):
    fake.add("POST", "/teams/T1/channels/C1/messages", status=201, json={"id": "GM1"})
    assert _teams(team_id="T1").send_message("C1", MSG) == "GM1"
    body = fake.last("POST", "/messages")[1]["json"]["body"]["content"]
    assert "&lt;b&gt;exploitable" in body


def test_teams_recordings_use_get_all_recordings(fake):
    fake.add("GET", "getAllRecordings", json={"value": [{
        "id": "R1", "meetingId": "MT1", "createdDateTime": "2026-11-20T09:00:00Z",
        "endDateTime": "2026-11-20T10:00:00Z", "recordingContentUrl": "https://graph.microsoft.com/v1.0/x/content"}]})
    recs = _teams(organiser_user_id="11111111-2222").list_recent_recordings(since=datetime(2026, 11, 19))
    assert recs == [{"recording_id": "R1", "subject": None, "meeting_id": "MT1",
                     "started_at": "2026-11-20T09:00:00Z", "ended_at": "2026-11-20T10:00:00Z",
                     "download_url": "https://graph.microsoft.com/v1.0/x/content",
                     "raw": {"id": "R1", "meetingId": "MT1", "createdDateTime": "2026-11-20T09:00:00Z",
                             "endDateTime": "2026-11-20T10:00:00Z",
                             "recordingContentUrl": "https://graph.microsoft.com/v1.0/x/content"}}]
    url, _ = fake.last("GET", "getAllRecordings")
    assert "/users/11111111-2222/onlineMeetings/getAllRecordings(meetingOrganizerUserId='11111111-2222'," in url
    assert "startDateTime=2026-11-19T00:00:00Z" in url
    assert _teams().list_recent_recordings() == []  # organiser not configured → skipped, no call


# ── Zoom (fixed) ──────────────────────────────────────────────────────

def _zoom(**cfg):
    return ZoomAdapter(console_url=None, credentials={"client_id": "c", "client_secret": SECRET},
                       config={"zoom_account_id": "acc", **cfg},
                       oauth_tokens={"access_token": "tok", "expires_at": 9999999999})


def test_zoom_targets_organiser_not_me(fake):
    fake.add("POST", "/meetings", status=201, json={"id": 123, "join_url": "https://zoom.us/j/123"})
    fake.add("GET", "/v2/users/sec@bank.example/recordings", json={"meetings": [{"uuid": "U1", "topic": "Risk", "start_time": "2026-11-20T09:00:00Z",
                                                       "recording_files": [{"download_url": "https://zoom.us/rec/1",
                                                                            "recording_end": "2026-11-20T10:00:00Z"}]}]})
    fake.add("GET", "/v2/users/sec@bank.example", json={"account_id": "acc"})
    z =_zoom(organiser_email="sec@bank.example")
    assert z.test_connection().success
    assert z.schedule_meeting(MEETING)["join_url"] == "https://zoom.us/j/123"
    url, kw = fake.last("POST", "/meetings")
    assert "/users/sec@bank.example/meetings" in url and kw["json"]["start_time"] == "2026-12-01T09:00:00Z"
    recs = z.list_recent_recordings()
    assert recs[0]["ended_at"] == "2026-11-20T10:00:00Z" and recs[0]["download_url"] == "https://zoom.us/rec/1"
    assert all("/users/me" not in u for _, u, _ in fake.calls)


def test_zoom_without_organiser_fails_test_cleanly(fake):
    r = _zoom().test_connection()
    assert not r.success and "organiser" in r.message and not fake.calls


# ── Office 365 (fixed) ────────────────────────────────────────────────

def test_office365_send_mail_escapes_html(fake):
    fake.add("POST", "/sendMail", status=202, text="")
    a = Office365Adapter(console_url=None, credentials={"client_id": "c", "client_secret": SECRET},
                         config={"ms_tenant_id": "t", "notification_sender_upn": "caiva@bank.example"},
                         oauth_tokens={"access_token": "tok", "expires_at": 9999999999})
    assert a.send_message("ciso@bank.example", MSG) == "mailto:ciso@bank.example"
    content = fake.last("POST", "/sendMail")[1]["json"]["message"]["body"]["content"]
    assert "&lt;b&gt;" in content and "View in CAIVA" in content
