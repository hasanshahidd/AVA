"""Contract: Auth0 Management API v2 users (auth0.com/docs/api/management/v2/users/get-users).
Token: POST {domain}/oauth/token JSON {grant_type: client_credentials, client_id, client_secret,
audience: {domain}/api/v2/}. GET {domain}/api/v2/users?per_page<=100&page= -> [user], page-numbered
(Auth0 serves at most 1,000 users this way)."""
import pytest

from grc.modules.connectors.providers.directories import Auth0DirectoryAdapter
from tests.contracts._directory_kit import Tokens, assert_rejected_cleanly, assert_user, by_id
from tests.vendor_mock import VendorMock

DOMAIN, CID, SECRET = "https://bank.eu.auth0.com", "a0-cid", "a0-secret-1"
PEOPLE = [{"user_id": f"auth0|{i}", "email": f"user{i}@bank.example", "name": f"User {i}",
           "nickname": f"user{i}", "blocked": i == 120} for i in range(121)]


@pytest.fixture()
def auth0(monkeypatch):
    tokens, st = Tokens(), {"expire_after_page1": False, "fail": False}
    m = VendorMock("bank.eu.auth0.com")

    def token(r):
        b = r.json
        if (b.get("client_id"), b.get("client_secret")) != (CID, SECRET):
            return 401, {"error": "access_denied", "error_description": "Unauthorized"}
        if b.get("grant_type") != "client_credentials" or b.get("audience") != f"{DOMAIN}/api/v2/":
            return 403, {"error": "access_denied", "error_description": "Service not enabled within domain"}
        return tokens.issue(ttl=86400)

    def users(r):
        if not tokens.ok(r):
            return 401, {"statusCode": 401, "error": "Unauthorized", "message": "Expired token received for JSON Web Token validation"}
        if st["fail"]:
            return 500, {"statusCode": 500, "error": "Internal Server Error"}
        per, page = int(r.query.get("per_page") or 50), int(r.query.get("page") or 0)
        if per > 100:
            return 400, {"statusCode": 400, "error": "Bad Request", "message": "per_page must be <= 100"}
        if st["expire_after_page1"] and page == 0:
            tokens.expire_all()
        return PEOPLE[page * per:(page + 1) * per]

    m.route("POST", "/oauth/token", json={"grant_type", "client_id", "client_secret", "audience"}, reply=token)
    m.route("GET", "/api/v2/users", query={"per_page", "page", "include_totals", "q", "search_engine", "sort"},
            reply=users)
    m.start(monkeypatch)
    yield m, tokens, st
    m.stop()


def _a(secret=SECRET):
    return Auth0DirectoryAdapter(console_url=DOMAIN, credentials={"client_id": CID, "client_secret": secret},
                                 config={})


def test_test_connection(auth0):
    assert _a().test_connection().success
    assert_rejected_cleanly(_a("wrong-secret").test_connection(), SECRET, "wrong-secret")


def test_users_page_by_number_and_reauth(auth0):
    m, tokens, st = auth0
    st["expire_after_page1"] = True
    users = by_id(_a().fetch_users())
    assert len(users) == 121
    assert_user(users["auth0|7"], email="user7@bank.example", name="User 7", username="user7")
    assert users["auth0|120"].active is False
    assert len(tokens.issued) == 2


def test_server_error_is_clean(auth0):
    _, _, st = auth0
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"\(500\)") as exc:
        _a().fetch_users()
    assert SECRET not in str(exc.value)
