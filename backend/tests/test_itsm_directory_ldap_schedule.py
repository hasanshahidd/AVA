"""AD/LDAP directory sync, round 5: the saved (encrypted) bind password, the scheduled run,
and CAIVA accounts disabled when the directory removes or disables them. ldap3 is mocked."""
import json
from datetime import datetime
from types import SimpleNamespace

import ldap3
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import Base, GRCUser, IntegrationConnection, Role, Tenant, UserRole
from grc.models._60_helpdesk_native_models import HDAgent, HDContact
from grc.modules.helpdesk_native import audit as audit_mod
from grc.modules.itsm_integrations import directory_sync as DS
from grc.modules.itsm_integrations.models import ItsmDirectoryPerson, ItsmDirectorySync

TID = 1
PW = "S3rvice-Acct-Pw!"
NORMAL, DISABLED = "512", "514"   # userAccountControl: 514 = 512 | ACCOUNTDISABLE


@pytest.fixture()
def db(monkeypatch):
    monkeypatch.setenv("CONNECTOR_MASTER_KEY", Fernet.generate_key().decode())
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[
        Tenant.__table__, Role.__table__, UserRole.__table__, GRCUser.__table__, HDAgent.__table__,
        HDContact.__table__, ItsmDirectoryPerson.__table__, ItsmDirectorySync.__table__,
        IntegrationConnection.__table__])
    s = sessionmaker(bind=engine)()
    s.add(Tenant(id=TID, name="Bank", slug="bank"))
    s.commit()
    s.audits = []
    monkeypatch.setattr(audit_mod, "hd_audit", lambda _db, **kw: s.audits.append(kw))
    monkeypatch.setattr(DS, "_ldap_config", lambda _db: SimpleNamespace(
        ldap_server="ldaps://dc1.bank.local", ldap_base_dn="OU=Staff,DC=bank,DC=local",
        ldap_bind_dn="CN=svc-caiva,OU=Service,DC=bank,DC=local", ldap_user_filter=None))
    yield s
    s.close()


class FakeLdap:
    """Stands in for ldap3.Server/Connection/Tls; `entries` is what the directory returns."""

    def __init__(self, monkeypatch):
        self.entries, self.passwords, self.attributes = [], [], None
        fake = self

        class Conn:
            def __init__(self, server, user=None, password=None, **kw):
                fake.passwords.append(password)
                self.extend = SimpleNamespace(standard=SimpleNamespace(paged_search=self._search))

            def open(self):
                return True

            def start_tls(self):
                return True

            def bind(self):
                return True

            def unbind(self):
                return True

            def _search(self, search_filter="", attributes=None, **kw):
                if "memberOf:" in search_filter:   # nested-group lookup: no agent group in these tests
                    return iter([])
                fake.attributes = attributes
                return iter(fake.entries)

        monkeypatch.setattr(ldap3, "Server", lambda *a, **k: object())
        monkeypatch.setattr(ldap3, "Tls", lambda *a, **k: object())
        monkeypatch.setattr(ldap3, "Connection", Conn)

    def people(self, *rows):
        self.entries = [{"type": "searchResEntry", "dn": f"CN={name},OU=Staff,DC=bank,DC=local",
                         "attributes": {"mail": f"{name}@bank.local", "givenName": name, "userAccountControl": uac}}
                        for name, uac in rows]


@pytest.fixture()
def ldap(monkeypatch):
    return FakeLdap(monkeypatch)


def dn(name):
    return f"CN={name},OU=Staff,DC=bank,DC=local"


def directory_account(db, name, admin=False):
    u = GRCUser(username=name, email=f"{name}@bank.local", is_active=True, external_provider="ldap",
                external_id=dn(name))
    db.add(u)
    db.flush()
    if admin:
        role = db.query(Role).filter_by(name="Administrator").first() or Role(name="Administrator")
        db.add(role)
        db.flush()
        db.add(UserRole(user_id=u.id, role_id=role.id, tenant_id=TID))
    db.commit()
    return u


def active(db):
    return {u.username: u.is_active for u in db.query(GRCUser)}


# ── the saved bind password ─────────────────────────────────────────────────

def test_bind_password_is_encrypted_and_never_returned(db):
    view = DS.save_settings(db, TID, {"bind_password": PW}, "admin@bank.local")
    stored = db.query(ItsmDirectorySync).one().bind_secret_enc
    assert stored and PW not in stored and "dev::" not in stored     # a Fernet token, not the password
    assert view["bind_password_saved"] is True and view["encryption_key_set"] is True
    for v in (view, DS.settings_view(db, TID)):
        assert PW not in json.dumps(v, default=str) and "bind_secret_enc" not in v and "bind_password" not in v
    assert DS._stored_password(db.query(ItsmDirectorySync).one()) == PW
    assert db.audits[-1]["after"]["stored_bind_credential"] is True and PW not in json.dumps(db.audits, default=str)

    view = DS.save_settings(db, TID, {"forget_bind_password": True}, "admin@bank.local")
    assert view["bind_password_saved"] is False and db.query(ItsmDirectorySync).one().bind_secret_enc is None


