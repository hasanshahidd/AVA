"""Formulas (safe evaluator) and business hours / time zones: behaviour and attack-style inputs."""
from datetime import datetime

import pytest

from grc.modules.workflows import engine
from grc.modules.workflows import formulas as F

SCOPE = {"payload": {"due": "2026-11-27", "n": 4, "cve": "cve-2026-1", "ids": [1, 2, 3], "name": "x\"); __import__('os')#"},
         "vars": {"q": {"count": 7}}}


def ev(text):
    return F.evaluate(text, SCOPE, engine._lookup)


@pytest.mark.parametrize("text,expected", [
    ("1 + 2 * 3", 7), ("{{vars.q.count}} * 2 + 1", 15), ("10 % 4", 2), ("7 / 2", 3.5), ("-{{payload.n}}", -4),
    ("add_days({{payload.due}}, 7)", "2026-12-04T00:00:00"), ("add_hours('2026-01-01T10:00:00', 5)", "2026-01-01T15:00:00"),
    ("days_between('2026-01-01', {{payload.due}})", 330), ("date_only('2026-03-04T10:11:12Z')", "2026-03-04"),
    ("upper({{payload.cve}})", "CVE-2026-1"), ("concat('#', {{vars.q.count}})", "#7"), ("len({{payload.ids}})", 3),
    ("join({{payload.ids}}, '-')", "1-2-3"), ("'high' if {{vars.q.count}} > 5 else 'low'", "high"),
    ("{{payload.n}} >= 4 and not False", True), ("1 < 2 < 3", True), ("coalesce({{payload.missing}}, 'none')", "none"),
    ("round(2.567, 2)", 2.57), ("max(1, {{payload.n}}, 3)", 4), ("contains({{payload.cve}}, 'CVE')", True),
    ("'a' + {{payload.n}}", "a4"), ("trim('  x ')", "x"), ("int('12')", 12),
])
def test_formulas_compute(text, expected):
    assert ev(text) == expected


def test_template_values_are_data_never_code():
    # the value contains python; it must come back as plain text, not run
    assert ev("{{payload.name}}") == SCOPE["payload"]["name"]
    assert ev("concat({{payload.name}}, '!')").endswith("!")


@pytest.mark.parametrize("text", [
    "__import__('os').system('echo hi')", "open('x')", "().__class__.__bases__[0]", "[x for x in (1,2)]",
    "(lambda: 1)()", "{{payload.ids}}[0]", "payload", "eval('1')", "getattr(1, 'real')", "2 ** 100",
    "'a' * 1000000", "upper(s='x')", "{1: 2}", "x := 1", "import os",
])
def test_dangerous_or_unsupported_formulas_are_refused(text):
    with pytest.raises(F.FormulaError):
        ev(text)


@pytest.mark.parametrize("text", ["", "   ", "x" * 501, "1 +", "(1", "add_days('nope', 1)", "1/0", "int('abc')",
                                  "now(1)", "upper", "concat(upper)"])
def test_bad_formulas_give_readable_errors(text):
    with pytest.raises(F.FormulaError):
        ev(text)


def test_result_size_is_capped():
    big = {"payload": {"s": "x" * 6000}, "vars": {}}
    with pytest.raises(F.FormulaError):
        F.evaluate("{{payload.s}} + {{payload.s}}", big, engine._lookup)


def test_check_is_parse_only():
    F.check("add_days({{payload.due_date}}, 7)")
    with pytest.raises(F.FormulaError):
        F.check("open('x')")


# ── business hours / time zones ───────────────────────────────────────────

BH = {"days": [1, 2, 3, 4, 5], "start": "09:00", "end": "17:00", "holidays": ["2026-12-25"]}


@pytest.mark.parametrize("utc,tz,inside", [
    (datetime(2026, 11, 30, 5, 0), "Asia/Karachi", True),       # Mon 10:00 PKT
    (datetime(2026, 11, 30, 3, 0), "Asia/Karachi", False),      # Mon 08:00 PKT
    (datetime(2026, 11, 30, 12, 0), "Asia/Karachi", False),     # Mon 17:00 PKT (end is exclusive)
    (datetime(2026, 11, 29, 6, 0), "Asia/Karachi", False),      # Sunday
    (datetime(2026, 12, 25, 6, 0), "Asia/Karachi", False),      # holiday
    (datetime(2026, 11, 30, 14, 0), "America/New_York", True),  # Mon 09:00 EST
    (datetime(2026, 11, 30, 10, 0), None, True),                # UTC
])
def test_in_business_hours(utc, tz, inside):
    assert F.in_business_hours(utc, BH, tz) is inside


def test_next_business_start_skips_weekend_and_holiday():
    fri_evening = datetime(2026, 12, 24, 13, 0)  # Thu 18:00 PKT; Fri 25th is a holiday
    assert F.next_business_start(fri_evening, BH, "Asia/Karachi") == datetime(2026, 12, 28, 4, 0)  # Mon 09:00 PKT
    inside = datetime(2026, 11, 30, 5, 0)
    assert F.next_business_start(inside, BH, "Asia/Karachi") == inside


def test_next_business_start_handles_dst():
    # US clocks go forward on 8 Mar 2026: 09:00 New York is 14:00 UTC before, 13:00 UTC after
    assert F.next_business_start(datetime(2026, 3, 6, 23, 0), BH, "America/New_York") == datetime(2026, 3, 9, 13, 0)


@pytest.mark.parametrize("bh,ok", [
    (BH, True), (None, True), ({"days": [], "start": "09:00", "end": "17:00"}, False),
    ({"days": [8], "start": "09:00", "end": "17:00"}, False), ({"days": [1], "start": "9", "end": "17:00"}, False),
    ({"days": [1], "start": "18:00", "end": "17:00"}, False), ({"days": [1], "start": "09:00", "end": "17:00", "holidays": ["xmas"]}, False),
    ({"days": [1], "start": "09:00", "end": "17:00", "holidays": ["2026-01-01"] * 400}, False),
])
def test_business_hours_validation(bh, ok):
    assert (F.check_hours(bh) == []) is ok


def test_never_open_hours_raise():
    from datetime import date, timedelta
    mondays = [(date(2025, 12, 29) + timedelta(weeks=w)).isoformat() for w in range(70)]  # every Monday, 16 months
    with pytest.raises(F.FormulaError):
        F.next_business_start(datetime(2026, 1, 1), {"days": [1], "start": "09:00", "end": "17:00", "holidays": mondays}, None)


@pytest.mark.parametrize("tz,ok", [("Asia/Karachi", True), ("UTC", True), (None, True), ("", True), ("Mars/Base", False),
                                   ("../../etc/passwd", False)])
def test_timezone_validation(tz, ok):
    assert F.valid_timezone(tz) is ok
