"""Contract: Google Meet REST API v2 (developers.google.com/meet/api/reference/rest/v2) with a delegated
service account. Token: POST {token_uri} form grant_type=urn:ietf:params:oauth:grant-type:jwt-bearer,
assertion=<RS256 JWT: iss=client_email, sub=impersonated user, scope, aud=token_uri>; a bad signature answers
400 invalid_grant. GET /v2/conferenceRecords?filter&pageSize[&pageToken], /{record}/transcripts,
/{record}/participants, /{transcript}/entries, all paged by nextPageToken. 401 for a bad token."""
import json
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from google.auth import jwt as google_jwt

from grc.modules.connectors.providers.google_meet import SCOPES, GoogleMeetAdapter
from tests.vendor_mock import VendorMock

TOKEN_URI = "https://oauth2.googleapis.com/token"
SA_EMAIL, SUBJECT = "caiva-meet@bank-prj.iam.gserviceaccount.com", "board-sec@bank.example"


def _key():
    k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv = k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                           serialization.NoEncryption()).decode()
    pub = k.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    return priv, pub


PRIV, PUB = _key()
OTHER_PRIV, _ = _key()


def _sa(private_key=PRIV):
    return json.dumps({"type": "service_account", "project_id": "bank-prj", "private_key_id": "kid1",
                       "private_key": private_key, "client_email": SA_EMAIL, "client_id": "1",
                       "token_uri": TOKEN_URI})


@pytest.fixture()
def meet(monkeypatch):
    st = {"issued": [], "fail": False}
    m = VendorMock("oauth2.googleapis.com", "meet.googleapis.com")
    rec = "conferenceRecords/c1"

    def token(r):
        try:
            claims = google_jwt.decode(r.form["assertion"], certs=PUB, audience=TOKEN_URI)
        except ValueError:
            return 400, {"error": "invalid_grant", "error_description": "Invalid JWT Signature."}
        if (claims["iss"], claims.get("sub"), claims.get("scope")) != (SA_EMAIL, SUBJECT, " ".join(SCOPES)):
            return 401, {"error": "unauthorized_client"}
        st["issued"].append(f"ya29.t{len(st['issued']) + 1}")
        return {"access_token": st["issued"][-1], "expires_in": 3599, "token_type": "Bearer"}

    def live(r):
        h = r.headers.get("authorization", "")
        return h.startswith("Bearer ") and h[7:] in st["issued"]

    def paged(key, pages):
        def reply(r):
            if st["fail"]:
                return 503, {"error": {"code": 503, "status": "UNAVAILABLE"}}
            i = int(r.query.get("pageToken") or 0)
            body = {key: pages[i]}
            if i + 1 < len(pages):
                body["nextPageToken"] = str(i + 1)
            return body
        return reply

    def records(r):
        if r.query.get("filter") and not r.query["filter"].startswith('start_time>="'):
            return 400, {"error": {"code": 400, "status": "INVALID_ARGUMENT"}}
        return paged("conferenceRecords", [
            [{"name": rec, "startTime": "2026-11-22T14:00:00Z", "endTime": "2026-11-22T14:50:00Z", "space": "spaces/s1"}],
            [{"name": "conferenceRecords/c2", "startTime": "2026-11-23T10:00:00Z", "endTime": "2026-11-23T10:30:00Z"}]])(r)

    m.route("POST", "/token", form={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": None},
            reply=token)
    m.route("GET", "/v2/conferenceRecords", auth=live, query={"filter", "pageSize", "pageToken"}, reply=records)
    m.route("GET", f"/v2/{rec}/transcripts", auth=live, query={"pageSize", "pageToken"},
            reply=paged("transcripts", [[{"name": f"{rec}/transcripts/t1", "state": "FILE_GENERATED"}]]))
    m.route("GET", "/v2/conferenceRecords/c2/transcripts", auth=live, query={"pageSize", "pageToken"},
            reply=paged("transcripts", [[{"name": "conferenceRecords/c2/transcripts/t9", "state": "STARTED"}]]))
    m.route("GET", f"/v2/{rec}/participants", auth=live, query={"pageSize", "pageToken", "filter"},
            reply=paged("participants", [[{"name": f"{rec}/participants/p1", "signedinUser": {"displayName": "Mina"}}],
                                         [{"name": f"{rec}/participants/p2", "anonymousUser": {"displayName": "Guest"}}]]))
    m.route("GET", f"/v2/{rec}/transcripts/t1/entries", auth=live, query={"pageSize", "pageToken"},
            reply=paged("transcriptEntries", [[{"participant": f"{rec}/participants/p1", "text": "Minutes approved."}],
                                              [{"participant": f"{rec}/participants/p2", "text": "Seconded."}]]))
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(key=PRIV):
    return GoogleMeetAdapter(console_url=None, credentials={"service_account_json": _sa(key)},
                             config={"impersonate_user": SUBJECT})


def test_test_connection_signs_a_delegated_jwt(meet):
    m, st = meet
    ok = _a().test_connection()
    assert ok.success and ok.details == {"impersonating": SUBJECT, "has_records": True} and st["issued"] == ["ya29.t1"]
    bad = _a(OTHER_PRIV).test_connection()
    assert not bad.success and "token request rejected (RefreshError)" in bad.message and "PRIVATE KEY" not in bad.message


def test_fetch_pages_records_participants_entries(meet):
    m, _ = meet
    out = _a().fetch_transcripts(since=datetime(2026, 11, 1, tzinfo=timezone.utc))
    assert len(out) == 1  # c2's transcript is still STARTED (entries not final) and is left for the next sync
    t = out[0]
    assert t.source_id == "conferenceRecords/c1/transcripts/t1" and t.duration_minutes == 50
    assert t.attendees == ["Mina", "Guest"] and t.transcript_markdown == "**Mina:**\nMinutes approved.\n\n**Guest:**\nSeconded."
    assert m.requests_to("/v2/conferenceRecords")[0].query["filter"] == 'start_time>="2026-11-01T00:00:00Z"'
    assert len(m.requests_to("/v2/conferenceRecords")) == 2 and len(m.requests_to("/token")) == 1


def test_server_error_is_clean(meet):
    _, st = meet
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"list conference records failed \(503\)"):
        _a().fetch_transcripts()
