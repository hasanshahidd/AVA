"""DB & Device Health operations: calculated metrics (Cicada), SLO / error-budget math (Coroot).

Calculated metrics live in provider_config["db_health"]["calculated"]:
  [{"key": "calc_<slug>", "label", "expr", "unit", "warn", "crit", "low_is_bad": bool}]
`expr` is arithmetic over the latest run's numeric check values, evaluated with a whitelisting AST
walker (never eval): numbers, + - * / ( ), unary -, min/max/abs/round, and check keys as variables.
"""
from __future__ import annotations

import ast
import math
import re
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional

MAX_EXPR = 200
MAX_CALCULATED = 20
_KEY = re.compile(r"^calc_[a-z0-9_]{1,40}$")
_VAR = re.compile(r"^[a-z][a-z0-9_]{0,79}$")          # check keys: lowercase, never _dunder_
_FUNCS = {"min": min, "max": max, "abs": abs, "round": round}
_BINOPS = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b,
           ast.Mult: lambda a, b: a * b, ast.Div: lambda a, b: a / b}


def parse_expr(expr: str, allowed_vars: Optional[Iterable[str]] = None) -> ast.Expression:
    """Parse and whitelist-check an expression; raise ValueError on anything outside the language."""
    if not isinstance(expr, str) or not expr.strip():
        raise ValueError("expression is empty")
    if len(expr) > MAX_EXPR:
        raise ValueError(f"expression longer than {MAX_EXPR} characters")
    try:
        tree = ast.parse(expr.strip(), mode="eval")
    except SyntaxError:
        raise ValueError("expression is not valid arithmetic") from None
    allowed = set(allowed_vars) if allowed_vars is not None else None
    func_names = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Expression, ast.Load, ast.USub, ast.UAdd)) or type(node) in _BINOPS:
            continue
        if isinstance(node, ast.BinOp) and type(node.op) in _BINOPS:
            continue
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            continue
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            continue
        if isinstance(node, ast.Call):
            if not (isinstance(node.func, ast.Name) and node.func.id in _FUNCS) or node.keywords or not node.args:
                raise ValueError("only min(), max(), abs() and round() may be called")
            func_names.add(id(node.func))
            continue
        if isinstance(node, ast.Name):
            if id(node) in func_names:     # ast.walk is breadth-first: a Call is seen before its func
                continue
            if not _VAR.match(node.id):
                raise ValueError(f"'{node.id}' is not a check key")
            if allowed is not None and node.id not in allowed:
                raise ValueError(f"unknown check '{node.id}'")
            continue
        raise ValueError(f"'{type(node).__name__}' is not allowed in an expression")
    return tree


def evaluate(tree: ast.Expression, values: Dict[str, Any]) -> float:
    """Evaluate a tree from parse_expr. Raises ValueError (missing value) or ZeroDivisionError."""
    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant):
            return n.value
        if isinstance(n, ast.Name):
            v = values.get(n.id)
            if v is None:
                raise ValueError(f"no value for '{n.id}' in the latest run")
            return v
        if isinstance(n, ast.UnaryOp):
            return -ev(n.operand) if isinstance(n.op, ast.USub) else ev(n.operand)
        if isinstance(n, ast.BinOp):
            return _BINOPS[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.Call):
            args = [ev(a) for a in n.args]
            if n.func.id == "round":
                if len(args) > 2:
                    raise ValueError("round() takes a value and optional digits")
                return round(args[0], max(-10, min(10, int(args[1])))) if len(args) == 2 else round(args[0])
            if n.func.id == "abs" and len(args) != 1:
                raise ValueError("abs() takes one value")
            return _FUNCS[n.func.id](*args)
        raise ValueError("invalid expression")          # unreachable after parse_expr

    out = float(ev(tree))
    if not math.isfinite(out):
        raise ValueError("result is not a finite number")
    return out


def _num(v) -> Optional[float]:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def validate_calculated(items: Any, check_keys: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]:
    """Return cleaned calculated-metric definitions or raise ValueError. Pass the engine's check keys
    (ENGINES[itype].CHECKS) to also reject variables that are not checks of that engine."""
    if items is None:
        return []
    if not isinstance(items, list):
        raise ValueError("calculated must be a list")
    if len(items) > MAX_CALCULATED:
        raise ValueError(f"at most {MAX_CALCULATED} calculated metrics")
    keys = list(check_keys) if check_keys is not None else None
    out, seen = [], set()
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            raise ValueError(f"calculated[{i}] must be an object")
        key = str(it.get("key") or "")
        if not _KEY.match(key):
            raise ValueError(f"calculated[{i}]: key must look like calc_<lowercase_slug>")
        if key in seen:
            raise ValueError(f"duplicate calculated key '{key}'")
        seen.add(key)
        parse_expr(it.get("expr"), keys)
        row = {"key": key, "label": str(it.get("label") or key)[:100], "expr": it["expr"].strip(),
               "unit": str(it.get("unit") or "")[:20], "low_is_bad": bool(it.get("low_is_bad", False))}
        for t in ("warn", "crit"):
            if it.get(t) is not None:
                v = _num(it[t]) if not isinstance(it[t], str) else _num(_float(it[t], key, t))
                if v is None:
                    raise ValueError(f"{key}: {t} must be a number")
                row[t] = v
        if "warn" in row and "crit" in row and (
                (row["warn"] < row["crit"]) if row["low_is_bad"] else (row["warn"] > row["crit"])):
            raise ValueError(f"{key}: warn must be {'>=' if row['low_is_bad'] else '<='} crit")
        out.append(row)
    return out


