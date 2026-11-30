"""LDAP first sign-in creates the account (opt-in): off by default, bind as the typed UPN
over TLS, own-entry lookup with an escaped filter + nested group rule, the default role,
an audit row, refusal on a clash with a local account, and the per-name rate limit.
ldap3 is a fake that records binds and searches; no network."""
import os

os.environ.setdefault("SESSION_SECRET", "test-ldap-first-sign-in")

import importlib
import json

import bcrypt
import ldap3
import pytest
from ldap3.utils.conv import escape_filter_chars
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.requests import Request

from grc.models import (AuditLog, GRCUser, IdentityProviderConfig, LdapLoginAttempt, PasswordPolicy, Role,
                        Tenant, UserRole)
from grc.schemas import UserLogin
from grc.services import ldap_jit

auth_router = importlib.import_module("grc.routers.auth_router")
sso_router = importlib.import_module("grc.routers.sso_router")

GOOD = "Ad-Passw0rd!"
BOB_DN = "CN=Bob Ali,OU=Ops,DC=bank,DC=local"
GROUP = "CN=CAIVA Users,OU=Groups,DC=bank,DC=local"


class FakeLdap:
    def __init__(self):
        self.binds, self.searches = [], []
        self.entries = {"bob@bank.pk": {"dn": BOB_DN, "mail": "Bob.Ali@bank.pk", "displayName": "Bob Ali",
                                        "groups": [GROUP]}}

    def install(self, monkeypatch):
        fake = self

        class Server:
            def __init__(self, url, **kw):
                pass

        class Connection:
            def __init__(self, server, user=None, password=None, **kw):
                self.user, self.password, self.response = user, password, []

            def open(self):
                pass

            def start_tls(self):
                return True

            def bind(self):
                fake.binds.append(self.user)
                return self.password == GOOD

            def search(self, base, flt, **kw):
                fake.searches.append((base, flt))
                e = fake.entries.get(self.user)
                in_group = e and (":=" not in flt or any(
                    escape_filter_chars(g) in flt for g in e["groups"]))
                self.response = [{"type": "searchResEntry", "dn": e["dn"],
                                  "attributes": {"mail": [e["mail"]], "displayName": e["displayName"]}}] if in_group else []
                return bool(self.response)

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
    for m in (GRCUser, PasswordPolicy, IdentityProviderConfig, AuditLog, Role, UserRole, LdapLoginAttempt):
        m.__table__.create(teng)
    meng, MS = mk()
    Tenant.__table__.create(meng)
    master = MS()
    master.add(Tenant(id=1, name="Bank", slug="bank", subdomain="bank", is_active=True))
    master.commit()
    monkeypatch.setattr(auth_router, "open_tenant_session", lambda slug: TS())
    tdb = TS()
    tdb.add(Role(id=7, tenant_id=1, name="Requester"))
    tdb.add(IdentityProviderConfig(tenant_id=1, provider="ldap", ldap_server="ldaps://dc01.bank.local:636",
                                   ldap_base_dn="DC=bank,DC=local", ldap_login_enabled=True,
                                   ldap_jit_enabled=True, ldap_jit_role_id=7))
    tdb.add(GRCUser(username="admin", email="admin@bank.pk", is_active=True,
                    password_hash=bcrypt.hashpw(b"Local-Adm1n!", bcrypt.gensalt()).decode()))
    tdb.commit()
    yield {"master": master, "tdb": tdb}
    master.close()
    tdb.close()


def _cfg(env, **kw):
    cfg = env["tdb"].query(IdentityProviderConfig).one()
    for k, v in kw.items():
        setattr(cfg, k, v)
    env["tdb"].commit()


def _login(env, username, password):
    req = Request({"type": "http", "method": "POST", "path": "/auth/login", "headers": []})
    try:
        r = auth_router.login(UserLogin(username=username, password=password), req, "bank", env["master"])
        return r.status_code, json.loads(r.body)
    except HTTPException as exc:
        return exc.status_code, exc.detail


def _users(env):
    env["tdb"].expire_all()
    return {u.email: u for u in env["tdb"].query(GRCUser)}


def _actions(env):
    env["tdb"].expire_all()
    return [a.action for a in env["tdb"].query(AuditLog).order_by(AuditLog.id)]


def test_off_by_default_means_unknown_users_never_reach_ldap(env, fake):
    _cfg(env, ldap_jit_enabled=False)
    assert _login(env, "bob@bank.pk", GOOD) == (401, "Invalid username or password")
    assert fake.binds == [] and "bob.ali@bank.pk" not in _users(env)


