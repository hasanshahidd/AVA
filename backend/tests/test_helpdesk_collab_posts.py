"""Help Desk events -> Teams / Slack channel posts through the collab connector framework.
Offline: HTTP via tests/_connector_fakes.FakeHTTP; the post thread runs inline."""
import logging
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-collab-posts")

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import HDCollabPost, HDTicket, HDTicketPriority, IntegrationConnection
from grc.modules.helpdesk_native import collab_posts
from grc.services.connector_credentials import encrypt_credentials
from tests._connector_fakes import FakeHTTP

HOOK = "https://bank.webhook.office.com/workflows/SECRET-HOOK-PATH"


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDTicket, HDTicketPriority, HDCollabPost, IntegrationConnection):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    monkeypatch.setattr(collab_posts, "_spawn", lambda fn, *a: fn(*a))  # run the post inline
    monkeypatch.setattr(collab_posts, "hd_audit", lambda *a, **k: None)
    monkeypatch.setattr(collab_posts, "tenant_id", lambda _db: 1)
    yield s
    s.close()


@pytest.fixture
def fake(monkeypatch):
    return FakeHTTP(monkeypatch)


def _conn(db, provider="msteams", tid=1, active=True, creds=None, config=None):
    c = IntegrationConnection(tenant_id=tid, integration_type=provider, category="collab", connection_name=provider,
                              console_url="", is_active=active,
                              encrypted_credentials=encrypt_credentials(creds or {"webhook_url": HOOK}),
                              provider_config=config or {})
    db.add(c)
    db.commit()
    return c


def _post(db, conn, events, channel=None):
    p = HDCollabPost(tenant_id=1, connection_id=conn.id, events=events, channel_id=channel)
    db.add(p)
    db.commit()
    return p


def _ticket(db, code=None, level="Medium"):
    pr = HDTicketPriority(tenant_id=1, name=code or level, level=level, code=code)
    db.add(pr)
    db.flush()
    t = HDTicket(tenant_id=1, subject="Core banking down", priority_id=pr.id, status_category="Open",
                 assigned_agent="agent@bank.com")
    db.add(t)
    db.commit()
    return t


def test_p1_created_posts_an_adaptive_card_to_teams(db, fake):
    fake.add("POST", "webhook.office.com", status=202)
    p = _post(db, _conn(db), ["p1_created"])
    t = _ticket(db, code="P1")
    assert collab_posts.on_event(db, 1, "ticket_created", t) == 1
    _, kw = fake.last("POST", "webhook.office.com")
    card = kw["json"]["attachments"][0]["content"]
    assert card["body"][0]["text"] == f"P1 – Critical ticket created: #{t.id} Core banking down"
    db.refresh(p)
    assert p.last_status == "ok" and p.last_error is None


def test_non_p1_and_unsubscribed_events_do_not_post(db, fake):
    _post(db, _conn(db), ["p1_created"])
    t = _ticket(db, code="P3")
    assert collab_posts.on_event(db, 1, "ticket_created", t) == 0
    assert collab_posts.on_event(db, 1, "sla_breached", t) == 0
    assert collab_posts.on_event(db, 1, "status_changed", t) == 0
    assert fake.calls == []


def test_urgent_without_code_counts_as_p1():
    from types import SimpleNamespace
    assert collab_posts.is_p1(SimpleNamespace(priority=SimpleNamespace(code=None, rank=None, level="Urgent")))
    assert not collab_posts.is_p1(SimpleNamespace(priority=None))


def test_slack_major_incident_goes_to_the_chosen_channel(db, fake):
    fake.add("POST", "chat.postMessage", json={"ok": True, "ts": "1.2"})
    _post(db, _conn(db, "slack", creds={"bot_token": "xoxb-SECRET"}), ["major_incident_declared"], channel="C042")
    t = _ticket(db)
    assert collab_posts.on_event(db, 1, "major_incident_declared", t) == 1
    _, kw = fake.last("POST", "chat.postMessage")
    assert kw["json"]["channel"] == "C042" and "Major incident declared" in kw["json"]["text"]


def test_failure_is_recorded_without_leaking_secrets_to_logs(db, fake, caplog):
    fake.add("POST", "webhook.office.com", status=500, text="boom")
    p = _post(db, _conn(db), ["sla_breached"])
    t = _ticket(db)
    with caplog.at_level(logging.WARNING):
        collab_posts.on_event(db, 1, "sla_breached", t)
    db.refresh(p)
    assert p.last_status == "failed" and "500" in p.last_error
    assert "SECRET" not in caplog.text and "SECRET" not in (p.last_error or "")


def test_inactive_or_foreign_connection_is_not_used(db, fake):
    p = _post(db, _conn(db, active=False), ["sla_breached"])
    collab_posts.on_event(db, 1, "sla_breached", _ticket(db))
    db.refresh(p)
    assert p.last_status == "failed" and fake.calls == []
    foreign = _conn(db, tid=2)
    with pytest.raises(HTTPException):
        collab_posts.create_post(collab_posts.PostBody(connection_id=foreign.id, events=["sla_breached"]),
                                 request=None, db=db, actor="a", _=True)


def test_crud_validation_and_test_button(db, fake):
    conn = _conn(db)
    with pytest.raises(HTTPException):
        collab_posts.create_post(collab_posts.PostBody(connection_id=conn.id, events=["ticket_resolved"]),
                                 request=None, db=db, actor="a", _=True)
    made = collab_posts.create_post(collab_posts.PostBody(connection_id=conn.id, events=["sla_breached", "p1_created"]),
                                    request=None, db=db, actor="a", _=True)
    assert made["provider"] == "msteams" and made["events"] == ["p1_created", "sla_breached"]
    listed = collab_posts.list_posts(db=db, _=True)
    assert [c["id"] for c in listed["connections"]] == [conn.id] and len(listed["events"]) == 4
    fake.add("POST", "webhook.office.com", status=202)
    assert collab_posts.test_post(made["id"], db=db, _=True) == {"status": "ok", "error": None}
    collab_posts.delete_post(made["id"], request=None, db=db, actor="a", _=True)
    assert db.query(HDCollabPost).count() == 0


def test_channel_id_must_be_a_plain_id():
    from pydantic import ValidationError
    assert collab_posts.PostBody(connection_id=1, events=["sla_breached"], channel_id="19:ab-c@thread.tacv2")
    with pytest.raises(ValidationError):
        collab_posts.PostBody(connection_id=1, events=["sla_breached"], channel_id="../../me/messages")


def test_on_event_never_raises(db, monkeypatch):
    monkeypatch.setattr(collab_posts, "is_p1", lambda t: 1 / 0)
    assert collab_posts.on_event(db, 1, "ticket_created", object()) == 0
