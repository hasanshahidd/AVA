"""Transcription connectors: Zoom, Teams, Webex, Google Meet, Rev.ai,
AssemblyAI, Speechmatics. Offline (FakeHTTP); payloads follow each vendor's
documented response shape."""
from datetime import datetime, timedelta, timezone

import pytest

from grc.modules.connectors.providers import (
    assemblyai, google_meet, msteams_transcripts, revai, speechmatics, webex_transcripts, zoom_transcripts,
)
from grc.modules.connectors.providers._vtt import parse_vtt, speaker_markdown
from tests._connector_fakes import FakeHTTP, FakeResp

SECRET = "s3cr3t-value"
SINCE = datetime(2026, 11, 1)  # naive UTC, like IntegrationConnection.last_sync_at
MODULES = (zoom_transcripts, msteams_transcripts, webex_transcripts, google_meet, revai, assemblyai, speechmatics)


@pytest.fixture()
def fake(monkeypatch):
    return FakeHTTP(monkeypatch)


def _mk(mod, creds, **cfg):
    return mod.META.adapter_cls(console_url=None, credentials=creds, config=cfg)


def _assert_clean_auth_failure(result):
    assert not result.success
    assert "authentication rejected (401)" in result.message
    assert SECRET not in result.message


# ── shared ──────────────────────────────────────────────────────────

def test_metas_are_complete_and_not_beta():
    for mod in MODULES:
        m = mod.META
        assert m.category == "transcribe" and m.beta is False and not m.internal and m.docs_url
        fields = {f.key: f for f in m.fields}
        assert "committee_id" in fields and fields["committee_id"].is_credential is False
        secrets = [f for f in m.fields if f.kind in ("password", "textarea")]
        assert secrets and all(f.is_credential for f in secrets)


def test_vtt_parser_handles_zoom_teams_and_plain_cues():
    vtt = (
        "WEBVTT\n\nNOTE generated\n\n"
        "1\n00:00:01.000 --> 00:00:03.000\nJane Doe: Opening the meeting.\n\n"
        "2\n00:00:03.000 --> 00:00:05.000\nJane Doe: First item.\n\n"
        "00:00:05.000 --> 00:00:07.000\n<v John Smith>Patch is applied.</v>\n\n"
        "00:00:07.000 --> 00:00:08.000\nno speaker here\n"
    )
    pairs = parse_vtt(vtt)
    assert pairs == [("Jane Doe", "Opening the meeting."), ("Jane Doe", "First item."),
                     ("John Smith", "Patch is applied."), (None, "no speaker here")]
    md = speaker_markdown(pairs)
    assert md.startswith("**Jane Doe:**\nOpening the meeting.\nFirst item.")
    assert "**John Smith:**\nPatch is applied." in md and "**Speaker:**\nno speaker here" in md


# ── Zoom ────────────────────────────────────────────────────────────

ZOOM_VTT = "WEBVTT\n\n1\n00:00:00.000 --> 00:00:04.000\nAli Khan: Risk register reviewed.\n"


def _zoom(**cfg):
    return _mk(zoom_transcripts, {"client_id": "cid", "client_secret": SECRET},
               zoom_account_id="acc", recording_user="sec@bank.com", **cfg)


def test_zoom_connection_ok_and_auth_failure(fake):
    fake.add("POST", "zoom.us/oauth/token", json={"access_token": "tok", "expires_in": 3600})
    fake.add("GET", "/users/sec@bank.com", json={"email": "sec@bank.com", "account_id": "acc"})
    r = _zoom().test_connection()
    assert r.success and r.details["user"] == "sec@bank.com"

    fake.routes.clear()
    fake.add("POST", "zoom.us/oauth/token", status=401, json={"reason": "Invalid client"})
    bad = _zoom().test_connection()
    assert not bad.success and SECRET not in bad.message


