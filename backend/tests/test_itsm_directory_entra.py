"""Directory sync from Microsoft Entra ID over Graph (mocked through guarded_http), the
nested-group rules for AD and Entra, department/manager, the schedule (off/hourly/daily)
run by the beat entry point and the last-run status. No network."""
import os

os.environ.setdefault("SESSION_SECRET", "test-itsm-dir-entra")

from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import Base, GRCUser, IntegrationConnection
from grc.models._60_helpdesk_native_models import HDAgent, HDContact
from grc.modules.itsm_integrations import directory_entra, directory_sync as DS
from grc.modules.itsm_integrations.models import ItsmDirectoryPerson, ItsmDirectorySync
from grc.services.connector_credentials import encrypt_credentials
from tests._connector_fakes import FakeHTTP, FakeResp

TID = 1
GROUP_ID = "6f1c2a4e-1111-4222-8333-944455556666"
GRAPH = "https://graph.microsoft.com/v1.0"

ALICE = {"id": "u-1", "mail": "Alice@bank.com", "userPrincipalName": "alice@bank.onmicrosoft.com",
         "givenName": "Alice", "surname": "Khan", "displayName": "Alice Khan", "businessPhones": ["+92 1"],
         "mobilePhone": None, "companyName": "Bank", "department": "IT Operations", "accountEnabled": True,
         "manager": {"mail": "Boss@bank.com"}}
BOB = {"id": "u-2", "mail": None, "userPrincipalName": "bob@bank.com", "givenName": "Bob", "surname": "Ali",
       "displayName": "Bob Ali", "department": "Finance", "accountEnabled": True}
GONE = {"id": "u-3", "mail": "gone@bank.com", "displayName": "Disabled", "accountEnabled": False}


@pytest.fixture()
def db(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[GRCUser.__table__, HDAgent.__table__, HDContact.__table__,
                                             ItsmDirectoryPerson.__table__, ItsmDirectorySync.__table__,
                                             IntegrationConnection.__table__])
    s = sessionmaker(bind=engine)()
    s.audits = []
    monkeypatch.setattr("grc.modules.helpdesk_native.audit.hd_audit", lambda *a, **k: s.audits.append(k["action"]))
    yield s
    s.close()


def _conn(db, tid=TID, provider="entra", active=True):
    c = IntegrationConnection(tenant_id=tid, integration_type=provider, category="identity", connection_name="Entra",
                              console_url="https://graph.microsoft.com", is_active=active,
                              encrypted_credentials=encrypt_credentials(
                                  {"tenant_id": "contoso", "client_id": "app", "client_secret": "s3cret"}),
                              provider_config={})
    db.add(c)
    db.commit()
    return c


def _graph(monkeypatch, users=(ALICE, BOB, GONE), members=None, users_status=200):
    fake = FakeHTTP(monkeypatch)
    fake.add("POST", "/oauth2/v2.0/token", json={"access_token": "tok", "expires_in": 3600})
    page2 = f"{GRAPH}/users?$skiptoken=2"
    users = list(users)
    fake.add("GET", "/users?$skiptoken=2", json={"value": users[1:]})
    fake.add("GET", f"/groups/{GROUP_ID}/transitiveMembers", json={"value": members if members is not None else [
        {"@odata.type": "#microsoft.graph.user", "id": "u-1"},
        {"@odata.type": "#microsoft.graph.group", "id": "g-nested"}]})
    fake.add("GET", "/users", FakeResp(status=users_status, json={"value": users[:1], "@odata.nextLink": page2}
                                       if users_status == 200 else {"error": {"code": "Authorization_RequestDenied"}}))
    return fake


def _entra(db, conn, **kw):
    DS.save_settings(db, TID, {"source": "entra", "entra_connection_id": conn.id, **kw}, "admin@bank.com")


def test_entra_sync_reads_users_pages_department_manager_and_skips_disabled(db, monkeypatch):
    fake = _graph(monkeypatch)
    _entra(db, _conn(db))
    r = DS.run(db, TID, "", dry_run=False, actor="admin@bank.com")
    assert (r["seen"], r["contacts_created"], r["skipped_upn_only"], r["disabled_in_directory"]) == (3, 1, 1, 1)
    first_users = [c for c in fake.calls if c[0] == "GET" and "/users" in c[1]][0]
    assert first_users[2]["params"]["$expand"] == "manager($select=mail,userPrincipalName)"
    assert "department" in first_users[2]["params"]["$select"]
    assert first_users[2]["headers"]["Authorization"] == "Bearer tok"
    people = {p.email: p for p in db.query(ItsmDirectoryPerson)}
    assert set(people) == {"alice@bank.com", "bob@bank.com"}  # the disabled account is left out
    a = people["alice@bank.com"]
    assert (a.department, a.manager_email, a.dn) == ("IT Operations", "boss@bank.com", "entra:u-1")
    assert people["bob@bank.com"].department == "Finance"
    c = db.query(HDContact).one()  # Bob has no mailbox (UPN only): no new contact for him
    assert (c.email_id, c.first_name, c.phone, c.company_name) == ("alice@bank.com", "Alice", "+92 1", "Bank")
    s = DS.get_settings(db, TID)
    assert (s.last_status, s.last_trigger, s.last_error) == ("ok", "manual", None)
    assert db.audits[-1] == "directory.sync"


