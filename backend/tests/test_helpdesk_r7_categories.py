"""Round-7: near-duplicate categories ("Access" vs "Access & Accounts", "Email" vs "Email &
Collaboration") fold into the fuller name with every reference re-pointed; idempotent boot heal."""
import os
from datetime import datetime

os.environ.setdefault("SESSION_SECRET", "test-hd-r7-categories")

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    HDAiSuggestion, HDChangeCategory, HDIncidentCategory, HDMaintenanceSchedule, HDProblemCategory,
    HDSkillRequirement, HDTicket,
)
from grc.modules.helpdesk_native import category_dedupe


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDTicket, HDIncidentCategory, HDProblemCategory, HDChangeCategory, HDSkillRequirement,
              HDMaintenanceSchedule, HDAiSuggestion):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def _cat(db, name, key, parent=None, tid=1, model=HDIncidentCategory):
    row = model(tenant_id=tid, key=key, name=name, level="subcategory" if parent else "category",
                parent_id=parent.id if parent else None)
    db.add(row)
    db.flush()
    return row


def test_short_name_folds_into_fuller_name_with_references_repointed(db):
    full = _cat(db, "Access & Accounts", "access-accounts")
    pw_full = _cat(db, "Password Reset", "access-accounts/password-reset", full)
    short = _cat(db, "Access", "access")
    pw_short = _cat(db, "password reset", "access/password_reset", short)   # same name: merged
    vpn = _cat(db, "VPN token", "access/vpn_token", short)                  # new name: moved
    t1 = HDTicket(tenant_id=1, subject="a", process="incident", incident_category_id=short.id)
    t2 = HDTicket(tenant_id=1, subject="b", process="incident", incident_category_id=pw_short.id)
    other_tenant = HDTicket(tenant_id=2, subject="c", process="incident", incident_category_id=short.id)
    db.add_all([t1, t2, other_tenant]); db.flush()
    db.add_all([
        HDSkillRequirement(tenant_id=1, target_kind="incident_category", target_id=short.id, skill="iam"),
        HDSkillRequirement(tenant_id=1, target_kind="incident_category", target_id=short.id, skill="ad"),
        HDSkillRequirement(tenant_id=1, target_kind="incident_category", target_id=full.id, skill="ad"),
        HDMaintenanceSchedule(tenant_id=1, name="m", process="incident", subject="s", recurrence="daily",
                              start_date=datetime(2026, 11, 1), category_id=short.id),
        HDAiSuggestion(tenant_id=1, ticket_id=t1.id, field="category_id", value=str(short.id), label="Access"),
    ])
    db.commit()

    assert category_dedupe.merge_aliases(db, 1, HDIncidentCategory) == 1

    db.expire_all()
    assert db.get(HDTicket, t1.id).incident_category_id == full.id
    assert db.get(HDTicket, t2.id).incident_category_id == pw_full.id
    assert db.get(HDTicket, other_tenant.id).incident_category_id == short.id   # other tenant untouched
    assert db.get(HDIncidentCategory, vpn.id).parent_id == full.id
    assert db.get(HDIncidentCategory, short.id).enabled is False                 # deactivated, not deleted
    assert db.get(HDIncidentCategory, pw_short.id).enabled is False
    skills = sorted((r.target_id, r.skill) for r in db.query(HDSkillRequirement))
    assert skills == [(full.id, "ad"), (full.id, "iam")]                         # no duplicate "ad"
    assert db.query(HDMaintenanceSchedule).one().category_id == full.id
    s = db.query(HDAiSuggestion).one()
    assert (s.value, s.label) == (str(full.id), "Access & Accounts")


def test_heal_is_idempotent_and_skips_when_fuller_name_missing(db):
    _cat(db, "Email & Collaboration", "email-collaboration", model=HDProblemCategory)
    email = _cat(db, "Email", "email", model=HDProblemCategory)
    lone = _cat(db, "Access", "access", model=HDChangeCategory)   # no "Access & Accounts" in this tree
    db.commit()
    assert category_dedupe.heal(db, 1) == 1
    assert category_dedupe.heal(db, 1) == 0
    assert db.get(HDProblemCategory, email.id).enabled is False
    assert db.get(HDChangeCategory, lone.id).enabled is not False


def test_ai_suggestion_for_another_process_is_left_alone(db):
    full = _cat(db, "Email & Collaboration", "email-collaboration")
    short = _cat(db, "Email", "email")
    chg = HDTicket(tenant_id=1, subject="x", process="change")
    db.add(chg); db.flush()
    db.add(HDAiSuggestion(tenant_id=1, ticket_id=chg.id, field="category_id", value=str(short.id), label="Email"))
    db.commit()
    category_dedupe.merge_aliases(db, 1, HDIncidentCategory)
    assert db.query(HDAiSuggestion).one().value == str(short.id)
    assert full.id != short.id