def test_zoom_fetch_maps_transcript_files_only(fake):
    fake.add("POST", "zoom.us/oauth/token", json={"access_token": "tok", "expires_in": 3600})
    fake.add("GET", "/users/sec@bank.com/recordings", json={"next_page_token": "", "meetings": [
        {"uuid": "u1==", "id": 81, "topic": "Risk Committee", "start_time": "2026-11-20T10:00:00Z", "duration": 45,
         "recording_files": [
             {"id": "v", "file_type": "MP4", "download_url": "https://zoom.us/rec/download/v"},
             {"id": "t", "file_type": "TRANSCRIPT", "download_url": "https://zoom.us/rec/download/t",
              "recording_start": "2026-11-20T10:00:05Z", "recording_end": "2026-11-20T10:45:00Z"}]},
        {"uuid": "u2==", "id": 82, "topic": "No transcript", "recording_files": [{"file_type": "MP4"}]},
    ]})
    fake.add("GET", "/rec/download/t", text=ZOOM_VTT)
    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=2)
    out = _zoom().fetch_transcripts(since=since)
    assert len(out) == 1
    t = out[0]
    assert (t.source_id, t.title, t.duration_minutes) == ("u1==", "Risk Committee", 45)
    assert t.started_at == datetime(2026, 11, 20, 10, tzinfo=timezone.utc)
    assert t.attendees == ["Ali Khan"] and "**Ali Khan:**\nRisk register reviewed." in t.transcript_markdown
    _, kw = fake.last("GET", "/rec/download/t")
    assert kw["headers"]["Authorization"] == "Bearer tok"
    _, kw = fake.last("GET", "/recordings")
    # since minus a day: transcripts land after the meeting ends
    assert kw["params"]["from"] == (since - timedelta(days=1)).strftime("%Y-%m-%d")


def test_zoom_requires_recording_user(fake):
    fake.add("POST", "zoom.us/oauth/token", json={"access_token": "tok"})
    r = _mk(zoom_transcripts, {"client_id": "c", "client_secret": "s"}, zoom_account_id="a").test_connection()
    assert not r.success and "recording owner" in r.message


# ── Microsoft Teams ─────────────────────────────────────────────────

TEAMS_VTT = "WEBVTT\n\n00:00:00.000 --> 00:00:03.000\n<v Sara Lee>Approve the policy.</v>\n"


def _teams():
    return _mk(msteams_transcripts, {"client_id": "cid", "client_secret": SECRET},
               ms_tenant_id="tid", organiser_user_id="org-1")


def test_teams_connection_ok_and_auth_failure(fake):
    fake.add("POST", "login.microsoftonline.com/tid", json={"access_token": "g", "expires_in": 3600})
    fake.add("GET", "getAllTranscripts", json={"value": []})
    assert _teams().test_connection().success

    fake.routes.clear()
    fake.add("POST", "login.microsoftonline.com/tid", json={"access_token": "g", "expires_in": 3600})
    fake.add("GET", "getAllTranscripts", status=401, json={"error": {"code": "InvalidAuthenticationToken"}})
    _assert_clean_auth_failure(_teams().test_connection())


def test_teams_fetch_pages_and_maps(fake):
    fake.add("POST", "login.microsoftonline.com/tid", json={"access_token": "g", "expires_in": 3600})
    fake.add("GET", "getAllTranscripts", json={
        "value": [{"id": "T1", "meetingId": "M1", "createdDateTime": "2026-11-20T09:00:00Z",
                   "endDateTime": "2026-11-20T09:30:00Z"}],
        "@odata.nextLink": "https://graph.microsoft.com/v1.0/next-page"})
    fake.add("GET", "/next-page", json={"value": []})
    fake.add("GET", "/transcripts/T1/content", text=TEAMS_VTT)
    fake.add("GET", "/onlineMeetings/M1", json={"subject": "Audit Committee"})
    out = _teams().fetch_transcripts(since=SINCE)
    assert len(out) == 1
    t = out[0]
    assert (t.source_id, t.title, t.duration_minutes, t.attendees) == ("T1", "Audit Committee", 30, ["Sara Lee"])
    url, _ = fake.last("GET", "getAllTranscripts")
    assert "meetingOrganizerUserId='org-1',startDateTime=2026-11-01T00:00:00Z" in url
    _, kw = fake.last("GET", "/content")
    assert kw["params"] == {"$format": "text/vtt"}
    assert any("/next-page" in u for _, u, _ in fake.calls)


# ── Webex ───────────────────────────────────────────────────────────

def _webex(token=SECRET):
    return _mk(webex_transcripts, {"access_token": token})


def test_webex_connection_ok_and_auth_failure(fake):
    fake.add("GET", "/people/me", json={"emails": ["a@bank.com"], "displayName": "A"})
    assert _webex().test_connection().details["user"] == "a@bank.com"
    fake.routes.clear()
    fake.add("GET", "/people/me", status=401, json={"message": "unauthorized"})
    _assert_clean_auth_failure(_webex().test_connection())


