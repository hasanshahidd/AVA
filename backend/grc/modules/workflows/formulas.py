"""Safe formulas for "Set variables" steps, plus business-hours / time-zone helpers.

A formula is a small expression, e.g.  add_days({{payload.due_date}}, 7)  or
{{vars.q.count}} * 2 + 1  or  upper(concat("CVE ", {{payload.cve_id}})).

Security: the text is parsed with Python's `ast` and only a whitelist of node types is
evaluated: literals, + - * / %, comparisons, and/or/not, if-else and calls to the
functions in FUNCS. No names, attributes, subscripts, lambdas, comprehensions or
imports, so nothing outside the run's own data can be reached. {{templates}} become
bound values (never pasted into the source), so a value can't inject code. Size limits
stop memory/CPU abuse (no ** operator, capped string/list sizes, capped text length).
"""
from __future__ import annotations

import ast
import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional
from zoneinfo import ZoneInfo, available_timezones

MAX_FORMULA_LEN = 500
MAX_VALUE_LEN = 10_000        # longest string / list a formula may produce
MAX_ABS_NUMBER = 10 ** 15
NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,40}$")
_TPL = re.compile(r"\{\{\s*([\w.\-]+)\s*\}\}")


class FormulaError(ValueError):
    """A readable problem with a formula (shown on the step)."""


def _as_dt(v: Any) -> datetime:
    if isinstance(v, datetime):
        return v.replace(tzinfo=None) if v.tzinfo is None else v.astimezone(timezone.utc).replace(tzinfo=None)
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day)
    if isinstance(v, str) and v.strip():
        s = v.strip().replace("Z", "+00:00")
        try:
            d = datetime.fromisoformat(s)
        except ValueError:
            raise FormulaError(f"'{v}' is not a date (use YYYY-MM-DD or an ISO date-time)")
        return d if d.tzinfo is None else d.astimezone(timezone.utc).replace(tzinfo=None)
    raise FormulaError(f"{v!r} is not a date")


def _as_num(v: Any) -> float:
    if isinstance(v, bool):
        return float(v)
    if isinstance(v, (int, float)):
        return v
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        raise FormulaError(f"{v!r} is not a number")


def _iso(d: datetime) -> str:
    return d.replace(microsecond=0).isoformat()


def _str(v: Any) -> str:
    return "" if v is None else str(v)


FUNCS: Dict[str, Callable[..., Any]] = {
    "now": lambda: _iso(datetime.utcnow()),
    "today": lambda: date.today().isoformat(),
    "add_days": lambda d, n: _iso(_as_dt(d) + timedelta(days=_as_num(n))),
    "add_hours": lambda d, n: _iso(_as_dt(d) + timedelta(hours=_as_num(n))),
    "add_minutes": lambda d, n: _iso(_as_dt(d) + timedelta(minutes=_as_num(n))),
    "days_between": lambda a, b: (_as_dt(b) - _as_dt(a)).days,
    "date_only": lambda d: _as_dt(d).date().isoformat(),
    "len": lambda x: len(x) if isinstance(x, (str, list, dict)) else 0,
    "upper": lambda s: _str(s).upper(),
    "lower": lambda s: _str(s).lower(),
    "trim": lambda s: _str(s).strip(),
    "concat": lambda *a: "".join(_str(x) for x in a),
    "join": lambda xs, sep=", ": _str(sep).join(_str(x) for x in (xs or [])),
    "contains": lambda a, b: _str(b).lower() in _str(a).lower() if not isinstance(a, list) else b in a,
    "round": lambda x, nd=0: round(_as_num(x), int(_as_num(nd))),
    "abs": lambda x: abs(_as_num(x)),
    "min": lambda *a: min(_as_num(x) for x in a),
    "max": lambda *a: max(_as_num(x) for x in a),
    "int": lambda x: int(_as_num(x)),
    "float": lambda x: float(_as_num(x)),
    "str": _str,
    "coalesce": lambda *a: next((x for x in a if x not in (None, "")), None),
}

_BIN = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b, ast.Mult: lambda a, b: a * b,
        ast.Div: lambda a, b: a / b, ast.Mod: lambda a, b: a % b}
