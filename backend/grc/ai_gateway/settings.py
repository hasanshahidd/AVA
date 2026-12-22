"""Per-tenant guardrail settings, stored in ``Tenant.settings['ai_guardrails']`` (the same per-tenant store
``risk_telemetry`` uses). A stored value that no longer validates falls back to the defaults.

Shape (every key optional when saving; missing keys take the default):
    {"guardrails": {"<key>": {"enabled": bool, "mode": "block|redact|warn|log", "features": "all" | [keys],
                              # extras: pii.include_network, injection.llm_self_check, tool_allowlist.tools,
                              #         audit.limits {daily_calls, monthly_tokens, monthly_cost_usd},
                              #         own_rules.rules [{name, kind: keyword|regex, pattern, action: redact|block}]
                              }}}
"""
from __future__ import annotations

import copy
import os
import re
from typing import Any, Dict, Optional

from .catalog import FEATURE_KEYS, GUARDRAIL_BY_KEY, GUARDRAILS
from .own_rules import validate_rules

SETTINGS_KEY = "ai_guardrails"
_TOOL_NAME = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")
DEFAULT_TOOLS = ["search_findings", "get_finding", "get_asset", "list_controls",   # read-only lookups
                 # network assistant (grc/modules/netsvc/assistant.py): read-only network lookups
                 "list_active_alarms", "device_status", "top_talkers", "path_trace", "service_availability", "find_device"]
LIMIT_KEYS = ("daily_calls", "monthly_tokens", "monthly_cost_usd")


def is_bank_tenant(tenant: Any) -> bool:
    """CAIVA is sold to banks, so every tenant gets the bank locks. Only the operator can lift them, per tenant
    slug, with AI_GUARDRAILS_UNLOCKED_TENANTS=slug1,slug2 (a tenant admin cannot)."""
    unlocked = {s.strip() for s in os.environ.get("AI_GUARDRAILS_UNLOCKED_TENANTS", "").split(",") if s.strip()}
    return getattr(tenant, "slug", None) not in unlocked


def default_settings() -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for g in GUARDRAILS:
        row: Dict[str, Any] = {"enabled": g["enabled"], "mode": g["mode"],
                               "features": "all" if g["features"] == "all" else list(g["features"])}
        if g["key"] == "pii":
            row["include_network"] = False
        elif g["key"] == "injection":
            row["llm_self_check"] = False      # opt-in: it costs one extra AI call per checked request
        elif g["key"] == "tool_allowlist":
            row["tools"] = list(DEFAULT_TOOLS)
        elif g["key"] == "audit":
            row["limits"] = {k: None for k in LIMIT_KEYS}
        elif g["key"] == "own_rules":
            row["rules"] = []
        out[g["key"]] = row
    return {"guardrails": out}


def _limit(name: str, v: Any) -> Optional[float]:
    if v in (None, ""):
        return None
    try:
        n = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"limit '{name}' must be a number or empty")
    if n < 0 or n > 1e12:
        raise ValueError(f"limit '{name}' is out of range")
    return n if name == "monthly_cost_usd" else int(n)


def validate(raw: Any) -> Dict[str, Any]:
    """Defaults overlaid with ``raw``. Unknown keys, modes or features raise ValueError."""
    out = default_settings()
    if raw in (None, {}):
        return out
    if not isinstance(raw, dict):
        raise ValueError("settings must be an object")
    unknown = set(raw) - {"guardrails"}
    if unknown:
        raise ValueError(f"unknown key '{sorted(unknown)[0]}'")
    rows = raw.get("guardrails") or {}
    if not isinstance(rows, dict):
        raise ValueError("'guardrails' must be an object")
    for key, row in rows.items():
        if key not in GUARDRAIL_BY_KEY:
            raise ValueError(f"unknown guardrail '{key}'")
        if not isinstance(row, dict):
            raise ValueError(f"guardrail '{key}' must be an object")
        g, cur = GUARDRAIL_BY_KEY[key], out["guardrails"][key]
        for field, v in row.items():
            if field == "enabled":
                cur["enabled"] = bool(v)
            elif field == "mode":
                if v not in g["modes"]:
                    raise ValueError(f"'{key}' cannot use mode '{v}'")
                cur["mode"] = v
            elif field == "features":
                if v == "all":
                    cur["features"] = "all"
                elif isinstance(v, list) and all(f in FEATURE_KEYS for f in v):
                    cur["features"] = sorted(set(v))
                else:
                    raise ValueError(f"'{key}' has an unknown feature in its scope")
            elif field in ("include_network", "llm_self_check") and field in cur:
                cur[field] = bool(v)
            elif field == "tools" and "tools" in cur:
                if not isinstance(v, list) or not all(isinstance(t, str) and _TOOL_NAME.match(t) for t in v) or len(v) > 100:
                    raise ValueError("tool names may use letters, digits and _ . : - (up to 100 tools)")
                cur["tools"] = sorted(set(v))
            elif field == "rules" and "rules" in cur:
                cur["rules"] = validate_rules(v)
            elif field == "limits" and "limits" in cur:
                if not isinstance(v, dict) or set(v) - set(LIMIT_KEYS):
                    raise ValueError(f"limits accept only {', '.join(LIMIT_KEYS)}")
                cur["limits"] = {k: _limit(k, v.get(k)) for k in LIMIT_KEYS}
            else:
                raise ValueError(f"unknown field '{key}.{field}'")
    return out


def locked_keys(is_bank: bool) -> list:
    return [g["key"] for g in GUARDRAILS if g["locked"]] if is_bank else []


def check_locked_change(current: Dict[str, Any], proposed: Dict[str, Any], *, is_bank: bool, is_admin: bool) -> None:
    """A locked guardrail (every tenant unless the operator lifted the locks) may only be changed by an Administrator. Raises PermissionError."""
    if is_admin:
        return
    for key in locked_keys(is_bank):
        if current["guardrails"][key] != proposed["guardrails"][key]:
            label = GUARDRAIL_BY_KEY[key]["label"]
            raise PermissionError(f"'{label}' is locked on. Only an Administrator can change it.")


def stored(tenant: Any) -> Optional[Dict[str, Any]]:
    return ((getattr(tenant, "settings", None) or {}) if tenant is not None else {}).get(SETTINGS_KEY)


def resolve(tenant: Any) -> Dict[str, Any]:
    try:
        return validate(stored(tenant))
    except ValueError:
        return default_settings()


def applies(settings: Dict[str, Any], key: str, feature: str) -> Optional[Dict[str, Any]]:
    """The guardrail's row when it is on for this feature, else None."""
    row = settings["guardrails"].get(key) or {}
    if not row.get("enabled"):
        return None
    scope = row.get("features", "all")
    return row if scope == "all" or feature in scope else None


def clone(settings: Dict[str, Any]) -> Dict[str, Any]:
    return copy.deepcopy(settings)
