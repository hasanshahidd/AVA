"""Identity (sign-in telemetry) and Directory (user import) connectors, offline.

Per connector: test_connection success + failure, one fetch happy path mapping
the vendor's documented response shape into the normalised output, and an auth
failure surfacing as a clean error that never echoes the credential.
Also: the Directory sync upserts GRCUser rows on a real SQLAlchemy session.
"""
import json
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.modules.connectors.base import DirectoryAdapter, SiemAdapter
from grc.modules.connectors.providers.auth0 import Auth0Adapter
from grc.modules.connectors.providers.directories import (
    Auth0DirectoryAdapter, EntraDirectoryAdapter, GoogleDirectoryAdapter, JumpCloudDirectoryAdapter,
    KeycloakDirectoryAdapter, OktaDirectoryAdapter, PingOneDirectoryAdapter)
from grc.modules.connectors.providers.duo import DuoAdapter
from grc.modules.connectors.providers.google_workspace import GoogleWorkspaceAdapter
from grc.modules.connectors.providers.jumpcloud import JumpCloudAdapter
from grc.modules.connectors.providers.keycloak import KeycloakAdapter
from grc.modules.connectors.providers.pingone import PingOneAdapter
from grc.modules.connectors.registry import PROVIDER_REGISTRY

from tests.connector_http_fake import DENY_ALL, SECRET, FakeHTTP, FakeResp, assert_no_secret

TOKEN = FakeResp(200, {"access_token": "tok", "expires_in": 3600})

_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_SA_JSON = json.dumps({
    "client_email": "caiva@proj.iam.gserviceaccount.com",
    "private_key": _KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()).decode(),
})


def _mk(cls, url=None, creds=None, cfg=None):
    return cls(console_url=url, credentials=creds or {}, config=cfg or {})


PING = dict(creds={"client_id": "cid", "client_secret": SECRET}, cfg={"region": "eu", "environment_id": "env1"})
GOOGLE = dict(creds={"service_account_json": _SA_JSON}, cfg={"admin_email": "admin@bank.com"})
AUTH0 = dict(url="https://bank.eu.auth0.com", creds={"client_id": "cid", "client_secret": SECRET})
KC = dict(url="https://sso.bank.local", creds={"client_id": "caiva", "client_secret": SECRET}, cfg={"realm": "bank"})
JC = dict(creds={"api_key": SECRET})
DUO = dict(creds={"integration_key": "DIXXXXXXXXXXXXXXXXXX", "secret_key": SECRET},
           cfg={"api_host": "api-abc123.duosecurity.com"})
ENTRA = dict(creds={"tenant_id": "t1", "client_id": "cid", "client_secret": SECRET})
OKTA = dict(url="https://bank.okta.com", creds={"api_token": SECRET})


# ─── Identity: event feeds ──────────────────────────────────────────

