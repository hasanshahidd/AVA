"""r14 G1: a change carries a Test plan beside its implementation and backout plans:
saved by the plan edit (sanitized like the other plans), returned on the ticket payload,
boot-healed as a column, and offered by the change_plan AI form."""
import os

os.environ.setdefault("SESSION_SECRET", "test-change")  # change.py imports auth_router

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import HDTicket, AuditLog
from grc.modules.helpdesk_native import change as change_mod
from grc.modules.helpdesk_native import tickets
from grc.modules.helpdesk_native.ai_assist_forms import FORMS
from grc.modules.helpdesk_native.itsm_seed import _ALTER_COLUMNS

TENANT = 1


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDTicket, AuditLog):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def test_plan_edit_saves_sanitized_test_plan_and_payload_returns_it(db):
    t = HDTicket(tenant_id=TENANT, subject="chg", process="change", status_category="Open", approval_state="draft")
    db.add(t)
    db.commit()
    body = change_mod.PlanBody(test_plan="<p>1. ping host</p><script>x</script>")
    assert change_mod.update_plan(db, TENANT, t.id, body.model_dump(exclude_unset=True), "a@x.com")["ok"]
    db.refresh(t)
    assert "ping host" in t.test_plan and "<script" not in t.test_plan
    assert tickets._process_fields(t)["test_plan"] == t.test_plan


def test_test_plan_is_boot_healed_and_in_the_ai_plan_form():
    assert ("test_plan", "TEXT") in _ALTER_COLUMNS
    form = FORMS["change_plan"]
    assert "test_plan" in form.texts
    assert any(f.key == "test_plan" and f.kind == "text" for f in form.fields)
