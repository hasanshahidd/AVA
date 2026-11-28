"""Contract: Duo Admin API v1 users (duo.com/docs/adminapi#retrieve-users).
Every request is signed: `Date` header + HTTP basic integration_key:hex(HMAC-SHA1(secret, date\\nMETHOD\\n
host\\npath\\nsorted-params)). GET /admin/v1/users?limit<=300&offset= -> {stat: OK, response: [user],
metadata: {next_offset, total_objects}}; next_offset is absent on the last page."""
import base64

import pytest

from grc.modules.connectors.providers.directories import DuoDirectoryAdapter
from grc.modules.connectors.providers.duo import duo_signature
from tests.contracts._directory_kit import assert_rejected_cleanly, assert_user, by_id
from tests.vendor_mock import VendorMock

HOST, IKEY, SKEY = "api-abc123.duosecurity.com", "DIXXXXXXXXXXXXXXXXXX", "duo-secret-key-1"
STATUSES = ["active", "bypass", "disabled", "locked out", "pending deletion"]
PEOPLE = [{"user_id": f"DU{i:03d}", "username": f"user{i}", "email": f"user{i}@bank.example",
           "realname": f"User {i}", "status": STATUSES[i % 5]} for i in range(302)]


def _signed(r):
    auth = r.headers.get("authorization", "")
    if not auth.startswith("Basic ") or "date" not in r.headers:
        return False
    ikey, _, sig = base64.b64decode(auth[6:]).decode().partition(":")
    return ikey == IKEY and sig == duo_signature(SKEY, r.headers["date"], r.method, r.host, r.path, r.query)


@pytest.fixture()
def duo(monkeypatch):
    st = {"fail": False}
    m = VendorMock(HOST)

    def users(r):
        if st["fail"]:
            return 500, {"stat": "FAIL", "code": 50000, "message": "Internal error"}
        limit, offset = int(r.query.get("limit") or 100), int(r.query.get("offset") or 0)
        if limit > 300:
            return 400, {"stat": "FAIL", "code": 40002, "message": "Invalid request parameters"}
        meta = {"total_objects": len(PEOPLE)}
        if offset + limit < len(PEOPLE):
            meta["next_offset"] = offset + limit
        return {"stat": "OK", "response": PEOPLE[offset:offset + limit], "metadata": meta}

    m.route("GET", "/admin/v1/users", auth=_signed, query={"limit", "offset", "username", "email"}, reply=users)
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(skey=SKEY):
    return DuoDirectoryAdapter(console_url=None, credentials={"integration_key": IKEY, "secret_key": skey},
                               config={"api_host": HOST})


def test_test_connection(duo):
    assert _a().test_connection().success
    assert_rejected_cleanly(_a("wrong-skey").test_connection(), SKEY, "wrong-skey")


def test_users_page_by_next_offset(duo):
    m, _ = duo
    users = by_id(_a().fetch_users())
    assert len(users) == 302
    assert_user(users["DU000"], email="user0@bank.example", name="User 0", username="user0")
    assert users["DU001"].active is True        # bypass
    assert users["DU002"].active is False       # disabled
    assert users["DU003"].active is True        # locked out is temporary
    assert users["DU004"].active is False       # pending deletion
    assert [c.query["offset"] for c in m.requests_to("/admin/v1/users")] == ["0", "300"]


def test_server_error_is_clean(duo):
    _, st = duo
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"\(500\)") as exc:
        _a().fetch_users()
    assert SKEY not in str(exc.value)