def test_webex_fetch_follows_link_and_maps(fake):
    fake.add("GET", "/meetingTranscripts/W1/download",
             text='WEBVTT\n\n1 "Omar"\n00:00:00.000 --> 00:00:02.000\nOmar: Quorum present.\n')
    fake.add("GET", "cursor=2", json={"items": [{"id": "W2", "status": "deleted"}]})
    fake.add("GET", "/meetingTranscripts", FakeResp(json={"items": [
        {"id": "W1", "meetingId": "m", "meetingTopic": "ALCO", "startTime": "2026-11-21T08:00:00Z",
         "endTime": "2026-11-21T09:00:00Z", "status": "available"}]},
        headers={"Link": '<https://webexapis.com/v1/meetingTranscripts?cursor=2>; rel="next"'}))
    out = _webex().fetch_transcripts(since=SINCE)
    assert [(t.title, t.duration_minutes, t.attendees) for t in out] == [("ALCO", 60, ["Omar"])]
    kw = fake.calls[0][2]
    assert kw["params"]["from"] == "2026-11-01T00:00:00Z" and kw["headers"]["Authorization"] == f"Bearer {SECRET}"


# ── Google Meet ─────────────────────────────────────────────────────

class _Creds:
    def __init__(self, fail=False):
        self.fail, self.valid, self.token = fail, False, None

    def refresh(self, _req):
        if self.fail:
            raise ValueError("unauthorized_client")
        self.valid, self.token = True, "gtok"


def _meet(monkeypatch, fail=False, key='{"type": "service_account"}'):
    monkeypatch.setattr(google_meet, "_build_credentials", lambda info, subject: _Creds(fail))
    return _mk(google_meet, {"service_account_json": key}, impersonate_user="sec@bank.com")


def test_meet_connection_ok_and_failures(fake, monkeypatch):
    fake.add("GET", "/v2/conferenceRecords", json={"conferenceRecords": []})
    assert _meet(monkeypatch).test_connection().success
    bad = _meet(monkeypatch, fail=True).test_connection()
    assert not bad.success and "token request rejected" in bad.message
    assert "not valid JSON" in _meet(monkeypatch, key="{oops").test_connection().message


def test_meet_fetch_maps_entries_to_participants(fake, monkeypatch):
    rec = "conferenceRecords/c1"
    fake.add("GET", f"{rec}/transcripts/t1/entries", json={"transcriptEntries": [
        {"participant": f"{rec}/participants/p1", "text": "Minutes approved."},
        {"participant": f"{rec}/participants/p2", "text": "Seconded."}]})
    fake.add("GET", f"{rec}/transcripts", json={"transcripts": [{"name": f"{rec}/transcripts/t1", "state": "FILE_GENERATED"}]})
    fake.add("GET", f"{rec}/participants", json={"participants": [
        {"name": f"{rec}/participants/p1", "signedinUser": {"displayName": "Mina"}},
        {"name": f"{rec}/participants/p2", "anonymousUser": {"displayName": "Guest"}}]})
    fake.add("GET", "/v2/conferenceRecords", json={"conferenceRecords": [
        {"name": rec, "startTime": "2026-11-22T14:00:00Z", "endTime": "2026-11-22T14:50:00Z", "space": "spaces/s"}]})
    out = _meet(monkeypatch).fetch_transcripts(since=SINCE)
    assert len(out) == 1
    t = out[0]
    assert t.attendees == ["Mina", "Guest"] and t.duration_minutes == 50
    assert t.transcript_markdown == "**Mina:**\nMinutes approved.\n\n**Guest:**\nSeconded."
    kw = fake.calls[0][2]  # the conference-record list call
    assert kw["params"]["filter"] == 'start_time>="2026-11-01T00:00:00Z"'
    assert kw["headers"]["Authorization"] == "Bearer gtok"


# ── Rev.ai ──────────────────────────────────────────────────────────

def _rev():
    return _mk(revai, {"access_token": SECRET})


def test_revai_connection_ok_and_auth_failure(fake):
    fake.add("GET", "/account", json={"email": "ops@bank.com", "balance_seconds": 100})
    assert _rev().test_connection().details["email"] == "ops@bank.com"
    fake.routes.clear()
    fake.add("GET", "/account", status=401, json={"title": "Authorization has been denied"})
    _assert_clean_auth_failure(_rev().test_connection())


def test_revai_fetch_stops_at_since_and_maps_monologues(fake):
    fake.add("GET", "/jobs/j1/transcript", json={"monologues": [
        {"speaker": 0, "elements": [{"type": "text", "value": "Hello"}, {"type": "punct", "value": "."}]},
        {"speaker": 1, "elements": [{"type": "text", "value": "Agreed"}]}]})
    fake.add("GET", "/jobs", json=[
        {"id": "j1", "status": "transcribed", "created_on": "2026-11-23T10:00:00Z", "duration_seconds": 600,
         "media_url": "https://files.bank.com/board-nov.mp3"},
        {"id": "j2", "status": "in_progress", "created_on": "2026-11-22T10:00:00Z"},
        {"id": "j0", "status": "transcribed", "created_on": "2026-10-01T10:00:00Z"}])
    out = _rev().fetch_transcripts(since=SINCE)
    assert [(t.source_id, t.title, t.duration_minutes) for t in out] == [("j1", "board-nov.mp3", 10)]
    assert out[0].transcript_markdown == "**Speaker 0:**\nHello.\n\n**Speaker 1:**\nAgreed"
    _, kw = fake.last("GET", "/transcript")
    assert kw["headers"]["Accept"] == revai.TRANSCRIPT_JSON


