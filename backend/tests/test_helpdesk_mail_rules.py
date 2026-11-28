"""Mailbox rules: built-in auto-reply rule, loop guard kept, first-match-wins + continue,
routing a new ticket, block sender, spam, regex safety, the Test box and the intake log."""
import email
import os
import time

os.environ.setdefault("SESSION_SECRET", "test-hd-mail-rules")

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import HDMailBlockedSender, HDMailIntakeLog, HDMailRule, HDTag, HDTicket, HDTicketTag
from grc.modules.helpdesk_native import mail, mail_rules


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDTicket, HDMailRule, HDMailBlockedSender, HDMailIntakeLog, HDTag, HDTicketTag):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    created = []

    def fake_create(db_, tid, data, raised_by=None):
        t = HDTicket(tenant_id=tid, subject=data["subject"], description=data.get("description"),
                     raised_by=raised_by, process=data.get("process") or "incident",
                     priority_id=data.get("priority_id"), agent_group_id=data.get("agent_group_id"),
                     ticket_type_id=data.get("ticket_type_id"), department_id=data.get("department_id"))
        db_.add(t)
        db_.commit()
        created.append(data)
        return {"ok": True, "name": str(t.id)}

    monkeypatch.setattr(mail.tickets, "create_ticket", fake_create)
    monkeypatch.setattr(mail_rules, "hd_audit", lambda *a, **k: None)
    monkeypatch.setattr(mail_rules, "tenant_id", lambda _db: 1)
    s.created = created
    yield s
    s.close()


def _mail(headers="", sender="req@corp.com", subject="Printer jammed", to="helpdesk@bank.com"):
    return email.message_from_string(f"From: {sender}\nTo: {to}\n{headers}\n\nbody")


def _ingest(db, headers="", sender="req@corp.com", subject="Printer jammed", **kw):
    return mail.ingest(db, 1, _mail(headers, sender, subject, **kw), subject, sender, "body", "helpdesk@bank.com")


def _log(db):
    return [(e.outcome, e.from_addr, e.rule_id) for e in db.query(HDMailIntakeLog).order_by(HDMailIntakeLog.id)]


def _rule(db, **kw):
    kw.setdefault("name", "r")
    kw.setdefault("position", 50)
    r = HDMailRule(tenant_id=1, **kw)
    db.add(r)
    db.commit()
    return r


def test_human_mail_creates_ticket_and_is_logged(db):
    name = _ingest(db)
    assert name and db.query(HDTicket).count() == 1
    assert _log(db) == [("created", "req@corp.com", None)]


@pytest.mark.parametrize("hdr", ["Auto-Submitted: auto-replied", "X-Autoreply: yes",
                                 "Precedence: bulk", "Precedence: list"])
def test_builtin_rule_ignores_auto_replies_and_bulk(db, hdr):
    assert _ingest(db, hdr) is None
    builtin = db.query(HDMailRule).filter(HDMailRule.builtin_key == mail_rules.BUILTIN_AUTO).one()
    assert builtin.enabled and builtin.name == "Ignore auto-replies and bulk mail"
    assert _log(db) == [("ignored", "req@corp.com", builtin.id)]
    assert db.query(HDTicket).count() == 0


def test_auto_submitted_no_is_a_human(db):
    assert _ingest(db, "Auto-Submitted: no") is not None


def test_disabled_builtin_lets_bulk_through(db):
    mail_rules.ensure_defaults(db, 1)
    db.query(HDMailRule).update({"enabled": False})
    db.commit()
    assert _ingest(db, "Precedence: bulk") is not None


def test_existing_loop_guard_runs_first_and_is_logged(db):
    assert _ingest(db, "X-Auto-Generated: hd-acknowledgement") is None
    assert _log(db) == [("loop_guard", "req@corp.com", None)]


def test_route_rule_sets_fields_first_match_wins_with_continue(db):
    first = _rule(db, name="corp", position=10, conditions=[{"field": "from_domain", "op": "equals", "value": "corp.com"}],
                  action="route", continue_matching=True, set_priority_id=7, set_team_id=3, add_tag="VIP")
    _rule(db, name="printers", position=20, conditions=[{"field": "subject", "op": "contains", "value": "printer"}],
          action="route", set_priority_id=9, set_process="service_request", add_tag="Printers")
    _rule(db, name="never reached", position=30, conditions=[{"field": "subject", "op": "contains", "value": "jam"}],
          action="spam")
    name = _ingest(db)
    t = db.query(HDTicket).filter(HDTicket.id == int(name)).one()
    assert (t.priority_id, t.agent_group_id, t.process) == (7, 3, "service_request")  # earlier rule wins priority
    assert sorted(tg.name for tg in db.query(HDTag)) == ["Printers", "VIP"]
    assert db.query(HDTicketTag).count() == 2
    assert _log(db) == [("created", "req@corp.com", first.id)]