IDENTITY_CASES = {
    "pingone": (PingOneAdapter, PING, [
        ("POST", "auth.pingone.eu/env1/as/token", TOKEN),
        ("GET", "api.pingone.eu/v1/environments/env1/activities", FakeResp(200, {"_embedded": {"activities": [
            {"id": "a1", "recordedAt": "2026-11-01T10:00:00Z", "action": {"type": "USER.ACCESS_DENIED"},
             "result": {"status": "FAILED", "description": "Bad password"},
             "actors": {"user": {"name": "alice"}}}]}})),
    ], dict(id="a1", severity="low", rule="USER.ACCESS_DENIED", who="alice")),
    "google_workspace": (GoogleWorkspaceAdapter, GOOGLE, [
        ("POST", "oauth2.googleapis.com/token", TOKEN),
        ("GET", "reports/v1/activity/users/all/applications/login", FakeResp(200, {"items": [
            {"id": {"time": "2026-11-01T10:00:00Z", "uniqueQualifier": "q1"}, "actor": {"email": "bob@bank.com"},
             "ipAddress": "203.0.113.4", "events": [{"type": "login", "name": "suspicious_login"}]}]})),
    ], dict(id="q1:suspicious_login", severity="high", rule="suspicious_login", who="bob@bank.com",
            ip="203.0.113.4")),
    "duo": (DuoAdapter, DUO, [
        ("GET", "api-abc123.duosecurity.com/admin/v2/logs/authentication", FakeResp(200, {
            "stat": "OK", "response": {"authlogs": [
                {"txid": "tx1", "timestamp": 1764000000, "result": "fraud", "reason": "user_marked_fraud",
                 "user": {"name": "carol"}, "access_device": {"ip": "198.51.100.7", "hostname": "lap-1"}}]}})),
    ], dict(id="tx1", severity="high", rule="duo_auth_fraud", who="carol", ip="198.51.100.7")),
    "jumpcloud": (JumpCloudAdapter, JC, [
        ("POST", "api.jumpcloud.com/insights/directory/v1/events", FakeResp(200, [
            {"id": "e1", "event_type": "user_login_attempt", "success": False, "client_ip": "192.0.2.9",
             "initiated_by": {"username": "dave"}, "timestamp": "2026-11-01T10:00:00Z"}])),
    ], dict(id="e1", severity="low", rule="user_login_attempt", who="dave", ip="192.0.2.9")),
    "auth0": (Auth0Adapter, AUTH0, [
        ("POST", "bank.eu.auth0.com/oauth/token", TOKEN),
        ("GET", "bank.eu.auth0.com/api/v2/logs", FakeResp(200, [
            {"log_id": "l1", "date": "2026-11-01T10:00:00Z", "type": "pwd_leak", "ip": "192.0.2.1",
             "user_name": "erin", "description": "Breached password"}])),
    ], dict(id="l1", severity="high", rule="auth0_pwd_leak", who="erin", ip="192.0.2.1")),
    "keycloak": (KeycloakAdapter, KC, [
        ("POST", "sso.bank.local/realms/bank/protocol/openid-connect/token", TOKEN),
        ("GET", "sso.bank.local/admin/realms/bank/events", FakeResp(200, [
            {"id": "k1", "time": int(datetime.now(timezone.utc).timestamp() * 1000), "type": "LOGIN_ERROR", "error": "user_temporarily_disabled",
             "ipAddress": "192.0.2.2", "details": {"username": "frank"}}])),
    ], dict(id="k1", severity="medium", rule="LOGIN_ERROR", who="frank", ip="192.0.2.2")),
}


@pytest.mark.parametrize("key", IDENTITY_CASES)
def test_identity_registered_non_beta(key):
    meta = PROVIDER_REGISTRY[key]
    assert meta.category == "identity" and meta.beta is False and meta.docs_url
    assert issubclass(meta.adapter_cls, SiemAdapter)
    secret_fields = [f for f in meta.fields if f.kind in ("password", "textarea")]
    assert secret_fields and all(f.is_credential for f in secret_fields)


@pytest.mark.parametrize("key", IDENTITY_CASES)
def test_identity_test_connection_ok(key, monkeypatch):
    cls, conf, routes, _ = IDENTITY_CASES[key]
    FakeHTTP(routes).install(monkeypatch)
    res = _mk(cls, **conf).test_connection()
    assert res.success, res.message


@pytest.mark.parametrize("key", IDENTITY_CASES)
def test_identity_test_connection_rejected(key, monkeypatch):
    cls, conf, _, _ = IDENTITY_CASES[key]
    FakeHTTP(DENY_ALL).install(monkeypatch)
    res = _mk(cls, **conf).test_connection()
    assert not res.success and "401" in res.message
    assert_no_secret(res.message)


@pytest.mark.parametrize("key", IDENTITY_CASES)
def test_identity_fetch_maps_events(key, monkeypatch):
    cls, conf, routes, want = IDENTITY_CASES[key]
    FakeHTTP(routes).install(monkeypatch)
    events = _mk(cls, **conf).fetch_events(since=datetime.utcnow() - timedelta(days=1))  # naive, like last_sync_at
    assert len(events) == 1
    e = events[0]
    assert e.source_event_id == want["id"] and e.severity == want["severity"] and e.rule_name == want["rule"]
    assert want["who"] in e.message and e.cve_ids == []
    assert e.timestamp.tzinfo is not None
    if "ip" in want:
        assert e.affected_ip == want["ip"]