def test_first_sign_in_creates_the_account_with_role_and_audit(env, fake):
    code, body = _login(env, "Bob@Bank.pk", GOOD)
    assert code == 200 and body["user"]["email"] == "bob.ali@bank.pk"
    assert fake.binds == ["bob@bank.pk"]  # bound as the typed UPN, lower-cased
    base, flt = fake.searches[0]
    assert base == "DC=bank,DC=local" and flt == "(|(userPrincipalName=bob@bank.pk)(mail=bob@bank.pk))"
    u = _users(env)["bob.ali@bank.pk"]
    assert (u.username, u.display_name, u.external_provider, u.external_id) == (
        "bob.ali@bank.pk", "Bob Ali", "ldap", BOB_DN)
    assert not bcrypt.checkpw(GOOD.encode(), u.password_hash.encode())  # the AD password is never stored
    (ur,) = env["tdb"].query(UserRole).all()
    assert (ur.user_id, ur.role_id, ur.tenant_id) == (u.id, 7, 1)
    assert "user_created_ldap_first_sign_in" in _actions(env)
    assert GOOD not in json.dumps([a.changes for a in env["tdb"].query(AuditLog)])

    # next time the account exists: the normal directory path binds as the recorded DN
    fake.binds.clear()
    assert _login(env, "bob.ali@bank.pk", GOOD)[0] == 200
    assert fake.binds == [BOB_DN] and env["tdb"].query(GRCUser).count() == 2


def test_required_group_uses_the_nested_rule_and_refuses_non_members(env, fake):
    _cfg(env, ldap_jit_group_dn="CN=Other(Team),DC=bank,DC=local")
    assert _login(env, "bob@bank.pk", GOOD)[0] == 401
    flt = fake.searches[0][1]
    assert "memberOf:1.2.840.113556.1.4.1941:=CN=Other\\28Team\\29,DC=bank,DC=local" in flt  # escaped
    assert "bob.ali@bank.pk" not in _users(env)
    _cfg(env, ldap_jit_group_dn=GROUP)
    assert _login(env, "bob@bank.pk", GOOD)[0] == 200


@pytest.mark.parametrize("name", ["*", "bob)(mail=*)@bank.pk", "admin\\2a@bank.pk", "CN=Bob,DC=bank,DC=local",
                                  "bob@bank.pk)(|(x=*"])
def test_filter_and_dn_characters_never_reach_ldap(env, fake, name):
    assert _login(env, name, GOOD)[0] == 401
    assert fake.binds == [] and fake.searches == []


def test_email_of_a_local_account_is_refused_not_linked(env, fake):
    fake.entries["bob@bank.pk"]["mail"] = "admin@bank.pk"
    assert _login(env, "bob@bank.pk", GOOD)[0] == 401
    admin = _users(env)["admin@bank.pk"]
    assert admin.external_provider is None and env["tdb"].query(UserRole).count() == 0
    assert _actions(env)[-1] == "login_ldap_first_refused"


def test_wrong_passwords_lock_the_name(env, fake):
    for _ in range(5):  # default policy threshold
        assert _login(env, "bob@bank.pk", "nope")[0] == 401
    binds = len(fake.binds)
    code, detail = _login(env, "bob@bank.pk", GOOD)
    assert code == 423 and "locked" in detail
    assert len(fake.binds) == binds  # a locked name never reaches the directory
    assert "bob.ali@bank.pk" not in _users(env)
    assert _actions(env).count("login_ldap_first_failed") == 5


def test_success_clears_earlier_failures(env, fake):
    for _ in range(3):
        _login(env, "bob@bank.pk", "nope")
    assert _login(env, "bob@bank.pk", GOOD)[0] == 200
    assert env["tdb"].query(LdapLoginAttempt).count() == 0


def test_availability_tells_the_login_page_about_ldap(env):
    assert sso_router.availability(env["tdb"]) == {"enabled": False, "ldap": True}
    _cfg(env, ldap_login_enabled=False)
    assert sso_router.availability(env["tdb"])["ldap"] is False


def test_settings_need_a_role_and_are_audited(env, monkeypatch):
    monkeypatch.setattr(sso_router, "_require_admin", lambda *a: None)
    _cfg(env, ldap_jit_enabled=False, ldap_jit_role_id=None)
    put = lambda **kw: sso_router.update_ldap_config(sso_router.LdapConfigUpdate(**kw), env["tdb"], None, None)
    with pytest.raises(HTTPException) as e:
        put(ldap_jit_enabled=True)
    assert e.value.status_code == 400
    env["tdb"].rollback()
    with pytest.raises(HTTPException):
        put(ldap_jit_enabled=True, ldap_jit_role_id=999)
    env["tdb"].rollback()
    out = put(ldap_jit_enabled=True, ldap_jit_role_id=7, ldap_jit_group_dn=f"  {GROUP} ")
    assert (out["ldap_jit_enabled"], out["ldap_jit_role_id"], out["ldap_jit_group_dn"]) == (True, 7, GROUP)
    assert "ldap_first_sign_in_settings" in _actions(env)
