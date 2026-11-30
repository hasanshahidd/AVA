"""Directory (LDAP/AD) password sign-in: the /auth/login hook + the admin Test sign-in.

No network: ldap3's Server/Connection are monkeypatched with a fake that records
every bind. The login handler is called directly against sqlite tenant/master DBs."""
import os

os.environ.setdefault("SESSION_SECRET", "test-ldap-login")

import importlib
import json
import ssl

import bcrypt
import ldap3
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.requests import Request

from grc.models import AuditLog, GRCUser, IdentityProviderConfig, PasswordPolicy, Tenant
auth_router = importlib.import_module("grc.routers.auth_router")  # the package re-exports the APIRouter objects
sso_router = importlib.import_module("grc.routers.sso_router")
from grc.schemas import UserLogin
from grc.services import ldap_login

GOOD = "Ad-Passw0rd!"
DN = "CN=Alice Khan,OU=IT,DC=bank,DC=local"


class FakeLdap:
    """Stands in for ldap3. `down=True` makes open() fail like an unreachable DC."""

    def __init__(self):
        self.down = False
        self.starttls_ok = True
        self.servers = []
        self.binds = []

    def install(self, monkeypatch):
        fake = self

        class Server:
            def __init__(self, url, **kw):
                fake.servers.append((url, kw))

        class Connection:
            def __init__(self, server, user=None, password=None, **kw):
                self.user, self.password, self.kw = user, password, kw
                self.tls = False

            def open(self):
                if fake.down:
                    raise ldap3.core.exceptions.LDAPSocketOpenError("connection refused")

            def start_tls(self):
                self.tls = fake.starttls_ok
                return fake.starttls_ok

            def bind(self):
                fake.binds.append({"user": self.user, "password": self.password, "kw": self.kw})
                return self.password == GOOD

            def unbind(self):
                pass

        monkeypatch.setattr(ldap3, "Server", Server)
        monkeypatch.setattr(ldap3, "Connection", Connection)
        return self


@pytest.fixture
def fake(monkeypatch):
    return FakeLdap().install(monkeypatch)


@pytest.fixture
def env(monkeypatch):
    def mk():
        e = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        return e, sessionmaker(bind=e)

    teng, TS = mk()
    for m in (GRCUser, PasswordPolicy, IdentityProviderConfig, AuditLog):
        m.__table__.create(teng)
    meng, MS = mk()
    Tenant.__table__.create(meng)
    master = MS()
    master.add(Tenant(id=1, name="Bank", slug="bank", subdomain="bank", is_active=True))
    master.commit()
    monkeypatch.setattr(auth_router, "open_tenant_session", lambda slug: TS())
    tdb = TS()
    tdb.add(IdentityProviderConfig(tenant_id=1, provider="ldap", ldap_server="ldap://dc01.bank.local:389",
                                   ldap_login_enabled=True))
    tdb.add_all([
        GRCUser(username="admin", email="admin@bank.pk", is_active=True,
                password_hash=bcrypt.hashpw(b"Local-Adm1n!", bcrypt.gensalt()).decode()),
        # an imported directory user: unloginable local hash, DN from the import
        GRCUser(username="alice", email="alice@bank.pk", is_active=True, external_provider="ldap",
                external_id=DN, password_hash=bcrypt.hashpw(b"random-unknown", bcrypt.gensalt()).decode()),
    ])
    tdb.commit()
    yield {"master": master, "tdb": tdb}
    master.close()
    tdb.close()


def _login(env, username, password):
    req = Request({"type": "http", "method": "POST", "path": "/auth/login", "headers": []})
    try:
        r = auth_router.login(UserLogin(username=username, password=password), req, "bank", env["master"])
        return r.status_code, json.loads(r.body)
    except HTTPException as exc:
        return exc.status_code, exc.detail


def _user(env, name):
    env["tdb"].expire_all()
    return env["tdb"].query(GRCUser).filter(GRCUser.username == name).one()


def test_directory_user_signs_in_with_ad_password_over_verified_tls(env, fake):
    code, body = _login(env, "alice", GOOD)
    assert code == 200 and body["user"]["username"] == "alice" and body["access_token"]
    (b,) = fake.binds
    assert b["user"] == DN  # binds as the DN recorded at import, never the typed name
    assert b["kw"]["receive_timeout"] == ldap_login.RECEIVE_TIMEOUT_S
    url, kw = fake.servers[0]
    assert kw["connect_timeout"] == ldap_login.CONNECT_TIMEOUT_S and kw["use_ssl"] is False
    assert kw["tls"].validate == ssl.CERT_REQUIRED
    # the AD password is never stored
    assert not bcrypt.checkpw(GOOD.encode(), _user(env, "alice").password_hash.encode())


