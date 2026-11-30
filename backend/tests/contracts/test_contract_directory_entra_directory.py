"""Contract: Microsoft Graph v1.0 users (learn.microsoft.com/en-us/graph/api/user-list).
Token: POST login.microsoftonline.com/{tenant}/oauth2/v2.0/token (form client_credentials, scope
https://graph.microsoft.com/.default). GET graph.microsoft.com/v1.0/users?$top<=999&$select=, paged by
@odata.nextLink ($skiptoken)."""
import pytest

from grc.modules.connectors.providers.directories import EntraDirectoryAdapter
from tests.contracts._directory_kit import Tokens, assert_rejected_cleanly, assert_user, by_id
from tests.vendor_mock import VendorMock

TENANT, CID, SECRET = "t-1111", "app-cid", "entra-secret-1"
NEXT = "https://graph.microsoft.com/v1.0/users?$top=999&$select=id,displayName,mail,userPrincipalName,accountEnabled&$skiptoken=X2"


@pytest.fixture()
def graph(monkeypatch):
    tokens, st = Tokens(), {"expire_after_page1": False, "fail": False}
    m = VendorMock("login.microsoftonline.com", "graph.microsoft.com")

    def token(r):
        if r.form.get("client_secret") != SECRET or r.form.get("client_id") != CID:
            return 401, {"error": "invalid_client", "error_description": "AADSTS7000215: Invalid client secret."}
        return tokens.issue()

    def users(r):
        if not tokens.ok(r):
            return 401, {"error": {"code": "InvalidAuthenticationToken", "message": "Access token has expired."}}
        if st["fail"]:
            return 503, {"error": {"code": "serviceNotAvailable"}}
        if int(r.query.get("$top") or 100) > 999:
            return 400, {"error": {"code": "Request_UnsupportedQuery"}}
        if r.query.get("$skiptoken") == "X2":
            return {"value": [{"id": "u2", "displayName": "Zed Old", "mail": None,
                               "userPrincipalName": "zed@bank.example", "accountEnabled": False}]}
        if st["expire_after_page1"]:
            tokens.expire_all()
        return {"@odata.context": "https://graph.microsoft.com/v1.0/$metadata#users", "@odata.nextLink": NEXT,
                "value": [{"id": "u1", "displayName": "Ana Diaz", "mail": "ana@bank.example",
                           "userPrincipalName": "ana@bank.example", "accountEnabled": True}]}

    m.route("POST", f"/{TENANT}/oauth2/v2.0/token",
            form={"grant_type": "client_credentials", "scope": "https://graph.microsoft.com/.default",
                  "client_id": None, "client_secret": None}, reply=token)
    m.route("GET", "/v1.0/users", query={"$top", "$select", "$skiptoken"}, reply=users)
    m.start(monkeypatch)
    yield m, tokens, st
    m.stop()


def _a(secret=SECRET):
    return EntraDirectoryAdapter(console_url=None, credentials={"tenant_id": TENANT, "client_id": CID,
                                                                "client_secret": secret}, config={})


def test_test_connection(graph):
    assert _a().test_connection().success
    assert_rejected_cleanly(_a("wrong-secret").test_connection(), SECRET, "wrong-secret")


def test_users_follow_next_link_and_reauth(graph):
    m, tokens, st = graph
    st["expire_after_page1"] = True
    users = by_id(_a().fetch_users())
    assert_user(users["u1"], email="ana@bank.example", name="Ana Diaz", username="ana@bank.example")
    assert_user(users["u2"], email="zed@bank.example", name="Zed Old", active=False)  # UPN when mail is empty
    assert len(tokens.issued) == 2 and len(m.requests_to("/v1.0/users")) == 3  # page1, 401, page2 retried


def test_server_error_is_clean(graph):
    _, _, st = graph
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"\(503\)") as exc:
        _a().fetch_users()
    assert SECRET not in str(exc.value)