def test_entra_agent_group_uses_transitive_members(db, monkeypatch):
    fake = _graph(monkeypatch)
    db.add_all([GRCUser(username="alice", email="alice@bank.com", is_active=True),
                GRCUser(username="bob", email="bob@bank.com", is_active=True)])
    db.commit()
    _entra(db, _conn(db), agent_group_dn=GROUP_ID)
    r = DS.run(db, TID, "", dry_run=False, actor="admin@bank.com")
    assert r["group_members"] == 1 and r["agents_activated"] == 1
    assert db.query(HDAgent).one().user == "alice@bank.com"
    assert fake.last("GET", "/transitiveMembers")[0].startswith(f"{GRAPH}/groups/{GROUP_ID}/transitiveMembers")


def test_missing_permissions_give_a_readable_error_and_failed_status(db, monkeypatch):
    _graph(monkeypatch, users_status=403)
    _entra(db, _conn(db))
    with pytest.raises(ValueError) as e:
        DS.run(db, TID, "", dry_run=False, actor="admin@bank.com")
    assert "User.Read.All" in str(e.value) and "s3cret" not in str(e.value)
    s = DS.get_settings(db, TID)
    assert s.last_status == "failed" and "GroupMember.Read.All" in s.last_error


def test_settings_validation(db):
    conn = _conn(db)
    other = _conn(db, tid=2)
    with pytest.raises(ValueError):  # LDAP can't be scheduled: no stored password
        DS.save_settings(db, TID, {"source": "ldap", "schedule": "hourly"}, None)
    db.rollback()
    with pytest.raises(ValueError):  # another tenant's connection
        DS.save_settings(db, TID, {"source": "entra", "entra_connection_id": other.id}, None)
    db.rollback()
    with pytest.raises(ValueError):  # Entra agent group must be an object id
        DS.save_settings(db, TID, {"source": "entra", "entra_connection_id": conn.id,
                                   "agent_group_dn": "CN=Agents,DC=bank"}, None)
    db.rollback()
    v = DS.save_settings(db, TID, {"source": "entra", "entra_connection_id": conn.id, "schedule": "daily"}, "a@b")
    assert (v["source"], v["entra_connection_id"], v["schedule"]) == ("entra", conn.id, "daily")
    assert v["entra_connections"] == [{"id": conn.id, "name": "Entra"}]
    assert db.audits == ["directory.settings"]


def test_schedule_runs_only_when_due(db, monkeypatch):
    fake = _graph(monkeypatch)
    conn = _conn(db)
    assert DS.run_if_due(db, TID) is None  # nothing configured
    _entra(db, conn, schedule="off")
    assert DS.run_if_due(db, TID) is None and fake.calls == []
    _entra(db, conn, schedule="hourly")
    r = DS.run_if_due(db, TID)
    assert r and r["seen"] == 3  # 2 enabled + 1 disabled (counted as gone)
    s = DS.get_settings(db, TID)
    assert (s.last_status, s.last_trigger) == ("ok", "schedule")
    calls = len(fake.calls)
    assert DS.run_if_due(db, TID) is None and len(fake.calls) == calls  # ran just now: not due
    s.last_run_at = datetime.utcnow() - timedelta(minutes=59, seconds=30)  # within the beat slack: due
    db.commit()
    assert DS.run_if_due(db, TID) is not None
    _entra(db, conn, schedule="daily")
    s = DS.get_settings(db, TID)
    s.last_run_at = datetime.utcnow() - timedelta(hours=3)
    db.commit()
    assert DS.run_if_due(db, TID) is None


def test_scheduled_run_never_forces_a_mass_switch_off(db, monkeypatch):
    _graph(monkeypatch, users=(ALICE,))
    for i in range(10):
        db.add(ItsmDirectoryPerson(tenant_id=TID, email=f"p{i}@bank.com", in_directory=True))
    db.commit()
    _entra(db, _conn(db), schedule="hourly")
    r = DS.run_if_due(db, TID)
    assert r["blocked"] is True
    s = DS.get_settings(db, TID)
    assert s.last_status == "blocked" and "confirm" in s.last_error
    assert db.query(ItsmDirectoryPerson).filter(ItsmDirectoryPerson.in_directory.is_(False)).count() == 0


class _Conn:
    """ldap3 Connection stand-in for the nested-group search."""

    def __init__(self, nested_dns, fail=False):
        self.nested_dns, self.fail, self.filters = nested_dns, fail, []

        class _Std:
            def paged_search(_s, **kw):
                self.filters.append(kw["search_filter"])
                if self.fail:
                    raise RuntimeError("inappropriateMatching")
                return iter([{"type": "searchResEntry", "dn": d} for d in self.nested_dns])

        self.extend = type("E", (), {"standard": _Std()})()


def test_ldap_nested_group_rule_is_escaped_and_falls_back():
    group = "CN=Desk (L1),OU=Groups,DC=bank,DC=local"
    c = _Conn(["CN=Amir, OU=IT,DC=bank,DC=local"])
    got = DS._nested_members(c, "DC=bank,DC=local", "(objectClass=user)", group)
    assert got == {DS.norm_dn("CN=Amir,OU=IT,DC=bank,DC=local")}
    assert c.filters == ["(&(objectClass=user)(memberOf:1.2.840.113556.1.4.1941:=CN=Desk \\28L1\\29,OU=Groups,DC=bank,DC=local))"]
    assert DS._nested_members(_Conn([], fail=True), "DC=x", "(objectClass=user)", group) is None


def test_group_id_check():
    assert directory_entra.is_group_id(GROUP_ID) and not directory_entra.is_group_id("CN=x,DC=y")
