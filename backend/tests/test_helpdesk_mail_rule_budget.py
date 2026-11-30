"""Mail-rule time budget is enforced per condition, not just between rules: a catastrophic
regex returns within a bound as a no-match, later rules don't run past the budget, values
are capped, and bad patterns are refused at save time with a plain 400."""
import email
import os
import time

os.environ.setdefault("SESSION_SECRET", "test-hd-mail-rule-budget")

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import HDMailBlockedSender, HDMailIntakeLog, HDMailRule
from grc.modules.helpdesk_native import mail_rules

EVIL = r"(a+)+$"
LONG = "a" * 400 + "b"  # inside SUBJECT_CAP, so the "b" that forces backtracking survives the cap


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (HDMailRule, HDMailBlockedSender, HDMailIntakeLog):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    monkeypatch.setattr(mail_rules, "hd_audit", lambda *a, **k: None)
    monkeypatch.setattr(mail_rules, "tenant_id", lambda _db: 1)
    yield s
    s.close()


def _sample(subject=LONG, sender="x@y.com", headers="\n\n"):
    return mail_rules.sample(email.message_from_string(headers), subject, sender)


def _cond(value=EVIL, field="subject"):
    return {"field": field, "op": "regex", "value": value}


def test_catastrophic_regex_returns_fast_as_no_match():
    started = time.monotonic()
    assert mail_rules.cond_matches(_cond(), _sample()) is False
    assert time.monotonic() - started < 1


def test_one_condition_over_many_values_shares_one_timeout():
    many = ", ".join(f"{'a' * 300}{i}@x.com" for i in range(200))
    s = _sample(headers=f"To: {many}\n\nx")
    started = time.monotonic()
    assert mail_rules.cond_matches(_cond(r"^(a+)+@nomatch$", field="to"), s) is False
    assert time.monotonic() - started < 1  # not 50 values x REGEX_TIMEOUT


def test_inputs_are_capped():
    s = _sample(subject="s" * 5000, sender="a" * 5000 + "@x.com", headers="X-Big: " + "b" * 5000 + "\n\n")
    assert len(s.sender) == mail_rules.VALUE_CAP and len(s.subject) == mail_rules.SUBJECT_CAP
    assert len(mail_rules._values({"field": "header", "header": "X-Big"}, s)[0]) == mail_rules.VALUE_CAP


def test_spent_budget_stops_later_rules(db, monkeypatch):
    # stored rules can predate the save-time check: the evaluator must still hold the line
    monkeypatch.setattr(mail_rules, "EVAL_BUDGET", 0.1)  # well under 20 timed-out conditions
    for i in range(20):
        db.add(HDMailRule(tenant_id=1, name=f"slow{i}", position=10 + i, enabled=True, match="all",
                          conditions=[_cond()], action="route", add_tag=f"t{i}", continue_matching=True))
    db.add(HDMailRule(tenant_id=1, name="last", position=99, enabled=True, match="all",
                      conditions=[{"field": "subject", "op": "contains", "value": "a"}],
                      action="route", add_tag="late", continue_matching=True))
    db.commit()
    started = time.monotonic()
    v = mail_rules.evaluate(db, 1, _sample(), dry_run=True)
    elapsed = time.monotonic() - started
    assert elapsed < mail_rules.EVAL_BUDGET + 0.5  # 20 x REGEX_TIMEOUT would be ~1s; the budget caps it
    assert "late" not in v.tags  # the cheap rule after the budget never ran


def test_regex_gets_only_what_is_left_of_the_budget():
    started = time.monotonic()
    assert mail_rules.cond_matches(_cond(), _sample(), deadline=time.monotonic() - 1) is False
    assert time.monotonic() - started < 0.05


@pytest.mark.parametrize("pattern", [r"(a+)+$", r"(a*)*", r"(\w+\s?)*$", r"((ab)+)+", r"(?:x{2,})+?"])
def test_nested_quantifiers_are_refused(pattern):
    assert mail_rules.nested_quantifier(pattern)
    assert "repeats a group" in mail_rules.pattern_problem(pattern)


@pytest.mark.parametrize("pattern", [r"^(bulk|junk|list)$", r"^\[newsletter\]", r"(a+)?", r"[(a+)]+",
                                     r"\(a+\)+", r"(?i)invoice \d+", r"(ab)+", r"a{2,}b*"])
def test_ordinary_patterns_are_allowed(pattern):
    assert mail_rules.pattern_problem(pattern) is None


def _body(value, op="regex"):
    return mail_rules.RuleBody(name="x", action="ignore", conditions=[{"field": "subject", "op": op, "value": value}])


@pytest.mark.parametrize("value,op,msg", [
    (EVIL, "regex", "repeats a group"),
    ("(", "regex", "invalid regular expression"),
    ("a" * 201, "regex", "too long"),
    ("a" * 201, "contains", "too long"),
])
def test_save_refuses_bad_values_with_a_400(db, value, op, msg):
    with pytest.raises(HTTPException) as e:
        mail_rules.create_rule(_body(value, op), request=None, db=db, actor="admin@x", _=True)
    assert e.value.status_code == 400 and msg in e.value.detail and e.value.detail.startswith("Condition 1:")
    assert db.query(HDMailRule).filter(HDMailRule.builtin_key.is_(None)).count() == 0
    ok = mail_rules.create_rule(_body(r"^\[newsletter\]"), request=None, db=db, actor="admin@x", _=True)
    with pytest.raises(HTTPException) as e:
        mail_rules.update_rule(ok["id"], _body(value, op), request=None, db=db, actor="admin@x", _=True)
    assert e.value.status_code == 400
