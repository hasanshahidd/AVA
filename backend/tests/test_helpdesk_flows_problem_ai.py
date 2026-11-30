"""rd-flows G3: a problem's "Fill with AI" reads its linked incidents and the approved RCA, and says so."""
import os

os.environ.setdefault("SECRET_KEY", "test")

import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import HDCommunication, HDRcaAnalysis, HDRcaSettings, HDTicket, HDTicketComment, Tenant
from grc.modules.helpdesk_native import agent_assist, ai_assist, kb_ai
from grc.modules.helpdesk_native import ai_assist_forms as forms


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, HDTicket, HDCommunication, HDTicketComment, HDRcaAnalysis, HDRcaSettings):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([Tenant(id=1, name="Bank A", slug="bank-a"), Tenant(id=2, name="Bank B", slug="bank-b")])
    s.commit()
    yield s
    s.close()


def test_problem_form_reads_the_ticket_thread():
    spec = forms.FORMS["problem"]
    assert spec.thread and "ticket" in spec.texts


def test_problem_thread_carries_linked_incidents_and_only_the_approved_rca(db):
    inc = HDTicket(tenant_id=1, subject="ATM network slow", description="Branch 12 ATMs time out", process="incident")
    other = HDTicket(tenant_id=2, subject="Bank B secret outage", process="incident")
    db.add_all([inc, other])
    db.commit()
    db.add(HDTicketComment(tenant_id=1, reference_ticket_id=inc.id, content="Switch port flapping on core-sw-2"))
    prob = HDTicket(tenant_id=1, subject="Recurring ATM timeouts", process="problem",
                    linked_incident_ids=json.dumps([inc.id, other.id]))
    db.add(prob)
    db.commit()
    db.add(HDRcaAnalysis(tenant_id=1, incident_id=prob.id, status="done"))  # a draft: not evidence yet
    db.commit()
    text = ai_assist._thread(db, 1, prob)
    assert f"Linked incident #{inc.id}:" in text and "Switch port flapping" in text
    assert "Bank B secret outage" not in text, "a linked id from another tenant is never read"
    assert "Approved RCA root cause" not in text
    db.add(HDRcaAnalysis(tenant_id=1, incident_id=prob.id, status="done", approved_root_cause="Faulty SFP on core-sw-2"))
    db.commit()
    assert "Approved RCA root cause: Faulty SFP on core-sw-2" in ai_assist._thread(db, 1, prob)


def test_an_incident_thread_is_unchanged(db):
    inc = HDTicket(tenant_id=1, subject="VPN down", process="incident")
    db.add(inc)
    db.commit()
    assert "Linked incident" not in ai_assist._thread(db, 1, inc)


def test_a_problem_summary_reads_its_linked_incidents(db, monkeypatch):
    inc = HDTicket(tenant_id=1, subject="Card payments failing", process="incident")
    db.add(inc)
    db.commit()
    prob = HDTicket(tenant_id=1, subject="Payment gateway errors", process="problem", linked_incident_ids=json.dumps([inc.id]))
    db.add(prob)
    db.commit()
    seen = {}
    monkeypatch.setattr(kb_ai, "ask", lambda db, tid, system, user, name, schema: seen.setdefault("user", user) and {})
    agent_assist.summarise(db, 1, str(prob.id))
    assert f"Linked incident #{inc.id}:" in seen["user"] and "Card payments failing" in seen["user"]
