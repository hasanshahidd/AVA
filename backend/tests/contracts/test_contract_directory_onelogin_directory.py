"""Contract: OneLogin Users API v2 (developers.onelogin.com/api-docs/2/users/list-users).
Token: POST {sub}.onelogin.com/auth/oauth2/v2/token, HTTP basic client_id:client_secret, JSON
{grant_type: client_credentials}. GET /api/2/users?limit= (up to 50 a page) -> [user]; the next page is
`cursor` = the After-Cursor response header (Total-Count / Current-Page headers alongside)."""
import pytest

from grc.modules.connectors.providers.directories import OneLoginDirectoryAdapter
from tests.contracts._directory_kit import Tokens, assert_rejected_cleanly, assert_user, by_id
from tests.vendor_mock import VendorMock, basic

CID, SECRET = "ol-cid", "ol-secret-1"
PEOPLE = [{"id": 1000 + i, "email": f"user{i}@bank.example", "username": f"user{i}", "firstname": "User",
           "lastname": str(i), "status": 2 if i == 51 else 1, "state": 1} for i in range(52)]


@pytest.fixture()
def onelogin(monkeypatch):
    tokens, st = Tokens(), {"expire_after_page1": False, "fail": False}
    m = VendorMock("bank.onelogin.com")

    def token(r):
        if r.json.get("grant_type") != "client_credentials":
            return 400, {"status": {"error": True, "code": 400, "message": "grant_type is incorrect"}}
        return tokens.issue(ttl=36000)

    def users(r):
        if not tokens.ok(r):
            return 401, {"statusCode": 401, "name": "Unauthorized", "message": "Authentication Failure"}
        if st["fail"]:
            return 500, {"statusCode": 500, "message": "Internal Server Error"}
        limit = int(r.query.get("limit") or 50)
        if limit > 1000:
            return 400, {"statusCode": 400, "message": "limit too large"}
        start = int(r.query["cursor"].removeprefix("after-")) if r.query.get("cursor") else 0
        page = PEOPLE[start:start + min(limit, 50)]
        headers = {"Total-Count": str(len(PEOPLE)), "Page-Items": str(len(page))}
        if start + len(page) < len(PEOPLE):
            headers["After-Cursor"] = f"after-{start + len(page)}"
        if st["expire_after_page1"] and start == 0:
            tokens.expire_all()
        return 200, page, headers

    m.route("POST", "/auth/oauth2/v2/token", auth=basic(CID, SECRET), json={"grant_type"}, reply=token)
    m.route("GET", "/api/2/users", query={"limit", "cursor", "page", "fields", "email", "username"}, reply=users)
    m.start(monkeypatch)
    yield m, tokens, st
    m.stop()


def _a(secret=SECRET):
    return OneLoginDirectoryAdapter(console_url=None, credentials={"client_id": CID, "client_secret": secret},
                                    config={"subdomain": "bank"})


def test_test_connection(onelogin):
    assert _a().test_connection().success
    assert_rejected_cleanly(_a("wrong-secret").test_connection(), SECRET, "wrong-secret")


def test_users_follow_after_cursor_and_reauth(onelogin):
    m, tokens, st = onelogin
    st["expire_after_page1"] = True
    users = by_id(_a().fetch_users())
    assert len(users) == 52
    assert_user(users["1003"], email="user3@bank.example", name="User 3", username="user3")
    assert users["1051"].active is False  # suspended
    assert len(tokens.issued) == 2
    assert [c.query.get("cursor") for c in m.requests_to("/api/2/users")] == [None, "after-50", "after-50"]


def test_server_error_is_clean(onelogin):
    _, _, st = onelogin
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"\(500\)") as exc:
        _a().fetch_users()
    assert SECRET not in str(exc.value)