@pytest.mark.parametrize("key", IDENTITY_CASES)
def test_identity_auth_failure_is_clean_error(key, monkeypatch):
    cls, conf, _, _ = IDENTITY_CASES[key]
    FakeHTTP(DENY_ALL).install(monkeypatch)
    adapter = _mk(cls, **conf)
    with pytest.raises(RuntimeError, match="401") as exc:
        adapter.fetch_events()
    assert_no_secret(exc.value)
    result = adapter.run_sync()  # the sync path logs + reports, never raises
    assert not result.success and result.errors
    assert_no_secret(result.errors)


def test_duo_signs_requests(monkeypatch):
    http = FakeHTTP(IDENTITY_CASES["duo"][2]).install(monkeypatch)
    _mk(DuoAdapter, **DUO).fetch_events()
    _, _, kw = http.calls[0]
    ikey, sig = kw["auth"]
    assert ikey == DUO["creds"]["integration_key"] and len(sig) == 40 and SECRET not in sig
    assert kw["headers"]["Date"] and kw["params"]["maxtime"] > kw["params"]["mintime"]


def test_duo_rejects_foreign_host():
    res = _mk(DuoAdapter, creds=DUO["creds"], cfg={"api_host": "evil.example.com"}).test_connection()
    assert not res.success and "duosecurity.com" in res.message


def test_auth0_rejects_non_http_domain():
    res = _mk(Auth0Adapter, url="ftp://bank.auth0.com", creds=AUTH0["creds"]).test_connection()
    assert not res.success and "http" in res.message


def test_google_rejects_bad_service_account_json():
    res = _mk(GoogleWorkspaceAdapter, creds={"service_account_json": "not json"},
              cfg=GOOGLE["cfg"]).test_connection()
    assert not res.success and "JSON" in res.message


def test_entra_no_longer_triggers_consent_popup():
    # client-credentials → the setup modal must not start a browser OAuth consent flow.
    assert PROVIDER_REGISTRY["entra"].auth_method == "client_credentials"


# ─── Directory: user import ─────────────────────────────────────────

def _okta_users(url, kw):
    if "filter" in (kw.get("params") or {}):   # the DEPROVISIONED listing: nobody here
        return FakeResp(200, [])
    if "after=" in url:
        return FakeResp(200, [{"id": "o2", "status": "SUSPENDED", "profile": {"login": "z@bank.com", "email": "z@bank.com"}}])
    return FakeResp(200, [{"id": "o1", "status": "ACTIVE", "profile": {
        "login": "amy@bank.com", "email": "amy@bank.com", "firstName": "Amy", "lastName": "Ng"}}],
        links={"next": {"url": "https://bank.okta.com/api/v1/users?after=o1&limit=200"}})