def test_ldaps_url_uses_ssl_and_starttls_failure_refuses_without_binding(env, fake):
    assert ldap_login.bind_as("ldaps://dc01:636", DN, GOOD) == (True, "ok")
    assert fake.servers[-1][1]["use_ssl"] is True
    fake.starttls_ok = False
    ok, reason = ldap_login.bind_as("ldap://dc01:389", DN, GOOD)
    assert not ok and "StartTLS" in reason and len(fake.binds) == 1  # no plaintext bind


@pytest.mark.parametrize("name", ["*", "*)(uid=*))(|(uid=*", "alice)(|(objectClass=*)", "admin\\2a", "CN=Alice Khan,OU=IT,DC=bank,DC=local"])
def test_injection_characters_never_reach_ldap(env, fake, name):
    code, detail = _login(env, name, GOOD)
    assert code == 401 and detail == "Invalid username or password"
    assert fake.servers == [] and fake.binds == []


def test_empty_password_refused_before_binding(env, fake):
    assert _login(env, "alice", "") == (401, "Invalid username or password")
    assert fake.servers == [] and fake.binds == []
    assert ldap_login.bind_as("ldap://dc01", DN, "")[0] is False
    assert ldap_login.bind_as("ldap://dc01", DN, None)[0] is False


def test_bind_failure_is_generic_invalid_credentials(env, fake):
    wrong = _login(env, "alice", "nope")
    unknown = _login(env, "nobody@bank.pk", "nope")
    assert wrong == unknown == (401, "Invalid username or password")
    fake.down = True
    assert _login(env, "alice", GOOD) == (401, "Invalid username or password")


def test_local_admin_unaffected_when_ldap_down(env, fake):
    fake.down = True
    # worst case: the sync matched the admin's email and marked them directory-managed
    u = _user(env, "admin")
    u.external_provider, u.external_id = "ldap", "CN=Admin,DC=bank,DC=local"
    env["tdb"].commit()
    code, body = _login(env, "admin@bank.pk", "Local-Adm1n!")
    assert code == 200 and body["user"]["username"] == "admin"
    assert fake.binds == []  # local password succeeded first; LDAP never consulted
    assert _login(env, "admin", "wrong")[0] == 401  # LDAP down -> plain 401, not a 500


def test_setting_off_means_ldap_never_tried(env, fake):
    cfg = env["tdb"].query(IdentityProviderConfig).one()
    cfg.ldap_login_enabled = False
    env["tdb"].commit()
    assert _login(env, "alice", GOOD)[0] == 401
    assert fake.servers == [] and fake.binds == []


def test_lockout_counts_ldap_failures(env, fake, monkeypatch):
    monkeypatch.setenv("AUTH_ACCOUNT_LOCKOUT_ENABLED", "true")
    for _ in range(5):
        assert _login(env, "alice", "nope")[0] == 401
    assert _user(env, "alice").failed_login_attempts == 5
    binds = len(fake.binds)
    assert _login(env, "alice", GOOD)[0] == 423  # locked even with the right AD password
    assert len(fake.binds) == binds  # a locked account never reaches the directory


def test_audit_rows_written_without_the_password(env, fake):
    _login(env, "alice", "nope")
    _login(env, "alice", GOOD)
    env["tdb"].expire_all()
    rows = env["tdb"].query(AuditLog).order_by(AuditLog.id).all()
    assert [r.action for r in rows] == ["login_ldap_failed", "login_ldap"]
    assert all(r.resource_id == _user(env, "alice").id and r.tenant_id == 1 for r in rows)
    blob = json.dumps([r.changes for r in rows])
    assert GOOD not in blob and "nope" not in blob


def test_admin_test_signin_reports_reason_without_session(env, fake, monkeypatch):
    monkeypatch.setattr(sso_router, "_require_admin", lambda *a: None)
    t = lambda u, p: sso_router.test_ldap_signin(sso_router.LdapSigninTestBody(username=u, password=p),
                                                 env["tdb"], None, None)
    assert t("alice", GOOD) == {"ok": True, "reason": "ok", "login_enabled": True}
    assert t("alice", "")["ok"] is False and len(fake.binds) == 1
    assert "local account" in t("admin", "x")["reason"]
    assert "No user" in t("ghost", "x")["reason"]
    r = t("alice", "nope")
    assert r["ok"] is False and "invalid credentials" in r["reason"]
    assert (_user(env, "alice").failed_login_attempts or 0) == 0  # no lockout bookkeeping
