"""Contract: Google Admin SDK Reports API, login activities
(developers.google.com/admin-sdk/reports/reference/rest/v1/activities/list).
Token: POST oauth2.googleapis.com/token, grant_type=urn:ietf:params:oauth:grant-type:jwt-bearer with
an RS256 assertion (iss=service account, sub=admin, scope, aud=token URI). GET
admin.googleapis.com/admin/reports/v1/activity/users/all/applications/login?maxResults&startTime,
paged by nextPageToken -> pageToken."""
import json
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

from datetime import datetime, timezone

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from grc.modules.connectors.providers.google_workspace import REPORTS_SCOPE, TOKEN_URI, GoogleWorkspaceAdapter
from tests.vendor_mock import VendorMock

SA_EMAIL, ADMIN = "caiva@proj.iam.gserviceaccount.com", "it-admin@bank.example"
_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)
LOGIN = "/admin/reports/v1/activity/users/all/applications/login"


def _item(uid, email, ip, name, params):
    return {"kind": "admin#reports#activity", "id": {"time": "2026-11-27T08:15:00.000Z", "uniqueQualifier": uid,
                                                     "applicationName": "login", "customerId": "C01"},
            "actor": {"email": email, "profileId": "1"}, "ipAddress": ip,
            "events": [{"type": "login", "name": name, "parameters": params}]}


PAGE1 = [_item("q1", "ana@bank.example", "203.0.113.9", "login_success", [
    {"name": "login_type", "value": "google_password"},
    {"name": "login_challenge_method", "multiValue": ["password", "google_prompt"]},
    {"name": "is_suspicious", "boolValue": False}])]
PAGE2 = [_item("q2", "bob@bank.example", "198.51.100.4", "suspicious_login", [
    {"name": "login_type", "value": "google_password"},
    {"name": "login_challenge_method", "multiValue": ["password"]}])]


@pytest.fixture()
def google(monkeypatch):
    st = {"issued": [], "expired": set(), "fail": False}
    m = VendorMock("oauth2.googleapis.com", "admin.googleapis.com")

    def token(r):
        try:
            claims = jwt.decode(r.form["assertion"], _KEY.public_key(), algorithms=["RS256"], audience=TOKEN_URI)
        except jwt.PyJWTError:
            return 400, {"error": "invalid_grant", "error_description": "Invalid JWT Signature."}
        if (claims["iss"], claims["sub"], claims["scope"]) != (SA_EMAIL, ADMIN, REPORTS_SCOPE):
            return 401, {"error": "unauthorized_client"}
        st["issued"].append(f"ya29.tok{len(st['issued']) + 1}")
        return {"access_token": st["issued"][-1], "expires_in": 3599, "token_type": "Bearer"}

    def live(r):
        h = r.headers.get("authorization", "")
        return h[7:] in st["issued"] and h[7:] not in st["expired"]

    def login(r):
        if st["fail"]:
            return 503, {"error": {"code": 503, "message": "Backend Error"}}
        if r.query.get("pageToken") == "P2":
            return {"kind": "admin#reports#activities", "items": PAGE2}
        return {"kind": "admin#reports#activities", "items": PAGE1, "nextPageToken": "P2"}

    m.route("POST", "/token", form={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                                    "assertion": None}, reply=token)
    m.route("GET", LOGIN, auth=live, query={"maxResults", "startTime", "pageToken"}, reply=login)
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(key=_KEY):
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    return GoogleWorkspaceAdapter(console_url=None, config={"admin_email": ADMIN}, credentials={
        "service_account_json": json.dumps({"client_email": SA_EMAIL, "private_key": pem})})


def test_test_connection(google):
    assert _a().test_connection().success
    bad = _a(_OTHER).test_connection()  # key not the one Google holds for this service account
    assert not bad.success and "token request failed (400)" in bad.message and "PRIVATE KEY" not in bad.message


def test_fetch_follows_page_token_and_maps_mfa(google):
    m, _ = google
    events = _a().fetch_events(since=datetime(2026, 11, 27, tzinfo=timezone.utc))
    assert [e.source_event_id for e in events] == ["q1:login_success", "q2:suspicious_login"]
    assert m.requests_to(LOGIN)[0].query["startTime"] == "2026-11-27T00:00:00Z"
    ok, sus = events
    assert (ok.user, ok.affected_ip, ok.mfa, ok.severity) == ("ana@bank.example", "203.0.113.9", True, "info")
    assert (sus.user, sus.mfa, sus.severity) == ("bob@bank.example", False, "high")
    assert ok.timestamp == datetime(2026, 11, 27, 8, 15, tzinfo=timezone.utc)
    assert (ok.affected_host, ok.privileged) == (None, None)  # login audit carries no device or role


def test_expired_token_is_refreshed_once(google):
    m, st = google
    a = _a()
    a.fetch_events()
    st["expired"].add("ya29.tok1")
    assert len(a.fetch_events()) == 2 and st["issued"] == ["ya29.tok1", "ya29.tok2"]


def test_server_error_is_clean(google):
    _, st = google
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"login audit read failed \(503\)"):
        _a().fetch_events()