_CMP = {ast.Eq: lambda a, b: a == b, ast.NotEq: lambda a, b: a != b, ast.Lt: lambda a, b: a < b,
        ast.LtE: lambda a, b: a <= b, ast.Gt: lambda a, b: a > b, ast.GtE: lambda a, b: a >= b}


def _check_size(v: Any) -> Any:
    if isinstance(v, (str, list)) and len(v) > MAX_VALUE_LEN:
        raise FormulaError(f"Result is too long (over {MAX_VALUE_LEN} characters/items)")
    if isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) > MAX_ABS_NUMBER:
        raise FormulaError("Number is too large")
    return v


def _prepare(text: str):
    text = (text or "").strip()
    if not text:
        raise FormulaError("Formula is empty")
    if len(text) > MAX_FORMULA_LEN:
        raise FormulaError(f"Formula is longer than {MAX_FORMULA_LEN} characters")
    paths: List[str] = []

    def sub(m):
        paths.append(m.group(1))
        return f"__t{len(paths) - 1}"
    src = _TPL.sub(sub, text)
    try:
        tree = ast.parse(src, mode="eval")
    except SyntaxError:
        raise FormulaError("Formula is not valid (check brackets, commas and quotes)")
    return tree, paths


def check(text: str) -> None:
    """Parse-only validation (used when saving a workflow)."""
    tree, paths = _prepare(text)
    names = {f"__t{i}" for i in range(len(paths))}
    for n in ast.walk(tree):
        _allowed(n, names)


def _allowed(n: ast.AST, names: set) -> None:
    ok = (ast.Expression, ast.Constant, ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare, ast.IfExp, ast.Call,
          ast.Name, ast.Load, ast.And, ast.Or, ast.Not, ast.USub, ast.UAdd, ast.List, *(_BIN), *(_CMP))
    if not isinstance(n, ok):
        raise FormulaError(f"'{type(n).__name__}' is not allowed in a formula")
    if isinstance(n, ast.Name) and n.id not in names and n.id not in ("True", "False", "None") and n.id not in FUNCS:
        raise FormulaError(f"Unknown name '{n.id}' (use {{{{payload.x}}}} or {{{{vars.step.x}}}} for data)")
    if isinstance(n, ast.Call):
        if not isinstance(n.func, ast.Name) or n.func.id not in FUNCS:
            raise FormulaError(f"Unknown function (allowed: {', '.join(sorted(FUNCS))})")
        if n.keywords:
            raise FormulaError("Named arguments are not supported")
    if isinstance(n, ast.Constant) and isinstance(n.value, (str, bytes)) and len(n.value) > MAX_VALUE_LEN:
        raise FormulaError("Text in the formula is too long")


def evaluate(text: str, scope: Dict[str, Any], lookup: Callable[[Dict[str, Any], str], Any]) -> Any:
    """Evaluate a formula. `lookup(scope, 'payload.x')` resolves each {{template}}."""
    tree, paths = _prepare(text)
    bound = {f"__t{i}": lookup(scope, p) for i, p in enumerate(paths)}
    for n in ast.walk(tree):
        _allowed(n, set(bound))

    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant):
            return n.value
        if isinstance(n, ast.Name):
            if n.id in bound:
                return bound[n.id]
            if n.id in FUNCS:
                raise FormulaError(f"Use {n.id}(...) with brackets")
            return {"True": True, "False": False, "None": None}[n.id]
        if isinstance(n, ast.List):
            return _check_size([ev(x) for x in n.elts])
        if isinstance(n, ast.UnaryOp):
            v = ev(n.operand)
            return (not v) if isinstance(n.op, ast.Not) else (-_as_num(v) if isinstance(n.op, ast.USub) else _as_num(v))
        if isinstance(n, ast.BinOp):
            a, b = ev(n.left), ev(n.right)
            if isinstance(n.op, ast.Add) and (isinstance(a, str) or isinstance(b, str)):
                return _check_size(_str(a) + _str(b))
            if isinstance(n.op, ast.Mult) and (isinstance(a, (str, list)) or isinstance(b, (str, list))):
                raise FormulaError("Text can't be multiplied")
            try:
                return _check_size(_BIN[type(n.op)](_as_num(a), _as_num(b)))
            except ZeroDivisionError:
                raise FormulaError("Division by zero")
        if isinstance(n, ast.BoolOp):
            vals = [ev(v) for v in n.values]
            return all(vals) if isinstance(n.op, ast.And) else any(vals)
        if isinstance(n, ast.Compare):
            left = ev(n.left)
            for op, comp in zip(n.ops, n.comparators):
                right = ev(comp)
                try:
                    ok = _CMP[type(op)](left, right)
                except TypeError:
                    ok = _CMP[type(op)](_as_num(left), _as_num(right))
                if not ok:
                    return False
                left = right
            return True
        if isinstance(n, ast.IfExp):
            return ev(n.body) if ev(n.test) else ev(n.orelse)
        if isinstance(n, ast.Call):
            args = [ev(a) for a in n.args]
            try:
                return _check_size(FUNCS[n.func.id](*args))
            except FormulaError:
                raise
            except TypeError:
                raise FormulaError(f"{n.func.id}(): wrong number of values")
            except (ValueError, OverflowError) as e:
                raise FormulaError(f"{n.func.id}(): {e}")
        raise FormulaError(f"'{type(n).__name__}' is not allowed in a formula")
    return ev(tree)


