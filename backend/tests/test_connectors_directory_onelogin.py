"""OneLogin directory connector (Users API v2), offline: registration, cursor paging, status mapping."""
from grc.modules.connectors.base import DirectoryAdapter
from grc.modules.connectors.providers.directories import OneLoginDirectoryAdapter
from grc.modules.connectors.registry import PROVIDER_REGISTRY

from tests.connector_http_fake import DENY_ALL, SECRET, FakeHTTP, FakeResp, assert_no_secret

TOKEN = FakeResp(200, {"access_token": "tok", "expires_in": 36000})


def _a():
    return OneLoginDirectoryAdapter(console_url=None, credentials={"client_id": "cid", "client_secret": SECRET},
                                    config={"subdomain": "bank"})


def test_registered_non_beta_directory():
    meta = PROVIDER_REGISTRY["onelogin_directory"]
    assert meta.category == "directory" and meta.beta is False and meta.docs_url
    assert issubclass(meta.adapter_cls, DirectoryAdapter)


def test_fetch_follows_after_cursor(monkeypatch):
    def users(url, kw):
        if kw["params"].get("cursor") == "c2":
            return FakeResp(200, [{"id": 2, "email": "zed@bank.com", "username": "zed", "status": 2, "state": 1}])
        page = FakeResp(200, [{"id": 1, "email": "ana@bank.com", "username": "ana", "firstname": "Ana",
                               "lastname": "Diaz", "status": 1, "state": 1}])
        page.headers = {"After-Cursor": "c2"}
        return page

    FakeHTTP([("POST", "bank.onelogin.com/auth/oauth2/v2/token", TOKEN),
              ("GET", "bank.onelogin.com/api/2/users", users)]).install(monkeypatch)
    got = [(u.external_id, u.display_name, u.active) for u in _a().fetch_users()]
    assert got == [("1", "Ana Diaz", True), ("2", None, False)]


def test_rejected_is_clean(monkeypatch):
    FakeHTTP(DENY_ALL).install(monkeypatch)
    res = _a().test_connection()
    assert not res.success and "401" in res.message
    assert_no_secret(res.message)
