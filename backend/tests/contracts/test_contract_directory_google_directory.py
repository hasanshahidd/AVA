"""Contract: Google Admin SDK Directory API users.list
(developers.google.com/admin-sdk/directory/reference/rest/v1/users/list).
Token: POST oauth2.googleapis.com/token, jwt-bearer grant with an RS256 assertion (iss=service account,
sub=admin, scope=admin.directory.user.readonly, aud=token URI). GET
admin.googleapis.com/admin/directory/v1/users?customer=my_customer&maxResults<=500, paged by nextPageToken."""
import json

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from grc.modules.connectors.providers.directories import GoogleDirectoryAdapter
from grc.modules.connectors.providers.google_workspace import DIRECTORY_SCOPE, TOKEN_URI
from tests.contracts._directory_kit import Tokens, assert_rejected_cleanly, assert_user, by_id
from tests.vendor_mock import VendorMock

SA_EMAIL, ADMIN = "caiva@proj.iam.gserviceaccount.com", "it-admin@bank.example"
_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _sa(key):
    return json.dumps({"client_email": SA_EMAIL, "private_key": key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()})


@pytest.fixture()
def google(monkeypatch):
    tokens, st = Tokens(), {"expire_after_page1": False, "fail": False}
    m = VendorMock("oauth2.googleapis.com", "admin.googleapis.com")

    def token(r):
        try:
            claims = jwt.decode(r.form["assertion"], _KEY.public_key(), algorithms=["RS256"], audience=TOKEN_URI)
        except jwt.PyJWTError:
            return 400, {"error": "invalid_grant", "error_description": "Invalid JWT Signature."}
        if (claims["iss"], claims["sub"], claims["scope"]) != (SA_EMAIL, ADMIN, DIRECTORY_SCOPE):
            return 401, {"error": "unauthorized_client"}
        return tokens.issue()

    def users(r):
        if not tokens.ok(r):
            return 401, {"error": {"code": 401, "status": "UNAUTHENTICATED"}}
        if st["fail"]:
            return 500, {"error": {"code": 500, "status": "INTERNAL"}}
        if r.query["customer"] != "my_customer" or int(r.query.get("maxResults") or 100) > 500:
            return 400, {"error": {"code": 400, "status": "INVALID_ARGUMENT"}}
        if r.query.get("pageToken") == "pg2":
            return {"kind": "admin#directory#users", "users": [
                {"id": "g2", "primaryEmail": "zed@bank.example", "name": {"fullName": "Zed Old"}, "suspended": True}]}
        if st["expire_after_page1"]:
            tokens.expire_all()
        return {"kind": "admin#directory#users", "nextPageToken": "pg2", "users": [
            {"id": "g1", "primaryEmail": "ana@bank.example", "name": {"fullName": "Ana Diaz"},
             "suspended": False, "archived": False}]}

    m.route("POST", "/token", form={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                                    "assertion": None}, reply=token)
    m.route("GET", "/admin/directory/v1/users", required={"customer"},
            query={"maxResults", "pageToken", "orderBy", "query", "projection"}, reply=users)
    m.start(monkeypatch)
    yield m, tokens, st
    m.stop()


def _a(key=_KEY):
    return GoogleDirectoryAdapter(console_url=None, credentials={"service_account_json": _sa(key)},
                                  config={"admin_email": ADMIN})


def test_test_connection(google):
    assert _a().test_connection().success
    res = _a(_OTHER).test_connection()
    assert_rejected_cleanly(res, "PRIVATE KEY")


def test_users_follow_page_token_and_reauth(google):
    m, tokens, st = google
    st["expire_after_page1"] = True
    users = by_id(_a().fetch_users())
    assert_user(users["g1"], email="ana@bank.example", name="Ana Diaz", username="ana@bank.example")
    assert_user(users["g2"], email="zed@bank.example", name="Zed Old", active=False)
    assert len(tokens.issued) == 2


def test_server_error_is_clean(google):
    _, _, st = google
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"\(500\)"):
        _a().fetch_users()
