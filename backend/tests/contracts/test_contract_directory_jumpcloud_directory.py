"""Contract: JumpCloud API v1 systemusers (docs.jumpcloud.com/api/1.0/index.html#tag/Systemusers).
`x-api-key` header (+ `x-org-id` for multi-tenant admins). GET console.jumpcloud.com/api/systemusers
?limit<=100&skip= -> {totalCount, results: [...]}, offset-paged by skip."""
import pytest

from grc.modules.connectors.providers.directories import JumpCloudDirectoryAdapter
from tests.contracts._directory_kit import assert_rejected_cleanly, assert_user, by_id
from tests.vendor_mock import VendorMock, header

KEY = "jc-key-1"
PEOPLE = [{"_id": f"j{i}", "email": f"user{i}@bank.example", "username": f"user{i}", "firstname": "User",
           "lastname": str(i), "displayname": "", "activated": True, "suspended": i == 101} for i in range(102)]


@pytest.fixture()
def jc(monkeypatch):
    st = {"fail": False}
    m = VendorMock("console.jumpcloud.com")

    def users(r):
        if r.headers.get("x-org-id") not in (None, "org-1"):
            return 401, {"message": "Unauthorized"}
        if st["fail"]:
            return 500, {"message": "Internal Server Error"}
        limit, skip = int(r.query.get("limit") or 10), int(r.query.get("skip") or 0)
        if limit > 100:
            return 400, {"message": "limit must be 100 or less"}
        return {"totalCount": len(PEOPLE), "results": PEOPLE[skip:skip + limit]}

    m.route("GET", "/api/systemusers", auth=header("x-api-key", KEY),
            query={"limit", "skip", "fields", "filter", "sort", "search"}, reply=users)
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(key=KEY):
    return JumpCloudDirectoryAdapter(console_url=None, credentials={"api_key": key}, config={"org_id": "org-1"})


def test_test_connection(jc):
    assert _a().test_connection().success
    assert_rejected_cleanly(_a("wrong-key").test_connection(), KEY, "wrong-key")


def test_users_page_by_skip(jc):
    m, _ = jc
    users = by_id(_a().fetch_users())
    assert len(users) == 102
    assert_user(users["j0"], email="user0@bank.example", name="User 0", username="user0")
    assert users["j101"].active is False
    assert [c.query["skip"] for c in m.requests_to("/api/systemusers")] == ["0", "100"]


def test_server_error_is_clean(jc):
    _, st = jc
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"\(500\)") as exc:
        _a().fetch_users()
    assert KEY not in str(exc.value)
