"""ai-rest: the AI category on tickets from every channel, not only email: WhatsApp, the requester portal, the
ITSM intake API and monitoring alerts queue the same classification (ai_assist.suggest_in_background) on a
worker, so the provider or person gets the answer at once. No AI / switch off queues nothing; an alert storm is
capped. The LLM is a fake client: no network."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-ai-intake")

import json
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    AuditLog, HDAiSuggestion, HDChannelMessage, HDCommunication, HDContact, HDIncidentCategory, HDRcaSettings,
    HDSettings, HDTicket, HDTicketActivity, HDTicketComment, HDTicketPriority, HDTicketStatus, HDTicketType,
    HDWhatsAppChannel, Tenant,
)
from grc.modules.helpdesk_native import ai_assist, channels, tickets
from grc.modules.helpdesk_native.rca.ai import client as ai_client


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (Tenant, HDTicketStatus, HDTicketPriority, HDTicketType, HDIncidentCategory, HDTicket, HDTicketActivity,
              HDCommunication, HDTicketComment, HDContact, AuditLog, HDSettings, HDWhatsAppChannel, HDChannelMessage,
              HDRcaSettings, HDAiSuggestion):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([Tenant(id=1, name="Bank A", slug="bank-a"),
               HDTicketStatus(tenant_id=1, label_agent="Open", category="Open", process="shared", enabled=True, order=1),
               HDIncidentCategory(tenant_id=1, key="network", name="Network", level="category"),
               HDWhatsAppChannel(tenant_id=1, provider="meta", enabled=True, channel_key="KEY-A")])
    s.commit()
    yield s
    s.close()


class FakeClient:
    def __init__(self, suggestions):
        self.calls, self.suggestions = [], suggestions
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.calls.append(kwargs)
        message = SimpleNamespace(content=json.dumps({"suggestions": self.suggestions}), refusal=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], model="gpt-test", usage=None)


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    for name in ("_notify", "_event", "_emit"):
        monkeypatch.setattr(tickets, name, lambda *a, **k: None)
    monkeypatch.setattr(tickets.assignment, "auto_assign", lambda *a, **k: None)
    monkeypatch.setattr(tickets.sla, "recompute", lambda *a, **k: None)


@pytest.fixture
def ai(monkeypatch):
    """AI connected; the worker runs inline (no thread to wait for)."""
    fake = FakeClient([{"field": "category_id", "value": "1", "confidence": 0.9, "reason": "VPN is network"}])
    monkeypatch.setattr(ai_client, "configured", lambda tid: True)
    monkeypatch.setattr(ai_assist, "_connection", lambda tid: ai_client.Connection(fake, "gpt-test", "tenant", ()))
    monkeypatch.setattr(ai_assist, "_spawn", lambda fn, *a: fn(*a))
    return fake


def _pending(db, ticket_id):
    return [(s.field, s.label) for s in db.query(HDAiSuggestion).filter_by(tenant_id=1, ticket_id=ticket_id)]


def test_a_new_whatsapp_ticket_gets_the_ai_category_for_an_agent(db, ai):
    name = channels.intake(db, 1, "meta", {"id": "wamid.1", "number": "923001234567", "text": "VPN is down at branch 4"})
    assert _pending(db, int(name)) == [("category_id", "Network")]
    assert "VPN is down at branch 4" in json.dumps(ai.calls[0]["messages"])
    # a reply on the open WhatsApp ticket is not a new ticket: nothing is asked again
    channels.intake(db, 1, "meta", {"id": "wamid.2", "number": "923001234567", "text": "still down"})
    assert len(ai.calls) == 1


def test_a_portal_incident_tagged_request_category_incident_is_still_classified(db, ai):
    t = HDTicket(tenant_id=1, subject="Laptop VPN fails", description="cannot connect", process="incident",
                 request_category="Incident", via_customer_portal=True)
    db.add(t)
    db.commit()
    ai_assist.suggest_in_background(db, 1, str(t.id))
    assert _pending(db, t.id) == [("category_id", "Network")]


def test_no_ai_or_the_switch_off_queues_nothing(db, monkeypatch):
    spawned = []
    monkeypatch.setattr(ai_assist, "_spawn", lambda fn, *a: spawned.append(a))
    monkeypatch.setattr(ai_client, "configured", lambda tid: False)
    ai_assist.suggest_in_background(db, 1, "5")
    monkeypatch.setattr(ai_client, "configured", lambda tid: True)
    db.add(HDRcaSettings(tenant_id=1, configuration={"ai_email_category": False}))
    db.commit()
    ai_assist.suggest_in_background(db, 1, "5")
    assert spawned == []


def test_an_alert_storm_is_capped_and_a_failure_never_raises(db, monkeypatch):
    spawned = []
    monkeypatch.setattr(ai_client, "configured", lambda tid: True)
    monkeypatch.setattr(ai_assist, "_spawn", lambda fn, *a: spawned.append(a))
    monkeypatch.setattr(ai_assist, "MAX_QUEUED", 2)
    monkeypatch.setattr(ai_assist, "_QUEUED", [0])
    for n in range(5):
        ai_assist.suggest_in_background(db, 1, str(n + 1))
    assert len(spawned) == 2
    monkeypatch.setattr(ai_assist, "_QUEUED", [0])
    monkeypatch.setattr(ai_assist, "_spawn", lambda fn, *a: (_ for _ in ()).throw(RuntimeError("pool down")))
    ai_assist.suggest_in_background(db, 1, "9")  # never raises
    assert ai_assist._QUEUED[0] == 0


def test_api_and_alert_intake_queue_the_classification(db, monkeypatch):
    from grc.modules.itsm_integrations import service
    queued = []
    monkeypatch.setattr(ai_assist, "suggest_in_background", lambda db_, tid, name: queued.append(str(name)))

    def create_ticket(db_, tid, payload, raised_by=None):
        t = HDTicket(tenant_id=tid, subject=payload["subject"], status_category="Open")
        db_.add(t)
        db_.commit()
        return {"ok": True, "name": str(t.id)}

    monkeypatch.setattr(tickets, "create_ticket", create_ticket)
    key = SimpleNamespace(name="siem", scopes=[])
    made = service.create_ticket(db, 1, key, {"subject": "Disk full on db01"})
    assert queued == [str(made["ticket_id"])]
