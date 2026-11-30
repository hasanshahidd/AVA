"""Contract: Keycloak Admin REST API users (keycloak.org/docs-api/latest/rest-api/index.html#_users).
Token: POST {base}/realms/{realm}/protocol/openid-connect/token (form client_credentials, client_id,
client_secret). GET {base}/admin/realms/{realm}/users?first=&max= -> [UserRepresentation], offset-paged.
On-prem: the adapter is pointed at the mock's base URL."""
import pytest

from grc.modules.connectors.providers.directories import KeycloakDirectoryAdapter
from tests.contracts._directory_kit import Tokens, assert_rejected_cleanly, assert_user, by_id
from tests.vendor_mock import VendorMock

CID, SECRET = "caiva", "kc-secret-1"
PEOPLE = [{"id": f"k{i}", "username": f"user{i}", "email": f"user{i}@bank.example", "firstName": "User",
           "lastName": str(i), "enabled": i != 104, "createdTimestamp": 1764000000000} for i in range(105)]


@pytest.fixture()
def kc(monkeypatch):
    tokens, st = Tokens(), {"expire_after_page1": False, "fail": False}
    m = VendorMock()

    def token(r):
        if (r.form.get("client_id"), r.form.get("client_secret")) != (CID, SECRET):
            return 401, {"error": "unauthorized_client", "error_description": "Invalid client or Invalid client credentials"}
        return tokens.issue(ttl=300)

    def users(r):
        if not tokens.ok(r):
            return 401, {"error": "HTTP 401 Unauthorized"}
        if st["fail"]:
            return 500, {"error": "unknown_error"}
        first, mx = int(r.query.get("first") or 0), int(r.query.get("max") or 100)
        if st["expire_after_page1"] and first == 0:
            tokens.expire_all()
        return PEOPLE[first:first + mx]

    m.route("POST", "/realms/bank/protocol/openid-connect/token", form={"grant_type": "client_credentials"},
            reply=token)
    m.route("GET", "/admin/realms/bank/users", query={"first", "max", "briefRepresentation", "search", "enabled"},
            reply=users)
    base = m.start(monkeypatch)
    yield m, tokens, st, base
    m.stop()


def _a(base, secret=SECRET):
    return KeycloakDirectoryAdapter(console_url=base, credentials={"client_id": CID, "client_secret": secret},
                                    config={"realm": "bank"})


def test_test_connection(kc):
    *_, base = kc
    assert _a(base).test_connection().success
    assert_rejected_cleanly(_a(base, "wrong-secret").test_connection(), SECRET, "wrong-secret")


def test_users_page_by_offset_and_reauth(kc):
    m, tokens, st, base = kc
    st["expire_after_page1"] = True
    users = by_id(_a(base).fetch_users())
    assert len(users) == 105
    assert_user(users["k3"], email="user3@bank.example", name="User 3", username="user3")
    assert users["k104"].active is False
    assert len(tokens.issued) == 2


def test_server_error_is_clean(kc):
    _, _, st, base = kc
    st["fail"] = True
    with pytest.raises(RuntimeError, match=r"\(500\)") as exc:
        _a(base).fetch_users()
    assert SECRET not in str(exc.value)
