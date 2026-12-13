"""Directory changes -> CAIVA accounts (connectors/directory_accounts.py), through the IdP connector
sync and the on-prem AD/LDAP import: deactivate gone / disabled people, reactivate, follow email and
name changes, skip email clashes, never touch unlinked accounts, Administrators or the person
running the sync, and the safety stop (empty read, over 20%, cut-short read)."""
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import AuditLog, GRCUser, Role, Tenant, UserRole
from grc.modules.connectors import directory_accounts as D
from grc.modules.connectors import sync_runner
from grc.modules.connectors.base import DirectoryUser

TID = 1
P = "okta_directory"


@pytest.fixture()
def db():
    eng = create_engine("sqlite://")
    Tenant.__table__.metadata.create_all(eng, tables=[
        Tenant.__table__, GRCUser.__table__, Role.__table__, UserRole.__table__, AuditLog.__table__])
    s = sessionmaker(bind=eng)()
    s.add(Tenant(id=TID, name="Bank", slug="bank", primary_contact_email="owner@bank.com"))
    s.commit()
    yield s
    s.close()


def linked(db, name, provider=P, admin=False, active=True, synced_off=None):
    u = GRCUser(username=name, email=f"{name}@bank.com", is_active=active, external_provider=provider,
                external_id=f"id-{name}", display_name=name, account_enabled=synced_off)
    db.add(u)
    db.flush()
    if admin:
        role = db.query(Role).filter_by(name="Administrator").first() or Role(name="Administrator")
        db.add(role)
        db.flush()
        db.add(UserRole(user_id=u.id, role_id=role.id, tenant_id=TID))
    db.commit()
    return u


def person(name, active=True, email=None, display=None):
    return {"external_id": f"id-{name}", "email": email or f"{name}@bank.com", "display_name": display or name,
            "active": active}


def state(db):
    return {u.username: u.is_active for u in db.query(GRCUser)}


def run(db, people, **kw):
    out = D.reconcile(db, P, people, **kw)
    db.commit()
    return out


def test_missing_and_disabled_people_are_deactivated_never_deleted(db):
    for n in ("a1", "a2", "a3", "a4", "a5", "a6", "a7", "a8", "a9", "a10"):
        linked(db, n)
    out = run(db, [person(n) for n in ("a1", "a2", "a3", "a4", "a5", "a6", "a7", "a8")] + [person("a9", active=False)])
    assert out.counts["deactivated"] == 2
    assert sorted((u.username, r) for u, r in out.deactivated) == [("a10", "not_in_directory"),
                                                                    ("a9", "disabled_in_directory")]
    assert db.query(GRCUser).count() == 10 and not state(db)["a9"] and not state(db)["a10"]


def test_reenabled_person_is_reactivated_but_an_admin_switch_off_stays(db):
    linked(db, "bob", active=False, synced_off=False)       # the sync switched bob off earlier
    linked(db, "eve", active=False)                         # an admin switched eve off by hand
    out = run(db, [person("bob"), person("eve")])
    assert out.counts["reactivated"] == 1 and state(db) == {"bob": True, "eve": False}


def test_email_and_name_follow_the_directory_and_a_clash_skips_only_the_email(db):
    linked(db, "amy")
    linked(db, "zed")
    db.add(GRCUser(username="taken", email="taken@bank.com", is_active=True))
    db.commit()
    out = run(db, [person("amy", email="Amy.Ng@bank.com", display="Amy Ng"),
                   person("zed", email="taken@bank.com", display="Zed Z")])
    amy = db.query(GRCUser).filter_by(username="amy").one()
    zed = db.query(GRCUser).filter_by(username="zed").one()
    assert (amy.email, amy.display_name) == ("amy.ng@bank.com", "Amy Ng")
    assert (zed.email, zed.display_name) == ("zed@bank.com", "Zed Z")       # name applied, email clash skipped
    assert out.counts["email_clashes"] == 1 and out.counts["updated"] == 2


