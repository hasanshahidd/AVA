"""Rich-text editor wiring: editor HTML is sanitized on save (ticket fields, notes,
resolve), old plain text is stored as-is, and outbound email carries the sanitized
HTML plus a plain-text alternative."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-rich")

from email import message_from_string
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import HDCommunication, HDTicket, HDTicketActivity, HDTicketComment, HDTicketStatus
from grc.modules.helpdesk_native import mail, tickets
from grc.modules.helpdesk_native.html_sanitize import message_html, rich_payload

XSS = '<p>Steps <strong>bold</strong><img src=x onerror="alert(1)"><script>alert(2)</script></p>'


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDTicketStatus, HDTicket, HDTicketComment, HDTicketActivity, HDCommunication):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add(HDTicketStatus(tenant_id=1, label_agent="Resolved", category="Resolved", process="shared", enabled=True, order=5))
    s.add(HDTicket(tenant_id=1, subject="VPN", process="incident", raised_by="req@x"))
    s.commit()
    for name in ("hd_audit", "_emit", "_notify", "_watchers", "_chat_reply"):
        monkeypatch.setattr(tickets, name, lambda *a, **k: None)
    yield s
    s.close()


def test_rich_payload_cleans_only_rich_fields_and_keeps_legacy_text():
    out = rich_payload({"subject": "<b>x</b>", "description": XSS, "root_cause": "plain\ntext", "symptom": None})
    assert "onerror" not in out["description"] and "<script" not in out["description"]
    assert "<strong>bold</strong>" in out["description"]
    assert out["root_cause"] == "plain\ntext"
    assert out["subject"] == "<b>x</b>"  # not a rich field: untouched (rendered as text)
    assert out["symptom"] is None


def test_internal_note_html_is_sanitized_on_save(db):
    assert tickets.reply(db, 1, "1", {"content": XSS, "internal": True}, sender="a@x")["ok"]
    note = db.query(HDTicketComment).one().content
    assert "<strong>bold</strong>" in note and "onerror" not in note and "alert(2)" not in note


def test_public_reply_and_plain_text_reply(db):
    tickets.reply(db, 1, "1", {"content": XSS}, sender="a@x")
    tickets.reply(db, 1, "1", {"content": "plain <3 reply\nline two"}, sender="a@x")
    first, second = [c.content for c in db.query(HDCommunication).order_by(HDCommunication.id)]
    assert "onerror" not in first and "<strong>bold</strong>" in first
    assert second == "plain <3 reply\nline two"  # legacy plain text stored unchanged


def test_resolve_with_rich_notes_keeps_formatting_in_the_requester_reply(db, monkeypatch):
    monkeypatch.setattr(tickets, "set_status", lambda db, tid, name, label, actor_email=None, system=False: (db.commit(), {"ok": True})[1])
    sent = []
    monkeypatch.setattr(tickets, "reply", lambda db, tid, name, body, sender=None: sent.append(body["content"]))
    res = tickets.resolve(db, 1, "1", "Duplicate", XSS, notify_requester=True)
    assert res["ok"] and res["notified"]
    db.expire_all()
    stored = db.get(HDTicket, 1).resolution_details
    assert "<strong>bold</strong>" in stored and "onerror" not in stored
    assert sent[0].startswith("<p><strong>Resolved — Duplicate</strong></p><p>Steps <strong>bold</strong>")
    assert "&lt;strong&gt;" not in sent[0]  # rich notes are not double-escaped


def test_plain_resolve_notes_are_escaped_in_the_reply(db, monkeypatch):
    monkeypatch.setattr(tickets, "set_status", lambda db, tid, name, label, actor_email=None, system=False: (db.commit(), {"ok": True})[1])
    sent = []
    monkeypatch.setattr(tickets, "reply", lambda db, tid, name, body, sender=None: sent.append(body["content"]))
    tickets.resolve(db, 1, "1", "Duplicate", "a < b\nok", notify_requester=True)
    assert sent[0].endswith("<p>a &lt; b<br>ok</p>")


def test_message_html_escapes_plain_and_sanitizes_html():
    assert message_html("<script>x</script>\nhi") == "&lt;script&gt;x&lt;/script&gt;<br>hi"
    assert "<script" not in message_html(XSS) and "<strong>bold</strong>" in message_html(XSS)


def test_outbound_email_has_html_and_plain_text_parts(monkeypatch):
    captured = {}

    class FakeSMTP:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def ehlo(self): pass
        def has_extn(self, name): return name == "starttls"
        def starttls(self, **k): pass
        def login(self, *a): pass
        def sendmail(self, frm, to, raw): captured["raw"] = raw

    acc = SimpleNamespace(account_type="smtp_imap", smtp_host="smtp.test", smtp_port=587, smtp_use_tls=True,
                          smtp_user=None, smtp_password=None, email_id="hd@x.test", from_name=None)
    monkeypatch.setattr(mail, "_default_outgoing", lambda db, tid: acc)
    monkeypatch.setattr(mail.smtplib, "SMTP", FakeSMTP)
    st = SimpleNamespace(skip_email_workflow=False, enable_reply_email_via_agent=True, reply_via_agent_email_content=None)
    monkeypatch.setattr(mail, "_settings", lambda db, tid: st)
    ticket = SimpleNamespace(id=7, subject="VPN", raised_by="req@x.test", priority=None)

    assert mail.notify_reply_via_agent(None, 1, ticket, XSS)["sent"] is True
    msg = message_from_string(captured["raw"])
    parts = {p.get_content_type(): p.get_payload(decode=True).decode() for p in msg.walk() if not p.is_multipart()}
    assert set(parts) == {"text/plain", "text/html"}
    assert "<strong>bold</strong>" in parts["text/html"]
    assert "onerror" not in parts["text/html"] and "alert(2)" not in parts["text/html"]
    assert "Steps bold" in parts["text/plain"] and "<" not in parts["text/plain"]
    assert "Ticket #7" in parts["text/plain"]
