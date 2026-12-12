"""Contract: Okta Users API (developer.okta.com/docs/api/openapi/okta-management/management/tag/User/).
`Authorization: SSWS <api token>`. GET {org}/api/v1/users?limit<=200, paged by the Link rel="next" header
(`after` cursor)."""
import pytest

from grc.modules.connectors.providers.directories import OktaDirectoryAdapter
from tests.contracts._directory_kit import assert_rejected_cleanly, assert_user, by_id
from tests.vendor_mock import VendorMock, header

ORG, TOKEN = "https://bank.okta.com", "00okta-token-1"


@pytest.fixture()
def okta(monkeypatch):
    st = {"fail": False}
    m = VendorMock("bank.okta.com")

    def users(r):
        if st["fail"]:
            return 500, {"errorCode": "E0000009", "errorSummary": "Internal Server Error"}
        if int(r.query.get("limit") or 200) > 200:
            return 400, {"errorCode": "E0000001", "errorSummary": "Api validation failed: limit"}
        if r.query.get("filter") == 'status eq "DEPROVISIONED"':   # the plain list leaves these out
            return [{"id": "00u2", "status": "DEPROVISIONED",
                     "profile": {"login": "zed@bank.example", "email": "zed@bank.example", "firstName": "Zed"}}]
        if r.query.get("after") == "00u1":
            return [{"id": "00u3", "status": "SUSPENDED",
                     "profile": {"login": "bo@bank.example", "email": "bo@bank.example", "firstName": "Bo"}}]
        link = f'<{ORG}/api/v1/users?after=00u1&limit=200>; rel="next", <{ORG}/api/v1/users?limit=200>; rel="self"'
        return 200, [{"id": "00u1", "status": "ACTIVE", "profile": {
            "login": "ana@bank.example", "email": "ana@bank.example", "firstName": "Ana", "lastName": "Diaz"}}], \
            {"Link": link}

    m.route("GET", "/api/v1/users", auth=header("Authorization", f"SSWS {TOKEN}"),
            query={"limit", "after", "search", "filter", "q"}, reply=users)
    m.start(monkeypatch)
    yield m, st
    m.stop()


def _a(token=TOKEN):
    return OktaDirectoryAdapter(console_url=ORG, credentials={"api_token": token}, config={})


def test_test_connection(okta):
    assert _a().test_connection().success
    assert_rejected_cleanly(_a("wrong-token").test_connection(), TOKEN, "wrong-token")


def test_users_follow_link_header(okta):
    m, _ = okta
    users = by_id(_a().fetch_users())
    assert_user(users["00u1"], email="ana@bank.example", name="Ana Diaz", username="ana@bank.example")
    assert_user(users["00u2"], email="zed@bank.example", name="Zed", active=False)
    assert_user(users["00u3"], email="bo@bank.example", name="Bo", active=False)
    calls = m.requests_to("/api/v1/users")
    assert [(c.query.get("after"), c.query.get("filter")) for c in calls] == [
        (None, None), ("00u1", None), (None, 'status eq "DEPROVISIONED"')]


def test_server_error_is_clean(okta):
    _, st = okta
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"\(500\)") as exc:
        _a().fetch_users()
    assert TOKEN not in str(exc.value)