def test_never_touches_unlinked_other_directory_admins_contact_or_actor(db):
    db.add(GRCUser(username="local", email="local@bank.com", is_active=True))       # no directory link
    db.commit()
    linked(db, "entra-only", provider="entra_id")                                   # another directory
    linked(db, "boss", admin=True)
    linked(db, "owner")                                                             # tenant primary contact
    me = linked(db, "me")
    for n in ("k1", "k2", "k3", "k4", "k5", "k6", "k7", "k8", "k9", "k10", "k11", "k12"):
        linked(db, n)
    db.query(GRCUser).filter_by(username="owner").one().email = "owner@bank.com"
    db.commit()
    keep = [person(n) for n in ("k1", "k2", "k3", "k4", "k5", "k6", "k7", "k8", "k9", "k10", "k11", "k12")]
    out = run(db, keep + [person("boss", active=False)], actor_user_id=me.id)
    s = state(db)
    assert s["local"] and s["entra-only"] and s["boss"] and s["owner"] and s["me"]
    assert out.counts["deactivated"] == 0 and out.counts["admins_kept"] == 3
    assert any("Administrator" in w for w in out.warnings)


def test_unlinked_account_is_linked_by_email_not_deactivated(db):
    db.add(GRCUser(username="amy-local", email="amy@bank.com", is_active=True))
    db.commit()
    out = run(db, [person("amy", active=False)])
    amy = db.query(GRCUser).one()
    assert (amy.external_provider, amy.external_id, amy.is_active) == (P, "id-amy", True)
    assert out.counts["deactivated"] == 0
    # the Help Desk sync may not link accounts at all
    db.add(GRCUser(username="bo", email="bo@bank.com", is_active=True))
    db.commit()
    D.reconcile(db, P, [person("bo")], create=False, link=False)
    assert db.query(GRCUser).filter_by(username="bo").one().external_id is None


def test_safety_stop_empty_read_deactivates_nobody(db):
    for n in ("a", "b", "c"):
        linked(db, n)
    out = run(db, [])
    assert out.counts["deactivations_held"] == 3 and all(state(db).values())
    assert "returned nobody" in out.warnings[0]


def test_safety_stop_over_20_percent_holds_deactivations_but_applies_the_rest(db):
    for i in range(10):
        linked(db, f"u{i}")
    people = [person(f"u{i}") for i in range(7)] + [person("new")]
    people[0]["display_name"] = "Renamed"
    out = run(db, people)                                # 3 of 10 gone: over 20%
    assert out.counts["deactivations_held"] == 3 and out.counts["deactivated"] == 0
    assert all(state(db).values()) and state(db)["new@bank.com"] is True
    assert db.query(GRCUser).filter_by(username="u0").one().display_name == "Renamed"
    assert "nobody was deactivated" in out.warnings[0]
    out = run(db, people, force=True)
    assert out.counts["deactivated"] == 3


def test_cut_short_read_never_deactivates_missing_people(db):
    for n in ("a", "b"):
        linked(db, n)
    out = run(db, [person("a", active=False)], complete=False)
    assert state(db) == {"a": False, "b": True} and out.warnings


def test_idp_connector_sync_reports_counts_and_audits(db):
    for n in ("a", "b", "c", "d", "e", "f"):
        linked(db, n)

    class Adapter:
        external_provider = P
        truncated = False

        def fetch_users(self, limit=None):
            return [DirectoryUser(external_id=f"id-{n}", email=f"{n}@bank.com", display_name=n)
                    for n in ("a", "b", "c", "d", "e")] + \
                   [DirectoryUser(external_id="id-new", email="new@bank.com", display_name="New")]

    conn = SimpleNamespace(id=1, tenant_id=TID, integration_type=P, category="directory")
    res = sync_runner._sync_directory(Adapter(), conn, db)
    d = res.details["directory"]
    assert res.success and (d["created"], d["deactivated"]) == (1, 1) and state(db)["f"] is False
    rows = db.query(AuditLog).filter_by(resource_type="user").all()
    assert len(rows) == 1 and rows[0].action == "deactivate"


# ── on-prem AD / LDAP import (sso_router /sso/ldap/sync) ─────────────────────