def test_ldap_schedule_needs_a_saved_password(db):
    with pytest.raises(ValueError, match="save the bind password"):
        DS.save_settings(db, TID, {"source": "ldap", "schedule": "hourly"}, "a")
    db.rollback()
    DS.save_settings(db, TID, {"source": "ldap", "schedule": "hourly", "bind_password": PW}, "a")
    with pytest.raises(ValueError, match="save the bind password"):   # can't forget it while scheduled
        DS.save_settings(db, TID, {"forget_bind_password": True}, "a")


def test_unreadable_saved_password_fails_with_a_clear_message(db, ldap, monkeypatch):
    DS.save_settings(db, TID, {"bind_password": PW}, "a")
    monkeypatch.setenv("CONNECTOR_MASTER_KEY", Fernet.generate_key().decode())   # key rotated
    with pytest.raises(ValueError, match="Replace it"):
        DS.run(db, TID, "", dry_run=False, actor="a")
    assert DS.get_settings(db, TID).last_status == "failed" and not ldap.passwords


# ── scheduled run ───────────────────────────────────────────────────────────

def test_scheduled_ldap_run_uses_the_saved_password_and_records_status(db, ldap):
    ldap.people(("amir", NORMAL), ("sara", NORMAL))
    DS.save_settings(db, TID, {"source": "ldap", "schedule": "hourly", "bind_password": PW}, "admin@bank.local")
    r = DS.run_if_due(db, TID)
    assert r["contacts_created"] == 2 and ldap.passwords == [PW]
    s = DS.get_settings(db, TID)
    assert (s.last_status, s.last_trigger) == ("ok", "schedule")
    assert DS.settings_view(db, TID)["next_run_at"]
    assert DS.run_if_due(db, TID) is None and len(ldap.passwords) == 1   # not due again for an hour


def test_schedule_off_never_runs(db, ldap):
    DS.save_settings(db, TID, {"source": "ldap", "bind_password": PW}, "a")
    assert DS.run_if_due(db, TID) is None and not ldap.passwords


def test_typed_password_still_wins_for_a_manual_run(db, ldap):
    ldap.people(("amir", NORMAL))
    DS.save_settings(db, TID, {"bind_password": PW}, "a")
    DS.run(db, TID, "typed-once", dry_run=True, actor="a")
    assert ldap.passwords == ["typed-once"]


# ── accounts disabled in / removed from AD ──────────────────────────────────

def test_disabled_or_removed_directory_accounts_are_disabled_and_audited(db, ldap):
    for n in ("amir", "sara", "bob", "zoya", "omar"):
        directory_account(db, n)
    db.add(GRCUser(username="localadmin", email="omar.local@bank.local", is_active=True))   # local: never touched
    db.add(HDAgent(tenant_id=TID, user="bob@bank.local", agent_name="Bob", is_active=True))
    db.commit()

    ldap.people(("amir", NORMAL), ("sara", NORMAL), ("bob", DISABLED), ("zoya", NORMAL), ("omar", NORMAL))
    DS.save_settings(db, TID, {"bind_password": PW}, "a")
    r = DS.run(db, TID, "", dry_run=False, actor="admin@bank.local")
    assert (r["disabled_in_directory"], r["accounts_disabled"], r["agents_deactivated"]) == (1, 1, 1)
    assert active(db) == {"amir": True, "sara": True, "bob": False, "zoya": True, "omar": True, "localadmin": True}
    assert db.query(HDAgent).one().is_active is False
    rows = [a for a in db.audits if a["action"] == "directory.account_disabled"]
    assert len(rows) == 1 and rows[0]["entity"] == "user" and rows[0]["after"]["reason"] == "disabled_in_directory"

    ldap.people(("amir", NORMAL), ("sara", NORMAL), ("zoya", NORMAL))   # omar removed from the OU
    r = DS.run(db, TID, "", dry_run=False, actor="admin@bank.local")
    assert r["accounts_disabled"] == 1 and active(db)["omar"] is False and active(db)["localadmin"] is True
    rows = [a for a in db.audits if a["action"] == "directory.account_disabled"]
    assert len(rows) == 2 and rows[-1]["after"]["reason"] == "not_in_directory"


