"""Admin-ticked connector fields as Risk Posture factors (the telemetry config's `custom_factors`).

A connector field with no built-in rule (asset_fields.py `score`) can still count: the tenant admin ticks
it and gives it a rule and a weight. Stored per category, keyed by the field's factor key:

    categories.<cat>.custom_factors = {"<provider>__<field>": {"enabled", "weight", "rule", "provider", "field"}}

Rules by field type (each gives risk 0 or 1; no rule yet = "set a rule", never counted):
    bool          {"when": true|false}
    enum / text   {"values": [...], "mode": "in"|"not_in"}   case-insensitive; or {"empty": true}
    number        {"above": x} | {"below": x}
    date          {"older_than_days": n} | {"past": true}
    list          {"empty": true}
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple

MAX_CUSTOM_FACTORS = 500   # per tenant, across categories (the registry has ~1,100 template fields in all)
MAX_VALUES = 50
MAX_VALUE_LEN = 200
MAX_DAYS = 3650
CUSTOM_PREFIX = "custom:"
RULES = {"bool": {"when"}, "enum": {"values", "empty"}, "text": {"values", "empty"},
         "number": {"above", "below"}, "date": {"older_than_days", "past"}, "list": {"empty"}}
EMPTY = (None, "", [], {})


def _num(v: Any, lo: float, hi: float, what: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
        raise ValueError(f"{what} must be a number")
    if not (lo <= float(v) <= hi):
        raise ValueError(f"{what} must be between {lo:g} and {hi:g}")
    return float(v)


def _flag(v: Any, what: str) -> bool:
    if not isinstance(v, bool):
        raise ValueError(f"{what} must be true or false")
    return v


def template_field(fk: str) -> Optional[Tuple[Any, Any]]:
    """(provider meta, AssetField) for a "<provider>__<field>" key, or None when not in the registry."""
    from grc.modules.connectors.registry import list_providers
    for p in list_providers():
        if p.internal or not fk.startswith(p.provider + "__"):
            continue
        key = fk[len(p.provider) + 2:]
        f = next((x for x in p.asset_fields if x.key == key), None)
        if f is not None:
            return p, f
    return None


def field_def(provider: str, key: str):
    from grc.modules.connectors.registry import get_provider_meta
    meta = get_provider_meta(provider)
    f = next((x for x in meta.asset_fields if x.key == key), None) if meta else None
    return meta, f


def validate_rule(ftype: str, rule: Any, what: str) -> Dict[str, Any]:
    allowed = RULES.get(ftype, set())
    if not isinstance(rule, dict):
        raise ValueError(f"{what} must be an object")
    kinds = [k for k in rule if k != "mode"]
    if len(kinds) != 1 or kinds[0] not in allowed:
        raise ValueError(f"{what}: a {ftype} field takes exactly one of {', '.join(sorted(allowed)) or 'no rule'}")
    k, v = kinds[0], rule[kinds[0]]
    if "mode" in rule and k != "values":
        raise ValueError(f"{what}.mode only goes with values")
    if k == "when":
        return {"when": _flag(v, f"{what}.when")}
    if k == "values":
        if not isinstance(v, list) or len(v) > MAX_VALUES \
                or not all(isinstance(x, (str, int, float)) and not isinstance(x, bool) for x in v):
            raise ValueError(f"{what}.values must be a list of at most {MAX_VALUES} values")
        mode = rule.get("mode", "in")
        if mode not in ("in", "not_in"):
            raise ValueError(f"{what}.mode must be 'in' or 'not_in'")
        return {"values": [str(x).strip()[:MAX_VALUE_LEN] for x in v], "mode": mode}
    if k in ("empty", "past"):
        if v is not True:
            raise ValueError(f"{what}.{k} must be true")
        return {k: True}
    if k == "older_than_days":
        return {k: int(_num(v, 1, MAX_DAYS, f"{what}.{k}"))}
    return {k: _num(v, -1e15, 1e15, f"{what}.{k}")}   # above / below


def validate_custom(ck: str, raw: Any) -> Dict[str, Dict[str, Any]]:
    """One category's custom_factors, checked against the connector field registry (admin input)."""
    if not isinstance(raw, dict):
        raise ValueError(f"{ck}.custom_factors must be an object")
    out: Dict[str, Dict[str, Any]] = {}
    for fk, v in raw.items():
        what = f"{ck}.custom_factors.{fk}"
        hit = template_field(str(fk))
        if not hit:
            raise ValueError(f"unknown connector field '{what}'")
        meta, f = hit
        if meta.category != ck:
            raise ValueError(f"'{fk}' belongs to the '{meta.category}' category, not '{ck}'")
        if not isinstance(v, dict):
            raise ValueError(f"'{what}' must be an object")
        entry = {"provider": meta.provider, "field": f.key, "enabled": True, "weight": 20.0, "rule": None}
        for xk, xv in v.items():
            if xk == "enabled":
                entry["enabled"] = _flag(xv, f"{what}.enabled")
            elif xk == "weight":
                entry["weight"] = _num(xv, 0, 100, f"{what}.weight")
            elif xk == "rule":
                entry["rule"] = None if xv is None else validate_rule(f.type, xv, f"{what}.rule")
            elif xk in ("provider", "field"):
                if xv != entry[xk]:
                    raise ValueError(f"{what}.{xk} does not match the key")
            else:
                raise ValueError(f"unknown key '{what}.{xk}'")
        out[str(fk)] = entry
    return out