# ── time zones & business hours ────────────────────────────────────────────

DEFAULT_HOURS = {"days": [1, 2, 3, 4, 5], "start": "09:00", "end": "17:00", "holidays": []}  # ISO days: 1=Mon … 7=Sun
_HM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def valid_timezone(tz: Optional[str]) -> bool:
    return tz in (None, "", "UTC") or tz in available_timezones()


def zone(tz: Optional[str]):
    return ZoneInfo(tz) if tz and tz != "UTC" else timezone.utc


def check_hours(bh: Optional[dict]) -> List[str]:
    """Problems with a business-hours setting (empty = fine)."""
    if not bh:
        return []
    errs = []
    days = bh.get("days")
    if not isinstance(days, list) or not days or any(d not in range(1, 8) for d in days):
        errs.append("Business days must be a list of 1 (Mon) to 7 (Sun)")
    s, e = str(bh.get("start") or ""), str(bh.get("end") or "")
    if not _HM.match(s) or not _HM.match(e):
        errs.append("Business hours start/end must be HH:MM")
    elif s >= e:
        errs.append("Business hours must end after they start")
    hol = bh.get("holidays") or []
    if not isinstance(hol, list) or len(hol) > 366 or any(not _DAY.match(str(h)) for h in hol):
        errs.append("Holidays must be dates like 2026-12-25 (at most 366)")
    return errs


def _hours(bh: Optional[dict]) -> dict:
    return {**DEFAULT_HOURS, **(bh or {})}


def _local(now_utc: datetime, tz: Optional[str]) -> datetime:
    return now_utc.replace(tzinfo=timezone.utc).astimezone(zone(tz))


def in_business_hours(now_utc: datetime, bh: Optional[dict], tz: Optional[str]) -> bool:
    h = _hours(bh)
    loc = _local(now_utc, tz)
    if loc.isoweekday() not in h["days"] or loc.date().isoformat() in set(h["holidays"]):
        return False
    return h["start"] <= loc.strftime("%H:%M") < h["end"]


def next_business_start(now_utc: datetime, bh: Optional[dict], tz: Optional[str]) -> datetime:
    """When business hours next begin (naive UTC). Returns now_utc if they already have."""
    if in_business_hours(now_utc, bh, tz):
        return now_utc
    h = _hours(bh)
    z = zone(tz)
    loc = _local(now_utc, tz)
    sh, sm = map(int, h["start"].split(":"))
    for add in range(0, 400):  # at most ~a year of holidays/weekends
        d = (loc + timedelta(days=add)).date()
        if d.isoweekday() not in h["days"] or d.isoformat() in set(h["holidays"]):
            continue
        start = datetime.combine(d, time(sh, sm), tzinfo=z)
        if start > loc:
            return start.astimezone(timezone.utc).replace(tzinfo=None)
    raise FormulaError("Business hours never start (check days and holidays)")
