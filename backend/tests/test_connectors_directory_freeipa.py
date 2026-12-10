"""FreeIPA / Red Hat IdM directory connector, offline: registration, input validation, the
IPA attribute mapping (list-valued attributes, nsaccountlock), and the sync path into User Management."""
from types import SimpleNamespace

import pytest

from grc.modules.connectors.base import DirectoryAdapter
from grc.modules.connectors.providers.freeipa import FreeIpaDirectoryAdapter, _first, _locked
from grc.modules.connectors.registry import PROVIDER_REGISTRY

from tests.connector_http_fake import DENY_ALL, SECRET, FakeHTTP, FakeResp, assert_no_secret


def _a(url="https://ipa.bank.com", creds=None):
    return FreeIpaDirectoryAdapter(console_url=url, credentials=creds if creds is not None else
                                   {"username": "svc", "password": SECRET}, config={})


def test_registered_non_beta_directory():
    meta = PROVIDER_REGISTRY["freeipa_directory"]
    assert meta.category == "directory" and meta.beta is False and meta.docs_url
    assert issubclass(meta.adapter_cls, DirectoryAdapter)
    assert {f.key: f.kind for f in meta.fields}["password"] == "password"
    assert next(f for f in meta.fields if f.key == "console_url").is_credential is False


def test_non_http_server_url_refused_without_network(monkeypatch):
    FakeHTTP([]).install(monkeypatch)  # any HTTP call would raise
    res = _a(url="ldap://ipa.bank.com").test_connection()
    assert not res.success and "http" in res.message


def test_missing_credentials_do_nothing(monkeypatch):
    FakeHTTP([]).install(monkeypatch)
    assert not _a(creds={}).test_connection().success


def test_bad_password_is_clean(monkeypatch):
    FakeHTTP(DENY_ALL).install(monkeypatch)
    res = _a().test_connection()
    assert not res.success and "401" in res.message
    assert_no_secret(res.message)


def test_ipa_attribute_helpers():
    assert _first({"mail": ["a@b.c", "x@b.c"]}, "mail") == "a@b.c" and _first({"mail": []}, "mail") is None
    assert _locked({"nsaccountlock": True}) and _locked({"nsaccountlock": ["TRUE"]})
    assert not _locked({"nsaccountlock": False}) and not _locked({})


def test_fetch_maps_and_skips_vanished_users(monkeypatch):
    login = FakeResp(200, None)
    login.cookies = {"ipa_session": "MagBearerToken=s1"}

    def rpc(url, kw):
        method = kw["json"]["method"]
        if method == "user_find":
            return FakeResp(200, {"error": None, "result": {"result": [{"uid": ["ana"]}, {"uid": ["gone"]}],
                                                            "count": 2, "truncated": True}})
        return FakeResp(200, {"error": None, "result": {"count": 2, "results": [
            {"result": {"uid": ["ana"], "cn": ["Ana Diaz"], "mail": ["ana@bank.com"], "ipauniqueid": ["u-1"],
                        "nsaccountlock": False}, "error": None},
            {"result": None, "error": "gone: user not found", "error_name": "NotFound"}]}})

    FakeHTTP([("POST", "/ipa/session/login_password", login), ("POST", "/ipa/session/json", rpc)]).install(monkeypatch)
    users = _a().fetch_users()
    assert [(u.external_id, u.email, u.display_name, u.username, u.active) for u in users] == [
        ("u-1", "ana@bank.com", "Ana Diaz", "ana", True)]


def test_sync_directory_imports_ipa_people(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from grc.models import GRCUser
    from grc.modules.connectors.base import DirectoryUser
    from grc.modules.connectors.sync_runner import _sync_directory

    eng = create_engine("sqlite://")
    GRCUser.__table__.metadata.create_all(eng, tables=[GRCUser.__table__])
    db = sessionmaker(bind=eng, future=True)()
    adapter = _a()
    monkeypatch.setattr(adapter, "fetch_users", lambda **kw: [
        DirectoryUser(external_id="u-1", email="ana@bank.com", display_name="Ana Diaz", username="ana"),
        DirectoryUser(external_id="u-2", email="zed@bank.com", display_name="Zed", username="zed", active=False)])
    monkeypatch.setattr(adapter, "fetch_devices", lambda **kw: [])  # hosts: tests/test_connector_devices_identity_directory.py
    res = _sync_directory(adapter, SimpleNamespace(id=9, integration_type="freeipa_directory", category="directory"), db)
    assert res.success and res.details["directory"]["created"] == 1
    assert db.query(GRCUser).filter_by(email="ana@bank.com").one().external_provider == "freeipa_directory"