def test_rule_without_continue_stops(db):
    _rule(db, name="a", position=10, conditions=[{"field": "from", "op": "equals", "value": "REQ@corp.com"}],
          action="route", set_priority_id=1)
    _rule(db, name="b", position=20, conditions=[{"field": "from", "op": "contains", "value": "corp"}], action="ignore")
    assert _ingest(db) is not None


AUTH_OK = "Authentication-Results: mx.bank.com; dmarc=pass (p=REJECT) header.from=corp.com"


def test_block_sender_blocks_later_mail_even_after_rule_disabled(db):
    r = _rule(db, name="block", conditions=[{"field": "subject", "op": "contains", "value": "lottery"}],
              action="block_sender")
    assert _ingest(db, subject="You won the lottery", headers=AUTH_OK) is None
    assert db.query(HDMailBlockedSender.address).scalar() == "req@corp.com"
    r.enabled = False
    db.commit()
    assert _ingest(db, subject="normal mail") is None
    assert [o for o, *_ in _log(db)] == ["blocked", "blocked"]


def test_spam_and_to_mailbox_condition(db):
    _rule(db, name="spam box", match="all", action="spam",
          conditions=[{"field": "to", "op": "equals", "value": "promo@bank.com"}])
    assert _ingest(db, to="promo@bank.com") is None
    assert _ingest(db, to="other@bank.com") is not None
    assert [o for o, *_ in _log(db)] == ["spam", "created"]


def test_header_condition_any_match(db):
    _rule(db, name="hdr", match="any", action="ignore",
          conditions=[{"field": "header", "header": "X-Mailer", "op": "contains", "value": "bulkmailer"},
                      {"field": "subject", "op": "regex", "value": r"^\[newsletter\]"}])
    assert _ingest(db, "X-Mailer: BulkMailer 2.0") is None
    assert _ingest(db, subject="[Newsletter] November") is None
    assert _ingest(db, subject="Need help") is not None


def test_threaded_reply_is_logged(db, monkeypatch):
    t = HDTicket(tenant_id=1, subject="VPN", raised_by="req@corp.com")
    db.add(t)
    db.commit()
    monkeypatch.setattr(mail.tickets, "receive_customer_reply", lambda *a, **k: {"name": str(t.id)})
    assert _ingest(db, subject=f"Re: VPN [#{t.id}]") == str(t.id)
    assert _log(db) == [("threaded", "req@corp.com", None)]


def test_regex_is_time_boxed():
    s = mail_rules.sample(email.message_from_string("\n\n"), "a" * 499 + "!", "x@y.com")
    started = time.monotonic()
    assert mail_rules.cond_matches({"field": "subject", "op": "regex", "value": r"^(a|a)*$"}, s) in (True, False)
    assert time.monotonic() - started < 2


def test_rule_body_validation():
    with pytest.raises(ValidationError):
        mail_rules.RuleBody(name="x", action="ignore", conditions=[{"field": "subject", "op": "regex", "value": "("}])
    with pytest.raises(ValidationError):
        mail_rules.RuleBody(name="x", action="route", conditions=[{"field": "subject", "op": "contains", "value": "a"}])
    with pytest.raises(ValidationError):
        mail_rules.RuleBody(name="x", action="ignore", conditions=[{"field": "header", "op": "present"}])
    with pytest.raises(ValidationError):  # header names are plain tokens
        mail_rules.RuleBody(name="x", action="ignore",
                            conditions=[{"field": "header", "header": "X-A\r\nB", "op": "present"}])


def test_crud_builtin_not_deletable_and_reorder(db):
    rules = mail_rules.list_rules(db=db, _=True)["rules"]
    builtin = rules[0]
    assert builtin["builtin"]
    with pytest.raises(HTTPException) as e:
        mail_rules.delete_rule(builtin["id"], request=None, db=db, actor="admin@x", _=True)
    assert e.value.status_code == 400
    body = mail_rules.RuleBody(name="corp", action="ignore",
                               conditions=[{"field": "from_domain", "op": "equals", "value": "corp.com"}],
                               set_priority_id=5)  # dropped: an ignore rule never routes
    new = mail_rules.create_rule(body, request=None, db=db, actor="admin@x", _=True)
    assert new["set_priority_id"] is None and new["position"] > builtin["position"]
    out = mail_rules.reorder_rules(mail_rules.OrderBody(ids=[new["id"], builtin["id"]]), request=None,
                                   db=db, actor="admin@x", _=True)
    assert [r["id"] for r in out["rules"]] == [new["id"], builtin["id"]]
    with pytest.raises(HTTPException):
        mail_rules.reorder_rules(mail_rules.OrderBody(ids=[new["id"]]), request=None, db=db, actor="a", _=True)


def test_crud_rejects_other_tenant_targets(db):
    body = mail_rules.RuleBody(name="x", action="route", set_team_id=99,
                               conditions=[{"field": "subject", "op": "contains", "value": "a"}])
    from grc.models import Team
    Team.__table__.create(db.get_bind())
    db.add(Team(tenant_id=2, name="Other tenant"))
    db.commit()
    body.set_team_id = db.query(Team.id).scalar()
    with pytest.raises(HTTPException) as e:
        mail_rules.create_rule(body, request=None, db=db, actor="a", _=True)
    assert e.value.status_code == 400