DIRECTORY_CASES = {
    "entra_directory": (EntraDirectoryAdapter, ENTRA, [
        ("POST", "login.microsoftonline.com/t1/oauth2/v2.0/token", TOKEN),
        ("GET", "skiptoken", FakeResp(200, {"value": [
            {"id": "u2", "userPrincipalName": "zed@bank.com", "displayName": "Zed", "accountEnabled": False}]})),
        ("GET", "graph.microsoft.com/v1.0/users", FakeResp(200, {"value": [
            {"id": "u1", "mail": "Amy@Bank.com", "displayName": "Amy Ng", "accountEnabled": True}],
            "@odata.nextLink": "https://graph.microsoft.com/v1.0/users?$skiptoken=abc"})),
    ], ("u1", "Amy@Bank.com", "Amy Ng")),
    "okta_directory": (OktaDirectoryAdapter, OKTA, [("GET", "bank.okta.com/api/v1/users", _okta_users)],
                       ("o1", "amy@bank.com", "Amy Ng")),
    "google_directory": (GoogleDirectoryAdapter, GOOGLE, [
        ("POST", "oauth2.googleapis.com/token", TOKEN),
        ("GET", "directory/v1/users", FakeResp(200, {"users": [
            {"id": "g1", "primaryEmail": "amy@bank.com", "name": {"fullName": "Amy Ng"}, "suspended": False},
            {"id": "g2", "primaryEmail": "zed@bank.com", "name": {"fullName": "Zed"}, "suspended": True}]})),
    ], ("g1", "amy@bank.com", "Amy Ng")),
    "jumpcloud_directory": (JumpCloudDirectoryAdapter, JC, [
        ("GET", "console.jumpcloud.com/api/systemusers", FakeResp(200, {"totalCount": 2, "results": [
            {"_id": "j1", "email": "amy@bank.com", "firstname": "Amy", "lastname": "Ng", "username": "amy",
             "activated": True, "suspended": False},
            {"_id": "j2", "email": "zed@bank.com", "username": "zed", "activated": True, "suspended": True}]})),
    ], ("j1", "amy@bank.com", "Amy Ng")),
    "keycloak_directory": (KeycloakDirectoryAdapter, KC, [
        ("POST", "protocol/openid-connect/token", TOKEN),
        ("GET", "admin/realms/bank/users", FakeResp(200, [
            {"id": "k1", "username": "amy", "email": "amy@bank.com", "firstName": "Amy", "lastName": "Ng",
             "enabled": True},
            {"id": "k2", "username": "zed", "email": "zed@bank.com", "enabled": False}])),
    ], ("k1", "amy@bank.com", "Amy Ng")),
    "pingone_directory": (PingOneDirectoryAdapter, PING, [
        ("POST", "as/token", TOKEN),
        ("GET", "environments/env1/users", FakeResp(200, {"_embedded": {"users": [
            {"id": "p1", "username": "amy", "email": "amy@bank.com", "name": {"given": "Amy", "family": "Ng"},
             "enabled": True},
            {"id": "p2", "username": "zed", "email": "zed@bank.com", "enabled": False}]}, "_links": {}})),
    ], ("p1", "amy@bank.com", "Amy Ng")),
    "auth0_directory": (Auth0DirectoryAdapter, AUTH0, [
        ("POST", "/oauth/token", TOKEN),
        ("GET", "/api/v2/users", FakeResp(200, [
            {"user_id": "auth0|a1", "email": "amy@bank.com", "name": "Amy Ng", "blocked": False},
            {"user_id": "auth0|a2", "email": "zed@bank.com", "name": "Zed", "blocked": True}])),
    ], ("auth0|a1", "amy@bank.com", "Amy Ng")),
}


@pytest.mark.parametrize("key", DIRECTORY_CASES)
def test_directory_registered_non_beta(key):
    meta = PROVIDER_REGISTRY[key]
    assert meta.category == "directory" and meta.beta is False and meta.docs_url
    assert issubclass(meta.adapter_cls, DirectoryAdapter)
    assert meta.adapter_cls.category == "directory"


@pytest.mark.parametrize("key", DIRECTORY_CASES)
def test_directory_test_connection_ok(key, monkeypatch):
    cls, conf, routes, _ = DIRECTORY_CASES[key]
    FakeHTTP(routes).install(monkeypatch)
    res = _mk(cls, **conf).test_connection()
    assert res.success, res.message


@pytest.mark.parametrize("key", DIRECTORY_CASES)
def test_directory_test_connection_rejected(key, monkeypatch):
    cls, conf, _, _ = DIRECTORY_CASES[key]
    FakeHTTP(DENY_ALL).install(monkeypatch)
    res = _mk(cls, **conf).test_connection()
    assert not res.success and "401" in res.message
    assert_no_secret(res.message)


@pytest.mark.parametrize("key", DIRECTORY_CASES)
def test_directory_fetch_maps_users(key, monkeypatch):
    cls, conf, routes, (ext_id, email, name) = DIRECTORY_CASES[key]
    FakeHTTP(routes).install(monkeypatch)
    users = _mk(cls, **conf).fetch_users()
    assert len(users) == 2  # second page / second row followed
    u = users[0]
    assert (u.external_id, u.email, u.display_name, u.active) == (ext_id, email, name, True)
    assert users[1].active is False


@pytest.mark.parametrize("key", DIRECTORY_CASES)
def test_directory_auth_failure_is_clean_error(key, monkeypatch):
    cls, conf, _, _ = DIRECTORY_CASES[key]
    FakeHTTP(DENY_ALL).install(monkeypatch)
    with pytest.raises(RuntimeError, match="401") as exc:
        _mk(cls, **conf).fetch_users()
    assert_no_secret(exc.value)