def test_ldap_import_follows_ad_disable_and_ou_moves(db, monkeypatch):
    import importlib
    S = importlib.import_module("grc.routers.sso_router")

    def dn(name, ou="Staff"):
        return f"CN={name},OU={ou},DC=bank,DC=local"

    for n in ("amir", "sara", "omar", "zoya", "kim"):
        db.add(GRCUser(username=n, email=f"{n}@bank.local", is_active=True, external_provider="ldap",
                       external_id=dn(n)))
    admin = GRCUser(username="admin", email="admin@bank.local", is_active=True)
    db.add(admin)
    db.commit()

    def entry(name, uac="512", ou="Staff"):
        return {"type": "searchResEntry", "dn": dn(name, ou),
                "attributes": {"mail": f"{name}@bank.local", "sAMAccountName": name, "userAccountControl": uac}}
    entries = [entry("amir"), entry("sara", ou="Finance"), entry("omar", uac="514"), entry("zoya"), entry("kim"),
               entry("newbie")]
    fake = SimpleNamespace(extend=SimpleNamespace(standard=SimpleNamespace(
        paged_search=lambda **kw: iter(entries))), unbind=lambda: True)
    monkeypatch.setattr(S, "_require_admin", lambda *a: admin)
    monkeypatch.setattr(S, "_get_ldap_config", lambda _db: SimpleNamespace(
        ldap_server="ldaps://dc1", ldap_base_dn="DC=bank,DC=local", ldap_user_filter=None, allowed_email_domains=[]))
    monkeypatch.setattr(S, "_ldap_bind", lambda cfg, pw: fake)
    out = S.sync_ldap_users(SimpleNamespace(bind_password="x"), db, None, None)
    s = state(db)
    assert out["created"] == 1 and out["deactivated"] == 1 and s["omar"] is False
    assert s["sara"] is True and db.query(GRCUser).filter_by(username="sara").one().external_id == dn("sara", "Finance")
    assert s["admin"] is True and s["newbie"] is True


def test_ldap_import_reads_openldap_389ds_and_shadow_disables(db, monkeypatch):
    import importlib
    S = importlib.import_module("grc.routers.sso_router")
    names = ("ann", "ben", "cat", "dan", "eve", "fay")
    for n in names:
        db.add(GRCUser(username=n, email=f"{n}@bank.local", is_active=True, external_provider="ldap",
                       external_id=f"uid={n},ou=people,dc=bank,dc=local"))
    admin = GRCUser(username="admin", email="admin@bank.local", is_active=True)
    db.add(admin)
    db.commit()
    lock = {"ann": {"pwdAccountLockedTime": ["000001010000Z"]},       # ppolicy: locked for good
            "ben": {"nsAccountLock": ["TRUE"]},                        # 389-DS / FreeIPA
            "cat": {"shadowExpire": ["19000"]},                        # expired in 2022
            "dan": {"shadowExpire": ["-1"]}, "eve": {"nsAccountLock": ["false"]}, "fay": {}}
    entries = [{"type": "searchResEntry", "dn": f"uid={n},ou=people,dc=bank,dc=local",
                "attributes": {"mail": [f"{n}@bank.local"], "uid": [n], **lock[n]}} for n in names]
    asked = {}
    fake = SimpleNamespace(extend=SimpleNamespace(standard=SimpleNamespace(
        paged_search=lambda **kw: asked.update(kw) or iter(entries))), unbind=lambda: True)
    monkeypatch.setattr(S, "_require_admin", lambda *a: admin)
    monkeypatch.setattr(S, "_get_ldap_config", lambda _db: SimpleNamespace(
        ldap_server="ldaps://ldap1", ldap_base_dn="dc=bank,dc=local", ldap_user_filter="(objectClass=inetOrgPerson)",
        allowed_email_domains=[]))
    monkeypatch.setattr(S, "_ldap_bind", lambda cfg, pw: fake)
    monkeypatch.setattr(D, "MIN_DEACTIVATE_ALLOWED", 3)   # 3 of 6 is over the 20% stop; this test is about the read
    out = S.sync_ldap_users(SimpleNamespace(bind_password="x"), db, None, None)
    assert {"pwdAccountLockedTime", "nsAccountLock", "shadowExpire", "userAccountControl"} <= set(asked["attributes"])
    assert out["deactivated"] == 3
    assert state(db) == {"ann": False, "ben": False, "cat": False, "dan": True, "eve": True, "fay": True, "admin": True}
