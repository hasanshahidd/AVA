"""Browser protection: the tenant's policy (tenant.settings["data_protection_browser"]), the extension's keys and the
policy the extension downloads.

A key is ``cdp_<tenant slug>.<43 random url-safe characters>``, the AI Observability key model with its own prefix: the
slug finds the tenant database, only the sha256 of the whole key is stored, the key is shown once. The extension sends
it as ``Authorization: Bearer <key>``. Browser protection is OFF until an administrator turns it on.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import secrets
from typing import Any, Dict, List, Optional

from grc.modules.ai_observability import keys as OK

from .detect import BROWSER_KINDS

SETTINGS_KEY = "data_protection_browser"
KEY_PREFIX = "cdp_"
_KEY_RE = re.compile(r"^cdp_([a-z0-9][a-z0-9_-]{0,39})\.([A-Za-z0-9_-]{40,64})$")
# a host name: a public domain, an IPv4 address, localhost or a single-label intranet name; never a path, scheme or space
_HOST_RE = re.compile(r"^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$")
ACTIONS = ("off", "warn", "block")
MAX_SITES = 200
MESSAGE_MAX = 300
REFRESH_MINUTES = 15
DEFAULT_RULES = {"secret": "block", "card": "block", "cnic": "block", "iban": "block",
                 "ntn": "warn", "passport": "warn", "ssn": "warn", "email": "off"}


def defaults() -> Dict[str, Any]:
    return {"enabled": False, "rules": dict(DEFAULT_RULES), "allow_send_anyway": True, "mask_option": True,
            "message": "", "sites": "all_ai", "extra_sites": [], "skip_sites": []}


def host(v: Any) -> Optional[str]:
    """The host name in its stored form (lower case, no leading / trailing dot, IPv6 without brackets), or None."""
    if not isinstance(v, str):
        return None
    h = v.strip().lower().strip(".")
    if _HOST_RE.match(h):
        return h
    try:
        return str(ipaddress.IPv6Address(h.strip("[]")))
    except ValueError:
        return None


def _domains(v: Any) -> List[str]:
    if not isinstance(v, list):
        return []
    return list(dict.fromkeys(h for h in (host(d) for d in v) if h))[:MAX_SITES]


def skipped(site: str, skip: List[str]) -> bool:
    """A skipped site also skips its subdomains (skip microsoft.com: copilot.microsoft.com is skipped too)."""
    return any(site == s or site.endswith("." + s) for s in skip)


def version_of(value: Any) -> str:
    """A short hash of saved settings: a page sends it back so a save over someone else's change is refused."""
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()[:12]


def policy_of(tenant: Any) -> Dict[str, Any]:
    """The stored policy over the defaults; a damaged value falls back to its default."""
    raw = ((getattr(tenant, "settings", None) or {}) if tenant is not None else {}).get(SETTINGS_KEY)
    raw = raw if isinstance(raw, dict) else {}
    out = defaults()
    rules = raw.get("rules") if isinstance(raw.get("rules"), dict) else {}
    out["rules"] = {k: rules[k] if rules.get(k) in ACTIONS else v for k, v in DEFAULT_RULES.items()}
    for k in ("enabled", "allow_send_anyway", "mask_option"):
        if isinstance(raw.get(k), bool):
            out[k] = raw[k]
    if isinstance(raw.get("message"), str):
        out["message"] = raw["message"][:MESSAGE_MAX]
    if raw.get("sites") in ("all_ai", "listed"):
        out["sites"] = raw["sites"]
    out["extra_sites"], out["skip_sites"] = _domains(raw.get("extra_sites")), _domains(raw.get("skip_sites"))
    return out


def save_policy(tenant: Any, value: Dict[str, Any]) -> Dict[str, Any]:
    """Store a validated policy (the router's model already checked the types) and return it as read back."""
    clean = {**value, "rules": {k: value["rules"][k] for k in BROWSER_KINDS},
             "extra_sites": _domains(value.get("extra_sites")), "skip_sites": _domains(value.get("skip_sites")),
             "message": (value.get("message") or "").strip()[:MESSAGE_MAX]}
    tenant.settings = {**(tenant.settings or {}), SETTINGS_KEY: clean}    # a new dict: JSON columns track reassignment
    return policy_of(tenant)


def ai_domains() -> List[str]:
    """Every AI tool's web domains from the one AI website list (ai_inventory/ai_websites.json)."""
    from grc.modules.ai_inventory import websites
    return sorted({d.lower() for s in websites.sites() for d in (s.get("domains") or [])})


def extension_policy(tenant: Any) -> Dict[str, Any]:
    """What the extension downloads: the policy, the site list it guards and a version that changes with either."""
    p = policy_of(tenant)
    base = ai_domains() if p["sites"] == "all_ai" else []
    sites = [d for d in dict.fromkeys(base + p["extra_sites"]) if not skipped(d, p["skip_sites"])]
    out = {"enabled": p["enabled"], "rules": p["rules"], "allow_send_anyway": p["allow_send_anyway"],
           "mask_option": p["mask_option"], "message": p["message"], "sites": sites,
           "skip_sites": p["skip_sites"], "refresh_minutes": REFRESH_MINUTES}
    out["version"] = version_of(out)
    return out


# ─── keys ────────────────────────────────────────────────────────────────────

def new_key(slug: str) -> str:
    return f"{KEY_PREFIX}{slug}.{secrets.token_urlsafe(32)}"


def presented(authorization: Optional[str]) -> Optional[str]:
    """The key in an ``Authorization: Bearer`` header, else None."""
    scheme, _, value = (authorization or "").strip().partition(" ")
    value = value.strip()
    return value if scheme.lower() == "bearer" and _KEY_RE.match(value) else None


def slug_of(raw: str) -> str:
    return _KEY_RE.match(raw).group(1)