def test_dry_run_disables_nothing(db, ldap):
    for n in ("amir", "sara", "bob"):
        directory_account(db, n)
    ldap.people(("amir", NORMAL), ("sara", NORMAL))
    r = DS.run(db, TID, PW, dry_run=True, actor="a")
    assert r["accounts_disabled"] == 1 and all(active(db).values())
    assert not [a for a in db.audits if a["action"] == "directory.account_disabled"]


def test_administrators_are_never_disabled(db, ldap):
    directory_account(db, "amir")
    directory_account(db, "boss", admin=True)
    ldap.people(("amir", NORMAL), ("boss", DISABLED))
    r = DS.run(db, TID, PW, dry_run=False, actor="a")
    assert (r["accounts_disabled"], r["admins_kept"]) == (0, 1) and active(db)["boss"] is True
    assert any("Administrator" in w for w in r["warnings"])


def test_safety_stop_holds_mass_disable_and_schedule_never_forces(db, ldap):
    for i in range(10):
        directory_account(db, f"u{i}")
    ldap.people(("u0", NORMAL))                        # a broken filter: 9 of 10 accounts "gone"
    DS.save_settings(db, TID, {"source": "ldap", "schedule": "daily", "bind_password": PW}, "a")
    r = DS.run_if_due(db, TID)
    # nobody is disabled, the rest of the run (contacts) still applies, and the result says why
    assert (r["accounts_disabled"], r["accounts_held"], r["contacts_created"]) == (0, 9, 1)
    assert any("nobody was deactivated" in w for w in r["warnings"])
    assert all(active(db).values()) and DS.get_settings(db, TID).last_status == "ok"
    assert not [a for a in db.audits if a["action"] == "directory.account_disabled"]

    r = DS.run(db, TID, "", dry_run=False, actor="admin@bank.local", force=True)   # an admin confirms
    assert not r["blocked"] and sum(active(db).values()) == 1
    assert len([a for a in db.audits if a["action"] == "directory.account_disabled"]) == 9


def test_directory_returning_only_disabled_people_is_stopped(db, ldap):
    for n in ("a1", "a2", "a3", "a4"):
        directory_account(db, n)
    ldap.people(*[(n, DISABLED) for n in ("a1", "a2", "a3", "a4")])
    r = DS.run(db, TID, PW, dry_run=False, actor="a")
    assert r["accounts_held"] == 4 and all(active(db).values())


def test_reenabled_in_ad_is_switched_back_on_and_new_timer_choices(db, ldap):
    for n in ("amir", "sara", "bob"):
        directory_account(db, n)
    ldap.people(("amir", NORMAL), ("sara", NORMAL), ("bob", DISABLED))
    DS.run(db, TID, PW, dry_run=False, actor="a")
    assert active(db)["bob"] is False
    ldap.people(("amir", NORMAL), ("sara", NORMAL), ("bob", NORMAL))
    r = DS.run(db, TID, PW, dry_run=False, actor="a")
    assert r["accounts_reactivated"] == 1 and active(db)["bob"] is True
    assert [a["action"] for a in db.audits if a["action"].startswith("directory.account_")] == [
        "directory.account_disabled", "directory.account_enabled"]
    DS.save_settings(db, TID, {"schedule": "5m", "bind_password": PW}, "a")
    assert DS.settings_view(db, TID)["schedule"] == "5m"
    with pytest.raises(ValueError):
        DS.save_settings(db, TID, {"schedule": "2m"}, "a")


# ── OpenLDAP / 389-DS / FreeIPA "disabled" (no userAccountControl there) ────

TODAY = datetime(2026, 12, 12)
TODAY_DAYS = (TODAY - datetime(1970, 1, 1)).days


@pytest.mark.parametrize("attrs, disabled", [
    ({"userAccountControl": "514"}, True), ({"userAccountControl": ["512"]}, False),
    ({"pwdAccountLockedTime": ["000001010000Z"]}, True),          # ppolicy: locked for good
    ({"pwdAccountLockedTime": "20261211093000Z"}, True),          # ppolicy: locked (any value)
    ({"nsAccountLock": ["TRUE"]}, True), ({"nsAccountLock": "true"}, True), ({"nsAccountLock": ["FALSE"]}, False),
    ({"shadowExpire": [str(TODAY_DAYS - 1)]}, True), ({"shadowExpire": str(TODAY_DAYS)}, True),
    ({"shadowExpire": [str(TODAY_DAYS + 1)]}, False), ({"shadowExpire": ["-1"]}, False), ({"shadowExpire": "0"}, False),
    ({"pwdAccountLockedTime": []}, False), ({}, False),
])
def test_is_disabled(attrs, disabled):
    assert DS.is_disabled(attrs, now=TODAY) is disabled