def test_okta_directory_refuses_cross_origin_next_link(monkeypatch):
    page = FakeResp(200, [{"id": "o1", "status": "ACTIVE", "profile": {"email": "amy@bank.com"}}],
                    links={"next": {"url": "https://evil.example.com/steal"}})
    http = FakeHTTP([("GET", "bank.okta.com/api/v1/users",
                      lambda url, kw: FakeResp(200, []) if "filter" in (kw.get("params") or {}) else page)
                     ]).install(monkeypatch)
    assert len(_mk(OktaDirectoryAdapter, **OKTA).fetch_users()) == 1
    assert all("evil" not in url for _, url, _ in http.calls)


# ─── Directory sync → GRCUser upsert (real session) ─────────────────

@pytest.fixture()
def db():
    from grc.models import GRCUser
    eng = create_engine("sqlite://")
    GRCUser.__table__.metadata.create_all(eng, tables=[GRCUser.__table__])
    s = sessionmaker(bind=eng, future=True)()
    yield s
    s.close()


def test_sync_directory_upserts_users(db):
    from types import SimpleNamespace
    from grc.models import GRCUser
    from grc.modules.connectors import sync_runner
    from grc.modules.connectors.base import DirectoryUser

    db.add(GRCUser(username="amy-local", email="amy@bank.com", password_hash="x", display_name="old"))
    db.commit()
    adapter = _mk(EntraDirectoryAdapter, **ENTRA)
    adapter.fetch_users = lambda **kw: [
        DirectoryUser(external_id="u1", email="Amy@Bank.com", display_name="Amy Ng"),   # matches by email
        DirectoryUser(external_id="u2", email="zed@bank.com", display_name="Zed", active=False),
        DirectoryUser(external_id="u3", email="new@bank.com", display_name="New Person"),
        DirectoryUser(external_id="u4", email="not-an-email", display_name="Junk"),
    ]
    adapter.fetch_devices = lambda **kw: []  # the Intune list: tests/test_connector_devices_identity_directory.py
    conn = SimpleNamespace(id=1, integration_type="entra_directory", category="directory")
    result = sync_runner._dispatch_sync(adapter, conn, db)

    d = result.details["directory"]
    assert result.success and (d["created"], d["updated"], d["skipped"], d["deactivated"]) == (1, 1, 2, 0)
    amy = db.query(GRCUser).filter(GRCUser.email == "amy@bank.com").one()
    # Linked under the SAME provider key the Entra SSO sign-in uses.
    assert (amy.external_provider, amy.external_id, amy.display_name) == ("entra_id", "u1", "Amy Ng")
    new = db.query(GRCUser).filter(GRCUser.email == "new@bank.com").one()
    assert new.external_provider == "entra_id" and new.password_hash.startswith("$2")
    assert db.query(GRCUser).filter(GRCUser.email == "zed@bank.com").first() is None  # disabled: not created

    again = sync_runner._dispatch_sync(adapter, conn, db)  # idempotent re-run
    assert again.details["directory"]["created"] == 0
    assert db.query(GRCUser).count() == 2


def test_sync_directory_fetch_failure_reports_error(db):
    from types import SimpleNamespace
    from grc.modules.connectors import sync_runner

    class Broken(DirectoryAdapter):
        provider = "broken"

        def test_connection(self):
            raise NotImplementedError

        def fetch_users(self, *, limit=20000):
            raise RuntimeError("Okta rejected the credentials (401) during user list.")

    conn = SimpleNamespace(id=2, integration_type="broken", category="directory")
    result = sync_runner._dispatch_sync(_mk(Broken), conn, db)
    assert not result.success and "401" in result.errors[0]


def test_identity_and_directory_categories_listed():
    from grc.modules.connectors.router import _connector_categories
    cats = _connector_categories()
    assert {"identity", "directory", "pentest", "easm_source", "edr"} <= set(cats)


def test_since_window_respected_for_keycloak(monkeypatch):
    old = int((datetime.now(timezone.utc) - timedelta(days=3)).timestamp() * 1000)
    FakeHTTP([("POST", "token", TOKEN), ("GET", "/events", FakeResp(200, [
        {"id": "old", "time": old, "type": "LOGIN"},
        {"id": "new", "time": int(datetime.now(timezone.utc).timestamp() * 1000), "type": "LOGIN"}]))]
    ).install(monkeypatch)
    events = _mk(KeycloakAdapter, **KC).fetch_events(since=datetime.utcnow() - timedelta(days=1))
    assert [e.source_event_id for e in events] == ["new"]
