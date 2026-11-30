"""r14: every AI action on a ticket reads the WHOLE ticket (approved RCA cause + fix steps, linked change outcome,
the CI), the resolve notes come back structured, and the summary keeps its line breaks (never one paragraph)."""
import os

os.environ.setdefault("SECRET_KEY", "test")

import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import HDCommunication, HDRcaAnalysis, HDTicket, HDTicketComment, Tenant
from grc.modules.helpdesk_native import agent_assist, ai_assist, kb_ai
from grc.modules.helpdesk_native import ai_assist_forms as forms


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, HDTicket, HDCommunication, HDTicketComment, HDRcaAnalysis):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add(Tenant(id=1, name="Bank A", slug="bank-a"))
    s.commit()
    yield s
    s.close()


def test_thread_carries_the_approved_rca_and_the_linked_change_outcome(db):
    inc = HDTicket(tenant_id=1, subject="Core switch down", description="1. Reboot sw-2\n2. Check SFP", process="incident")
    db.add(inc)
    db.commit()
    db.add_all([
        HDRcaAnalysis(tenant_id=1, incident_id=inc.id, status="done", approved_root_cause="Draft cause"),  # not approved
        HDRcaAnalysis(tenant_id=1, incident_id=inc.id, status="done", approved_by="lead@x",
                      approved_root_cause="<p>Faulty SFP on core-sw-2</p>",
                      report={"fix_steps": [{"action": "Replace the SFP"}, {"action": "Re-run the link test"}]}),
        HDTicket(tenant_id=1, subject="Replace SFP", process="change", origin_ticket_id=inc.id,
                 approval_state="closed", pir=json.dumps({"outcome": "successful"})),
        HDTicketComment(tenant_id=1, reference_ticket_id=inc.id, content="Swapped the SFP at 10:00"),
    ])
    db.commit()
    text = ai_assist._thread(db, 1, inc)
    assert "Approved RCA root cause: Faulty SFP on core-sw-2" in text
    assert "Draft cause" not in text, "an unapproved analysis is not evidence"
    assert "Approved RCA fix steps: 1. Replace the SFP 2. Re-run the link test" in text
    assert "Linked change #" in text and "(closed): Replace SFP; review outcome: successful" in text
    assert "Swapped the SFP" in text and "Reboot sw-2" in text


def test_context_never_raises(db):
    t = HDTicket(tenant_id=1, subject="x", process="incident", ci_id=99)  # the CI table is missing here
    db.add(t)
    db.commit()
    assert isinstance(kb_ai.context_lines(db, 1, t), list)


def test_resolve_notes_are_asked_for_as_structured_sections():
    notes = next(f for f in forms.FORMS["resolve"].fields if f.key == "notes")
    for heading in ("What was wrong", "What was done", "How it was verified", "Follow-up"):
        assert heading in notes.hint
    assert notes.max_chars >= 3000


def test_summary_keeps_numbered_lines():
    assert agent_assist.tidy("1.  Rebooted   the switch\n\n2. Replaced SFP ") == "1. Rebooted the switch\n2. Replaced SFP"


def test_the_ticket_part_is_not_cut_to_the_typed_field_cap():
    assert ai_assist.MAX_TICKET > ai_assist.MAX_TEXT