def _date(value: Any) -> Optional[datetime]:
    try:
        d = datetime.fromisoformat(str(value).replace("Z", "+00:00")[:32])
    except ValueError:
        return None
    return d.replace(tzinfo=None) if d.tzinfo is None else d.astimezone(timezone.utc).replace(tzinfo=None)


def rule_score(rule: Optional[Dict[str, Any]], value: Any, now: datetime) -> Optional[float]:
    """1 = risky, 0 = not, None = not measured (no rule, no value, or a value the rule cannot read)."""
    if not rule:
        return None
    if rule.get("empty"):
        return 1.0 if value in EMPTY else 0.0
    if value in EMPTY:
        return None
    if "when" in rule:
        s = str(value).strip().lower()
        b = True if s in ("true", "yes", "1") else False if s in ("false", "no", "0") else None
        return None if b is None else float(b == rule["when"])
    if "values" in rule:
        hit = str(value).strip().lower() in {x.lower() for x in rule["values"]}
        return float(hit == (rule.get("mode", "in") == "in"))
    if "above" in rule or "below" in rule:
        try:
            v = float(str(value).strip().rstrip("%"))
        except ValueError:
            return None
        return float(v > rule["above"]) if "above" in rule else float(v < rule["below"])
    d = _date(value)
    if d is None:
        return None
    if rule.get("past"):
        return float(d < now)
    return float(d < now - timedelta(days=int(rule["older_than_days"])))


def rule_words(rule: Optional[Dict[str, Any]]) -> str:
    if not rule:
        return "set a rule"
    if "when" in rule:
        return f"risky when {'Yes' if rule['when'] else 'No'}"
    if rule.get("empty"):
        return "risky when empty"
    if "values" in rule:
        vals = ", ".join(rule["values"]) or "(none)"
        return f"risky unless one of: {vals}" if rule.get("mode") == "not_in" else f"risky when one of: {vals}"
    if "above" in rule:
        return f"risky above {rule['above']:g}"
    if "below" in rule:
        return f"risky below {rule['below']:g}"
    if rule.get("past"):
        return "risky when the date has passed"
    return f"risky when older than {rule['older_than_days']} days"


def custom_factor_defs(ccfg: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """A category's custom factors as catalog-shaped field factors (kind "field" + the admin's `rule`)."""
    out: Dict[str, Dict[str, Any]] = {}
    for fk, e in (ccfg.get("custom_factors") or {}).items():
        meta, f = field_def(e["provider"], e["field"])
        if f is None:
            continue
        words = rule_words(e["rule"])
        out[CUSTOM_PREFIX + fk] = {
            "label": f"{meta.label}: {f.label} — {words}", "weight": float(e["weight"]), "kind": "field",
            "provider": meta.provider, "field": f, "rule_def": e["rule"], "points": words,
            "source": f"asset.platform_properties.connector_{meta.provider}.data.{f.key}"}
    return out