def test_scheduled_sync_reads_openldap_locks(db, ldap):
    directory_account(db, "amir")
    directory_account(db, "sara")
    ldap.people(("amir", NORMAL), ("sara", NORMAL), ("lena", NORMAL))
    ldap.entries[1]["attributes"] = {**ldap.entries[1]["attributes"], "userAccountControl": None,
                                     "nsAccountLock": ["TRUE"]}
    r = DS.run(db, TID, PW, dry_run=False, actor="a")
    assert set(DS.LOCK_ATTRS) <= set(ldap.attributes)
    assert (r["disabled_in_directory"], r["accounts_disabled"]) == (1, 1) and active(db)["sara"] is False


# ── the scheduled AD / LDAP run creates new people like the Administration import ──

def test_scheduled_ldap_run_creates_new_enabled_people_like_the_import(db, ldap, monkeypatch):
    import importlib
    sso_router = importlib.import_module("grc.routers.sso_router")   # grc.routers re-exports the APIRouter name
    directory_account(db, "amir")
    db.add(GRCUser(username="local", email="sara@bank.local", is_active=True))       # unlinked: never duplicated
    db.add(GRCUser(username="noor", email="noor.other@bank.local", is_active=True))  # username taken: skipped
    db.commit()
    ldap.people(("amir", NORMAL), ("sara", NORMAL), ("newbie", NORMAL), ("gone", DISABLED), ("noor", NORMAL),
                ("ext", NORMAL))
    for e in ldap.entries:
        e["attributes"]["sAMAccountName"] = e["attributes"]["givenName"]
    ldap.entries[-1]["attributes"]["mail"] = "ext@partner.example"
    monkeypatch.setattr(DS, "_ldap_config", lambda _db: SimpleNamespace(
        ldap_server="ldaps://dc1.bank.local", ldap_base_dn="OU=Staff,DC=bank,DC=local",
        ldap_bind_dn="CN=svc-caiva,OU=Service,DC=bank,DC=local", ldap_user_filter=None,
        allowed_email_domains=["bank.local"]))
    seen = []
    real = sso_router.ldap_account_person
    monkeypatch.setattr(sso_router, "ldap_account_person", lambda *a: seen.append(a[0]) or real(*a))

    r = DS.run(db, TID, PW, dry_run=False, actor="a")                    # by hand: creates nobody
    assert r["accounts_created"] == 0 and db.query(GRCUser).count() == 3

    DS.save_settings(db, TID, {"source": "ldap", "schedule": "hourly", "bind_password": PW}, "admin@bank.local")
    DS.get_settings(db, TID).last_run_at = None
    db.commit()
    r = DS.run_if_due(db, TID)
    assert r["accounts_created"] == 1 and seen                           # the import's own mapping
    new = db.query(GRCUser).filter_by(username="newbie").one()
    assert (new.email, new.is_active, new.external_provider, new.external_id) == (
        "newbie@bank.local", True, "ldap", dn("newbie"))
    assert new.password_hash and not new.password_hash.startswith("$2b$12")   # unloginable, like the import
    assert not db.query(GRCUser).filter_by(username="gone").first()          # disabled people are not created
    assert not db.query(GRCUser).filter(GRCUser.email == "ext@partner.example").first()   # outside allowed domains
    assert db.query(GRCUser).filter(GRCUser.email == "sara@bank.local").count() == 1
    assert db.query(GRCUser).filter_by(username="noor").count() == 1


# ── timer: Administrator-only change, other saves still work ─────────────────

def test_timer_change_is_admin_only_but_other_saves_carry_it_unchanged(db, monkeypatch):
    from fastapi import HTTPException
    from grc.modules.itsm_integrations import router as IR
    monkeypatch.setattr(IR, "_tenant", lambda user, _db: TID)
    admin, hd = directory_account(db, "boss", admin=True), directory_account(db, "hdlead")
    IR.save_directory_settings(IR.DirSettingsBody(schedule="hourly", bind_password=PW), db, admin)
    IR.save_directory_settings(IR.DirSettingsBody(schedule="hourly", agent_group_dn="CN=SD,DC=bank"), db, hd)
    IR.save_directory_settings(IR.DirSettingsBody(allow_insecure=False), db, hd)
    assert DS.get_settings(db, TID).agent_group_dn == "CN=SD,DC=bank"
    for change in ("daily", "off"):
        with pytest.raises(HTTPException) as e:
            IR.save_directory_settings(IR.DirSettingsBody(schedule=change), db, hd)
        assert e.value.status_code == 403
    assert DS.get_settings(db, TID).schedule == "hourly"
    assert IR.directory_settings(db, hd)["can_change_timer"] is False
    assert IR.directory_settings(db, admin)["can_change_timer"] is True
    IR.save_directory_settings(IR.DirSettingsBody(schedule="off", forget_bind_password=True), db, admin)
    assert DS.get_settings(db, TID).schedule == "off"
