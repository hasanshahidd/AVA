"""AD/LDAP -> Help Desk contacts/agents: the write rules agreed with the Help Desk module.
The LDAP read is replaced by plain dicts; this covers apply() only."""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import Base, GRCUser
from grc.models._60_helpdesk_native_models import HDAgent, HDContact
from grc.modules.itsm_integrations import directory_sync as DS
from grc.modules.itsm_integrations.models import ItsmDirectoryPerson, ItsmDirectorySync

TID = 1
GROUP = "CN=Service Desk Agents,OU=Groups,DC=bank,DC=local"


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[GRCUser.__table__, HDAgent.__table__, HDContact.__table__,
                                             ItsmDirectoryPerson.__table__, ItsmDirectorySync.__table__])
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def person(email, groups=(), **kw):
    return {"dn": f"CN={email},DC=bank", "email": email, "first_name": kw.get("first"), "last_name": kw.get("last"),
            "display_name": kw.get("display"), "phone": kw.get("phone"), "mobile": None, "company": "Bank",
            "groups": [g.lower() for g in groups]}


def test_unconfigured_sync_creates_contacts_only(db):
    db.add(GRCUser(username="amir", email="amir@bank.local", is_active=True))
    db.commit()
    r = DS.apply(db, TID, [person("Amir@Bank.local", [GROUP], first="Amir", last="K"), person("noemail")], None)
    assert (r["contacts_created"], r["agents_activated"], r["skipped_no_email"]) == (1, 0, 1)
    assert db.query(HDAgent).count() == 0 and db.query(HDContact).one().email_id == "amir@bank.local"


def test_fills_blanks_only_and_never_duplicates(db):
    db.add(HDContact(tenant_id=TID, email_id="Sara@bank.local", first_name="Sara (VIP)", phone=None))
    db.commit()
    r = DS.apply(db, TID, [person("sara@bank.local", first="Sara", last="Ali", phone="111")], None)
    c = db.query(HDContact).one()
    assert (r["contacts_created"], r["contacts_updated"]) == (0, 1)
    assert (c.first_name, c.last_name, c.phone) == ("Sara (VIP)", "Ali", "111")


def test_agents_only_from_mapped_group_and_needs_account_reported(db):
    db.add(GRCUser(username="amir", email="amir@bank.local", is_active=True))
    db.commit()
    r = DS.apply(db, TID, [person("amir@bank.local", [GROUP], display="Amir Khan"),
                           person("zoya@bank.local", [GROUP]), person("bob@bank.local", [])], GROUP)
    assert (r["agents_activated"], r["needs_account"]) == (1, 1) and r["needs_account_emails"] == ["zoya@bank.local"]
    a = db.query(HDAgent).one()
    assert (a.user, a.agent_name, a.is_active) == ("amir@bank.local", "Amir Khan", True)
    assert db.query(GRCUser).count() == 1  # never creates accounts


def test_leaving_group_or_directory_deactivates_only_managed_agents(db):
    for e in ("amir@bank.local", "manual@bank.local"):
        db.add(GRCUser(username=e, email=e, is_active=True))
    db.add(HDAgent(tenant_id=TID, user="manual@bank.local", agent_name="Manual", is_active=True))
    db.commit()
    DS.apply(db, TID, [person("amir@bank.local", [GROUP]), person("manual@bank.local", [])], GROUP)
    r = DS.apply(db, TID, [person("manual@bank.local", [])], GROUP)     # amir left the directory
    agents = {a.user: a.is_active for a in db.query(HDAgent)}
    assert agents == {"amir@bank.local": False, "manual@bank.local": True}
    assert r["left_directory"] == 1 and r["agents_deactivated"] == 1
    assert db.query(HDContact).count() == 2  # nothing deleted
    r2 = DS.apply(db, TID, [person("amir@bank.local", [GROUP]), person("manual@bank.local", [])], GROUP)
    assert r2["agents_activated"] == 1 and db.query(HDAgent).filter_by(user="amir@bank.local").one().is_active


def test_dry_run_changes_nothing(db):
    db.add(GRCUser(username="amir", email="amir@bank.local", is_active=True))
    db.commit()
    r = DS.apply(db, TID, [person("amir@bank.local", [GROUP])], GROUP, dry_run=True)
    assert r["dry_run"] and r["contacts_created"] == 1 and r["agents_activated"] == 1
    assert db.query(HDContact).count() == 0 and db.query(HDAgent).count() == 0 and db.query(ItsmDirectoryPerson).count() == 0


# ── review fixes ────────────────────────────────────────────────────────────

def _seed_agents(db, n):
    for i in range(n):
        e = f"a{i}@bank.local"
        db.add(GRCUser(username=e, email=e, is_active=True))
    db.commit()
    DS.apply(db, TID, [person(f"a{i}@bank.local", [GROUP]) for i in range(n)], GROUP)
    assert db.query(HDAgent).filter_by(is_active=True).count() == n


def test_empty_read_changes_nothing(db):
    _seed_agents(db, 3)
    r = DS.apply(db, TID, [], GROUP)
    assert r["blocked"] and r["warnings"] and db.query(HDAgent).filter_by(is_active=True).count() == 3


def test_mass_change_needs_force(db):
    _seed_agents(db, 10)
    few = [person("a0@bank.local", [GROUP])]                 # a bad filter: 9 of 10 "left"
    r = DS.apply(db, TID, few, GROUP)
    assert r["blocked"] and r["left_directory"] == 9
    assert db.query(HDAgent).filter_by(is_active=True).count() == 10   # rolled back
    r2 = DS.apply(db, TID, few, GROUP, force=True)
    assert not r2["blocked"] and db.query(HDAgent).filter_by(is_active=True).count() == 1


def test_blank_group_never_touches_agents(db):
    _seed_agents(db, 3)
    r = DS.apply(db, TID, [person(f"a{i}@bank.local", []) for i in range(3)], None)
    assert r["agents_deactivated"] == 0 and db.query(HDAgent).filter_by(is_active=True).count() == 3


def test_spaced_group_dn_matches_and_zero_members_warns(db):
    db.add(GRCUser(username="x", email="x@bank.local", is_active=True))
    db.commit()
    spaced = "CN=Service Desk Agents, OU=Groups, DC=bank, DC=local"
    r = DS.apply(db, TID, [person("x@bank.local", [GROUP])], spaced)
    assert r["agents_activated"] == 1 and not r["warnings"]
    r2 = DS.apply(db, TID, [person("x@bank.local", [])], "CN=Other,DC=bank,DC=local")
    assert any("Nobody" in w for w in r2["warnings"])


def test_upn_only_entry_creates_no_contact(db):
    p = person("svc_backup@corp.local")
    p["upn_only"] = True
    r = DS.apply(db, TID, [p, person("real@bank.local")], None)
    assert (r["skipped_upn_only"], r["contacts_created"]) == (1, 1)
    assert [c.email_id for c in db.query(HDContact)] == ["real@bank.local"]