def _float(s: str, key: str, t: str) -> float:
    try:
        return float(s)
    except ValueError:
        raise ValueError(f"{key}: {t} must be a number") from None


def _grade(value: float, c: Dict[str, Any]) -> str:
    worse = (lambda v, t: v <= t) if c.get("low_is_bad") else (lambda v, t: v >= t)
    if c.get("crit") is not None and worse(value, c["crit"]):
        return "crit"
    if c.get("warn") is not None and worse(value, c["warn"]):
        return "warn"
    return "ok"


def calculated_rows(run_results: List[Dict[str, Any]], calculated: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """Extra result rows (engine.run_catalogue shape) for each calculated metric over this run's values."""
    values = {r.get("key"): _num(r.get("value")) for r in run_results or []
              if r.get("status") not in ("error", "n_a")}
    out = []
    for c in calculated or []:
        th = {t: c[t] for t in ("warn", "crit") if c.get(t) is not None}
        row: Dict[str, Any] = {"key": c["key"], "label": c.get("label") or c["key"], "unit": c.get("unit") or "",
                               "thresholds": th}
        try:
            value = evaluate(parse_expr(c["expr"]), values)
            row.update(status=_grade(value, c), value=round(value, 6), detail={"expr": c["expr"], "calculated": True})
        except ZeroDivisionError:
            row.update(status="error", value=None, detail={"expr": c["expr"], "note": "division by zero"})
        except (ValueError, TypeError, OverflowError) as exc:
            row.update(status="error", value=None, detail={"expr": c["expr"], "note": str(exc)[:300]})
        out.append(row)
    return out


# ---------------------------------------------------------------- SLOs
# Google SRE workbook multiwindow burn-rate alerting: page on fast burn, ticket on slow burn.
FAST_BURN, SLOW_BURN, BUDGET_BURN = 14.4, 6.0, 1.0


def _good(slo, run) -> bool:
    if run.error:
        return False
    rows = {r.get("key"): r for r in run.results or []}
    if slo.kind == "latency":
        v = _num((rows.get(slo.check_key) or {}).get("value"))
        return v is not None and slo.threshold is not None and v <= slo.threshold
    row = rows.get(slo.check_key or "availability") or rows.get("reachable")
    if row is not None:
        return row.get("status") not in ("crit", "error")
    return run.status != "crit"


def _burn(samples: List[tuple], since: datetime, budget: float) -> Optional[float]:
    w = [g for t, g in samples if t >= since]
    return round((w.count(False) / len(w)) / budget, 3) if w else None


def slo_status(db, slo, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Good/total samples, achieved %, error budget left and burn rates from stored DbHealthRun rows.
    ponytail: one sample per stored run (30-day retention); window_days beyond that sees only 30 days."""
    from grc.models import DbHealthRun
    now = now or datetime.utcnow()
    start = now - timedelta(days=slo.window_days or 30)
    runs = (db.query(DbHealthRun).filter(DbHealthRun.connection_id == slo.connection_id,
                                         DbHealthRun.tenant_id == slo.tenant_id,
                                         DbHealthRun.started_at >= start, DbHealthRun.started_at <= now)
            .order_by(DbHealthRun.started_at).all())
    samples = [(r.started_at, _good(slo, r)) for r in runs]
    total, good = len(samples), sum(1 for _, g in samples if g)
    budget = 1 - slo.target_pct / 100.0
    days: Dict[str, List[int]] = {}
    for t, g in samples:
        d = days.setdefault(t.date().isoformat(), [0, 0])
        d[0] += g
        d[1] += 1
    points = [{"t": k, "good": g, "total": n, "achieved_pct": round(100.0 * g / n, 3)} for k, (g, n) in days.items()]
    out: Dict[str, Any] = {"id": slo.id, "name": slo.name, "kind": slo.kind, "target_pct": slo.target_pct,
                           "window_days": slo.window_days, "good": good, "total": total, "points": points}
    if not total:
        return {**out, "status": "n_a", "achieved_pct": None, "budget_remaining_pct": None,
                "burn_rate": {"1h": None, "6h": None, "3d": None}, "note": "no runs in the window yet"}
    bad_ratio = (total - good) / total
    burn = {"1h": _burn(samples, now - timedelta(hours=1), budget), "6h": _burn(samples, now - timedelta(hours=6), budget),
            "3d": _burn(samples, now - timedelta(days=3), budget)}
    remaining = round(100.0 * (1 - bad_ratio / budget), 3)
    b1, b6, b3 = (burn[k] or 0 for k in ("1h", "6h", "3d"))
    if (b1 >= FAST_BURN and b6 >= SLOW_BURN) or remaining <= 0:
        status = "crit"
    elif b6 >= SLOW_BURN or (b3 >= BUDGET_BURN and b6 >= BUDGET_BURN):
        status = "warn"
    else:
        status = "ok"
    return {**out, "status": status, "achieved_pct": round(100.0 * good / total, 4),
            "budget_remaining_pct": remaining, "burn_rate": burn}
