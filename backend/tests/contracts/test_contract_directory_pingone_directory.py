"""Contract: PingOne Platform API users (apidocs.pingidentity.com/pingone/platform/v1/api/#users).
Token: POST auth.pingone.{tld}/{envId}/as/token, HTTP basic client_id:client_secret, form
grant_type=client_credentials. GET api.pingone.{tld}/v1/environments/{envId}/users?limit= ->
{_embedded: {users: [...]}, _links: {next: {href}}}, cursor-paged through the next link."""
import pytest

from grc.modules.connectors.providers.directories import PingOneDirectoryAdapter
from tests.contracts._directory_kit import Tokens, assert_rejected_cleanly, assert_user, by_id
from tests.vendor_mock import VendorMock, basic

ENV, CID, SECRET = "env-1", "ping-cid", "ping-secret-1"
BASE = f"https://api.pingone.eu/v1/environments/{ENV}"


@pytest.fixture()
def ping(monkeypatch):
    tokens, st = Tokens(), {"expire_after_page1": False, "fail": False}
    m = VendorMock("auth.pingone.eu", "api.pingone.eu")

    def users(r):
        if not tokens.ok(r):
            return 401, {"code": "INVALID_TOKEN", "message": "The request could not be completed."}
        if st["fail"]:
            return 500, {"code": "UNEXPECTED_ERROR"}
        if r.query.get("cursor") == "c2":
            return {"_embedded": {"users": [{"id": "p2", "username": "zed", "email": "zed@bank.example",
                                             "name": {"given": "Zed", "family": "Old"}, "enabled": False}]},
                    "_links": {"self": {"href": f"{BASE}/users?cursor=c2&limit=100"}}, "count": 2, "size": 1}
        if st["expire_after_page1"]:
            tokens.expire_all()
        return {"_embedded": {"users": [{"id": "p1", "username": "ana", "email": "ana@bank.example",
                                         "name": {"formatted": "Ana Diaz"}, "enabled": True}]},
                "_links": {"self": {"href": f"{BASE}/users?limit=100"},
                           "next": {"href": f"{BASE}/users?cursor=c2&limit=100"}}, "count": 2, "size": 1}

    m.route("POST", f"/{ENV}/as/token", auth=basic(CID, SECRET), form={"grant_type": "client_credentials"},
            reply=lambda r: tokens.issue())
    m.route("GET", f"/v1/environments/{ENV}/users", query={"limit", "cursor", "filter"}, reply=users)
    m.start(monkeypatch)
    yield m, tokens, st
    m.stop()


def _a(secret=SECRET):
    return PingOneDirectoryAdapter(console_url=None, credentials={"client_id": CID, "client_secret": secret},
                                   config={"region": "eu", "environment_id": ENV})


def test_test_connection(ping):
    assert _a().test_connection().success
    assert_rejected_cleanly(_a("wrong-secret").test_connection(), SECRET, "wrong-secret")


def test_users_follow_next_link_and_reauth(ping):
    m, tokens, st = ping
    st["expire_after_page1"] = True
    users = by_id(_a().fetch_users())
    assert_user(users["p1"], email="ana@bank.example", name="Ana Diaz", username="ana")
    assert_user(users["p2"], email="zed@bank.example", name="Zed Old", active=False)
    assert len(tokens.issued) == 2


def test_server_error_is_clean(ping):
    _, _, st = ping
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"\(500\)") as exc:
        _a().fetch_users()
    assert SECRET not in str(exc.value)
