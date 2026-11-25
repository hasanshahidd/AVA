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
