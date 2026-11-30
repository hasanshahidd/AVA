"""Round-9: the New-ticket category picker (GET /helpdesk/process-categories) offers each label once.
Disabled rows (a merged duplicate the boot heal kept because tickets use it), exact-name twins and
the short alias beside its fuller name ("Access" vs "Access & Accounts") never reach the form."""
import itertools
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-r9-category-picker")

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import HDIncidentCategory
from grc.modules.helpdesk_native import masters


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    HDIncidentCategory.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    monkeypatch.setattr(masters, "tenant_id", lambda _db: 1)
    yield s
    s.close()


_n = itertools.count()


def _cat(db, name, parent=None, tid=1, enabled=True):
    row = HDIncidentCategory(tenant_id=tid, key=f"k{next(_n)}", name=name,
                             level="subcategory" if parent else "category",
                             parent_id=parent.id if parent else None, enabled=enabled)
    db.add(row)
    db.flush()
    return row


def test_new_ticket_category_options_have_unique_labels(db):
    access = _cat(db, "Access & Accounts")
    _cat(db, "Access")                                   # short alias of the fuller name
    _cat(db, "Email & Collaboration")
    _cat(db, "email")                                    # alias, other case
    software = _cat(db, "Software")
    _cat(db, "software ")                                # exact twin (case / spaces)
    _cat(db, "Network")
    _cat(db, "Network", enabled=False)                   # merged duplicate kept for its tickets
    _cat(db, "Other")
    _cat(db, "Other")
    _cat(db, "Telephony", tid=2)                         # another tenant: never listed
    _cat(db, "Password Reset", access)
    _cat(db, "password reset", access)                   # twin subcategory under the same parent
    _cat(db, "Password Reset", software)                 # same label under another parent is fine
    db.commit()

    cats = masters.list_process_categories("incident", db=db)["categories"]
    tops = [c["name"] for c in cats if c["level"] == "category"]
    assert sorted(tops) == ["Access & Accounts", "Email & Collaboration", "Network", "Other", "Software"]
    assert len({t.strip().lower() for t in tops}) == len(tops)
    subs = [(c["parent_id"], c["name"].lower()) for c in cats if c["level"] == "subcategory"]
    assert sorted(subs) == sorted([(access.id, "password reset"), (software.id, "password reset")])


def test_unknown_process_lists_nothing(db):
    assert masters.list_process_categories("service_request", db=db) == {"categories": []}
