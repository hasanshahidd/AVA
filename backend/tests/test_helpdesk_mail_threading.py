"""Email reply threading by Message-ID: outbound SMTP mail gets a recorded Message-ID; an
inbound reply threads by In-Reply-To / References even with the [#id] subject token
stripped; a forged In-Reply-To from someone not on the ticket does NOT thread; the loop
guard still runs first. SMTP and ticket ops are faked; no network."""
import email
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-mail-thread")

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (HDEmailAccount, HDMailBlockedSender, HDMailIntakeLog, HDMailMessage, HDMailRule,
                        HDTag, HDTicket, HDTicketTag)
from grc.modules.helpdesk_native import mail, mail_rules, mail_thread


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDTicket, HDEmailAccount, HDMailRule, HDMailBlockedSender, HDMailIntakeLog, HDTag, HDTicketTag,
              HDMailMessage):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()

    def fake_create(db_, tid, data, raised_by=None):
        t = HDTicket(tenant_id=tid, subject=data["subject"], description=data.get("description"),
                     raised_by=raised_by, process="incident")
        db_.add(t)
        db_.commit()
        return {"ok": True, "name": str(t.id)}

    s.replies = []

    def fake_reply(db_, tid, name, body, sender=None):
        s.replies.append((name, sender))
        return {"ok": True, "name": name}

    monkeypatch.setattr(mail.tickets, "create_ticket", fake_create)
    monkeypatch.setattr(mail.tickets, "receive_customer_reply", fake_reply)
    monkeypatch.setattr(mail_rules, "hd_audit", lambda *a, **k: None)
    monkeypatch.setattr(mail_rules, "tenant_id", lambda _db: 1)
    monkeypatch.setattr("grc.modules.helpdesk_native.ai_assist.suggest_for_email_ticket", lambda *a: None)
    yield s
    s.close()


class FakeSMTP:
    sent = []

    def __init__(self, host, port, timeout=None):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def ehlo(self):
        pass

    def has_extn(self, name):  # a real server offering STARTTLS
        return name == "starttls"

    def starttls(self, context=None):
        pass

    def login(self, u, p):
        pass

    def sendmail(self, frm, to, raw):
        FakeSMTP.sent.append(email.message_from_string(raw))


def _ticket(db, tid=1, raised_by="req@corp.com"):
    t = HDTicket(tenant_id=tid, subject="VPN down", raised_by=raised_by, process="incident")
    db.add(t)
    db.commit()
    return t


def _send_ack(db, monkeypatch, ticket):
    db.add(HDEmailAccount(tenant_id=1, name="Desk", email_id="helpdesk@bank.com", smtp_host="smtp.bank.com",
                          smtp_use_tls=True, enable_outgoing=True, default_outgoing=True))
    db.commit()
    FakeSMTP.sent = []
    monkeypatch.setattr(mail.smtplib, "SMTP", FakeSMTP)
    res = mail.send(db, 1, [ticket.raised_by], "We've received your request", "<p>hi</p>", ticket_id=ticket.id)
    assert res["sent"] is True
    return res["message_id"]


def _reply(db, sender, subject, in_reply_to=None, references=None, message_id="<cust-1@corp.com>"):
    hdr = f"From: {sender}\nSubject: {subject}\nMessage-ID: {message_id}\n"
    if in_reply_to:
        hdr += f"In-Reply-To: {in_reply_to}\n"
    if references:
        hdr += f"References: {references}\n"
    msg = email.message_from_string(hdr + "\nthanks, still broken")
    return mail.ingest(db, 1, msg, subject, sender, "thanks, still broken", "helpdesk@bank.com")


def _log(db):
    return [(e.outcome, e.detail) for e in db.query(HDMailIntakeLog).order_by(HDMailIntakeLog.id)]


def test_outbound_smtp_mail_carries_a_recorded_message_id(db, monkeypatch):
    t = _ticket(db)
    mid = _send_ack(db, monkeypatch, t)
    (sent,) = FakeSMTP.sent
    assert sent["Message-ID"] == mid and mid.endswith("@bank.com>")
    (row,) = db.query(HDMailMessage).all()
    assert (row.tenant_id, row.ticket_id, row.direction, row.message_id) == (1, t.id, "out", mail_thread.norm(mid))


def test_reply_with_subject_token_stripped_still_threads_by_in_reply_to(db, monkeypatch):
    t = _ticket(db)
    mid = _send_ack(db, monkeypatch, t)
    name = _reply(db, "Req@Corp.com", "Re: We've received your request", in_reply_to=mid)
    assert name == str(t.id) and db.replies == [(str(t.id), "Req@Corp.com")]
    assert db.query(HDTicket).count() == 1  # no new ticket
    assert _log(db) == [("threaded", "matched by Message-ID")]
    inbound = db.query(HDMailMessage).filter(HDMailMessage.direction == "in").one()
    assert inbound.ticket_id == t.id and inbound.message_id == "cust-1@corp.com"
    assert inbound.in_reply_to == mail_thread.norm(mid)


def test_references_chain_threads_when_in_reply_to_is_unknown(db, monkeypatch):
    t = _ticket(db)
    mid = _send_ack(db, monkeypatch, t)
    name = _reply(db, "req@corp.com", "Fwd: something else", in_reply_to="<not-ours@elsewhere>",
                  references=f"{mid} <not-ours@elsewhere>")
    assert name == str(t.id) and len(db.replies) == 1


def test_forged_in_reply_to_from_a_stranger_does_not_thread(db, monkeypatch):
    t = _ticket(db)
    mid = _send_ack(db, monkeypatch, t)
    name = _reply(db, "attacker@evil.com", f"Re: hello [#{t.id}]", in_reply_to=mid, references=mid,
                  message_id="<evil-1@evil.com>")
    assert db.replies == []  # nothing landed on the victim's ticket
    assert name != str(t.id) and db.query(HDTicket).count() == 2  # a brand-new ticket instead
    assert _log(db)[-1][0] == "created"


def test_message_ids_are_tenant_scoped(db, monkeypatch):
    t = _ticket(db)
    mid = _send_ack(db, monkeypatch, t)
    other = HDMailMessage(tenant_id=2, ticket_id=999, message_id="x@y", direction="out")
    db.add(other)
    db.commit()
    msg = email.message_from_string(f"In-Reply-To: {mid}\nReferences: <x@y>\n\nb")
    assert mail_thread.ticket_ids_for(db, 2, msg) == [999]
    assert mail_thread.ticket_ids_for(db, 1, msg) == [t.id]


def test_loop_guard_still_wins_over_a_matching_in_reply_to(db, monkeypatch):
    t = _ticket(db)
    mid = _send_ack(db, monkeypatch, t)
    msg = email.message_from_string(f"From: req@corp.com\nIn-Reply-To: {mid}\nX-Auto-Generated: hd-ack\n\nb")
    assert mail.ingest(db, 1, msg, "Re: x", "req@corp.com", "b") is None
    assert db.replies == [] and _log(db)[-1][0] == "loop_guard"


def test_subject_token_fallback_still_threads(db):
    t = _ticket(db)
    assert _reply(db, "req@corp.com", f"Re: VPN down [#{t.id}]") == str(t.id)
    assert _log(db) == [("threaded", "matched by subject [#id]")]


def test_header_parsing():
    msg = email.message_from_string("In-Reply-To: <A@B>\nReferences: <c@d> <A@b>\n <e@f>\n\nx")
    assert mail_thread.referenced_ids(msg) == ["a@b", "e@f", "c@d"]
    assert mail_thread.norm(" <Abc@Host> ") == "abc@host" and mail_thread.norm("") is None
