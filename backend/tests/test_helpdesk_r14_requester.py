"""r14 (prod #82): the ticket's Requester is a searchable people picker (workspace sign-ins + contacts)."""
import os

os.environ.setdefault("SECRET_KEY", "test")

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import GRCUser, HDContact, Tenant
from grc.modules.helpdesk_native import contacts


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, GRCUser, HDContact):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add(Tenant(id=1, name="Acme", slug="acme"))
    s.add_all([GRCUser(username="tahir", email="Tahir@x.io", display_name="Tahir Ikram"),
               GRCUser(username="gone", email="gone@x.io", display_name="Gone User", is_active=False),
               HDContact(tenant_id=1, first_name="Tahir", last_name="Contact", email_id="tahir@x.io"),
               HDContact(tenant_id=1, first_name="Sara", email_id="sara@vendor.com"),
               HDContact(tenant_id=1, first_name="No mail")])
    s.commit()
    yield s
    s.close()


def test_requesters_mix_users_and_contacts_one_row_per_email(db):
    rows = contacts.search_requesters(db, 1, None)
    assert [(r["email"], r["kind"]) for r in rows] == [("sara@vendor.com", "contact"), ("Tahir@x.io", "user")]


def test_requesters_search_by_name_and_skip_inactive(db):
    assert [r["email"] for r in contacts.search_requesters(db, 1, "gone")] == []
    assert [r["name"] for r in contacts.search_requesters(db, 1, "sar")] == ["Sara"]