def test_test_box_reports_match_and_writes_nothing(db):
    _rule(db, name="block", conditions=[{"field": "subject", "op": "contains", "value": "win"}], action="block_sender")
    mail_rules.ensure_defaults(db, 1)
    db.commit()
    out = mail_rules.test_rules(mail_rules.TestBody(sender="a@b.com", subject="You win", headers=""), db=db, _=True)
    assert out["outcome"] == "blocked" and out["deciding_rule"]["name"] == "block"
    assert db.query(HDMailBlockedSender).count() == 0  # dry run
    out = mail_rules.test_rules(mail_rules.TestBody(sender="a@b.com", subject="hi", headers="Precedence: bulk"),
                                db=db, _=True)
    assert out["outcome"] == "ignored" and out["deciding_rule"]["builtin"]
    out = mail_rules.test_rules(mail_rules.TestBody(sender="a@b.com", subject="hi",
                                                    headers="X-Auto-Generated: hd-notification"), db=db, _=True)
    assert out["outcome"] == "loop_guard" and out["deciding_rule"] is None
    assert mail_rules.test_rules(mail_rules.TestBody(sender="a@b.com", subject="hi"), db=db, _=True)["outcome"] == "created"
    assert db.query(HDMailIntakeLog).count() == 0


def test_intake_log_and_unblock_are_tenant_scoped(db):
    _ingest(db)
    db.add(HDMailIntakeLog(tenant_id=2, outcome="created", from_addr="other@t2.com"))
    db.add(HDMailBlockedSender(tenant_id=2, address="x@t2.com"))
    db.commit()
    entries = mail_rules.intake_log(db=db, _=True)["entries"]
    assert [e["from"] for e in entries] == ["req@corp.com"]
    other = db.query(HDMailBlockedSender).filter(HDMailBlockedSender.tenant_id == 2).one()
    with pytest.raises(HTTPException):
        mail_rules.unblock(other.id, request=None, db=db, actor="a", _=True)
    assert mail_rules.list_blocked(db=db, _=True)["senders"] == []


# ─── security fixes: spoofed senders are never auto-blocked; bounded evaluation ──
def test_unauthenticated_block_sender_drops_the_mail_but_does_not_block(db):
    _rule(db, name="block", conditions=[{"field": "subject", "op": "contains", "value": "lottery"}],
          action="block_sender")
    forged_below = "Authentication-Results: mx.bank.com; dmarc=fail header.from=corp.com\n" + AUTH_OK
    for headers in ("", "Authentication-Results: mx.bank.com; dmarc=fail header.from=corp.com", forged_below,
                    "Authentication-Results: mx; dmarc=pass header.from=other.com"):
        assert _ingest(db, subject="You won the lottery", headers=headers) is None  # still dropped
    assert db.query(HDMailBlockedSender).count() == 0
    assert all("not blocked: sender not authenticated" in e.detail for e in db.query(HDMailIntakeLog))
    assert _ingest(db, subject="normal mail") is not None  # the real customer still gets through


def test_sender_authenticated_rules():
    def ok(header, sender="req@corp.com"):
        return mail_rules.sender_authenticated(email.message_from_string(header + "\n\nx"), sender)
    assert ok(AUTH_OK)
    assert ok("Authentication-Results: mx; spf=pass smtp.mailfrom=req@corp.com; dkim=pass header.i=@corp.com")
    assert not ok("Authentication-Results: mx; spf=pass smtp.mailfrom=req@corp.com; dkim=fail header.d=corp.com")
    assert not ok("Authentication-Results: mx; spf=pass smtp.mailfrom=x@evil.com; dkim=pass header.d=corp.com")
    assert not ok("X-Other: 1")


def test_values_are_capped_and_evaluation_has_a_time_budget(db, monkeypatch):
    many = ", ".join(f"u{i}@x.com" for i in range(200))
    s = mail_rules.sample(email.message_from_string(f"To: {many}\n\nx"), "s", "a@b.c")
    assert len(mail_rules._values({"field": "to"}, s)) == mail_rules.VALUES_CAP
    for i in range(3):
        _rule(db, name=f"r{i}", conditions=[{"field": "subject", "op": "contains", "value": "x"}],
              action="route", add_tag=f"t{i}", continue_matching=True, enabled=True)
    clock = iter([0.0, 0.1, 0.9, 5.0, 9.0])  # budget spent before the 2nd rule
    monkeypatch.setattr(mail_rules, "_now", lambda: next(clock))
    v = mail_rules.evaluate(db, 1, mail_rules.sample(email.message_from_string("\n\nx"), "x", "a@b.c"), dry_run=True)
    assert v.tags == ["t0"]