# ── AssemblyAI ──────────────────────────────────────────────────────

def _aai(**cfg):
    return _mk(assemblyai, {"api_key": SECRET}, **cfg)


def test_assemblyai_connection_ok_and_auth_failure(fake):
    fake.add("GET", "/v2/transcript", json={"transcripts": [], "page_details": {}})
    assert _aai().test_connection().success
    fake.routes.clear()
    fake.add("GET", "/v2/transcript", status=401, json={"error": "Authentication error"})
    _assert_clean_auth_failure(_aai().test_connection())
    assert "http(s)" in _aai(base_url="ftp://x").test_connection().message


def test_assemblyai_fetch_pages_and_maps_utterances(fake):
    fake.add("GET", "/v2/transcript/a1", json={
        "id": "a1", "audio_url": "https://cdn.bank.com/alco.m4a", "audio_duration": 1800, "summary": "- Rates held",
        "utterances": [{"speaker": "A", "text": "Rates held."}, {"speaker": "B", "text": "Noted."}]})
    fake.add("GET", "before_id=a1", json={"transcripts": [
        {"id": "a0", "status": "completed", "created": "2026-10-01T00:00:00"}], "page_details": {}})
    fake.add("GET", "/v2/transcript", json={
        "transcripts": [{"id": "a1", "status": "completed", "created": "2026-11-24T09:00:00",
                         "completed": "2026-11-24T09:05:00"}],
        "page_details": {"prev_url": "https://api.assemblyai.com/v2/transcript?limit=50&before_id=a1"}})
    out = _aai().fetch_transcripts(since=SINCE)
    assert [(t.source_id, t.title, t.duration_minutes, t.summary) for t in out] == [("a1", "alco.m4a", 30, "- Rates held")]
    assert out[0].attendees == ["Speaker A", "Speaker B"]
    kw = fake.calls[0][2]
    assert kw["headers"] == {"authorization": SECRET} and kw["params"]["status"] == "completed"


# ── Speechmatics ────────────────────────────────────────────────────

def _sm():
    return _mk(speechmatics, {"api_key": SECRET})


def test_speechmatics_connection_ok_and_auth_failure(fake):
    fake.add("GET", "/v2/jobs", json={"jobs": []})
    assert _sm().test_connection().success
    fake.routes.clear()
    fake.add("GET", "/v2/jobs", status=401, json={"code": 401, "error": "Permission Denied"})
    _assert_clean_auth_failure(_sm().test_connection())


def test_speechmatics_fetch_assembles_words_by_speaker(fake):
    w = lambda c, s, t="word": {"type": t, "alternatives": [{"content": c, "speaker": s}]}
    fake.add("GET", "/v2/jobs/s1/transcript", json={"results": [
        w("Budget", "S1"), w("approved", "S1"), w(".", "S1", "punctuation"), w("Thanks", "S2"), w("!", "S2", "punctuation")]})
    fake.add("GET", "/v2/jobs", json={"jobs": [
        {"id": "s1", "status": "done", "created_at": "2026-11-25T12:00:00.000Z", "data_name": "board.wav", "duration": 3540},
        {"id": "s2", "status": "running", "created_at": "2026-11-25T11:00:00.000Z"}]})
    out = _sm().fetch_transcripts(since=SINCE)
    assert [(t.source_id, t.title, t.duration_minutes) for t in out] == [("s1", "board.wav", 59)]
    assert out[0].transcript_markdown == "**Speaker S1:**\nBudget approved.\n\n**Speaker S2:**\nThanks!"
    _, kw = fake.last("GET", "/transcript")
    assert kw["params"] == {"format": "json-v2"}


def test_one_bad_transcript_does_not_kill_the_pull(fake):
    fake.add("GET", "/v2/jobs/bad/transcript", status=500, text="boom")
    fake.add("GET", "/v2/jobs/ok/transcript", json={"results": [{"type": "word", "alternatives": [{"content": "Hi", "speaker": "S1"}]}]})
    fake.add("GET", "/v2/jobs", json={"jobs": [
        {"id": "bad", "status": "done", "created_at": "2026-11-25T12:00:00Z"},
        {"id": "ok", "status": "done", "created_at": "2026-11-25T11:00:00Z"}]})
    assert [t.source_id for t in _sm().fetch_transcripts()] == ["ok"]
