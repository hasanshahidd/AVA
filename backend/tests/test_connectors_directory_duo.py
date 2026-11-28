"""Cisco Duo directory connector (Admin API v1 users), offline: registration, signed request,
status mapping and next_offset paging."""
import pytest

from grc.modules.connectors.base import DirectoryAdapter
from grc.modules.connectors.providers.directories import DuoDirectoryAdapter
from grc.modules.connectors.registry import PROVIDER_REGISTRY

from tests.connector_http_fake import DENY_ALL, SECRET, FakeHTTP, FakeResp, assert_no_secret

CONF = dict(credentials={"integration_key": "DIXXXXXXXXXXXXXXXXXX", "secret_key": SECRET},
            config={"api_host": "api-abc123.duosecurity.com"})


def _a(**over):
    return DuoDirectoryAdapter(console_url=None, **{**CONF, **over})


def test_registered_non_beta_directory():
    meta = PROVIDER_REGISTRY["duo_directory"]
    assert meta.category == "directory" and meta.beta is False and meta.docs_url
    assert issubclass(meta.adapter_cls, DirectoryAdapter)


def test_foreign_api_host_refused():
    with pytest.raises(ValueError):
        _a(config={"api_host": "evil.example.com"}).fetch_users()


def test_fetch_pages_and_maps_status(monkeypatch):
    def users(url, kw):
        if kw["params"]["offset"] == 0:
            return FakeResp(200, {"stat": "OK", "metadata": {"next_offset": 300, "total_objects": 2}, "response": [
                {"user_id": "DU1", "username": "ana", "email": "ana@bank.com", "realname": "Ana Diaz", "status": "active"}]})
        return FakeResp(200, {"stat": "OK", "metadata": {"total_objects": 2}, "response": [
            {"user_id": "DU2", "username": "zed", "email": "zed@bank.com", "firstname": "Zed", "lastname": "Old",
             "status": "disabled"}]})

    http = FakeHTTP([("GET", "api-abc123.duosecurity.com/admin/v1/users", users)]).install(monkeypatch)
    users_ = _a().fetch_users()
    assert [(u.external_id, u.display_name, u.active) for u in users_] == [("DU1", "Ana Diaz", True),
                                                                           ("DU2", "Zed Old", False)]
    _, _, kw = http.calls[0]
    assert kw["headers"]["Date"] and kw["auth"][0] == "DIXXXXXXXXXXXXXXXXXX" and kw["auth"][1] != SECRET


def test_rejected_is_clean(monkeypatch):
    FakeHTTP(DENY_ALL).install(monkeypatch)
    res = _a().test_connection()
    assert not res.success and "401" in res.message
    assert_no_secret(res.message)
