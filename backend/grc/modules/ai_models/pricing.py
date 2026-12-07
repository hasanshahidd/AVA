"""What a model call cost (plan §8.21): USD per 1M input / output tokens.

PRICES is the providers' public list price, dated per entry (``as_of``); it changes with releases. A tenant
can override any (provider, model) price, including models not listed here (stored in Tenant.settings
["ai_model_prices"], set on the AI model connections page). An unknown model, a self-hosted model and every
Azure OpenAI deployment (regional prices differ) cost ``None`` unless the tenant priced it: a cost is never guessed.

Matching: the exact model id, then the id without a release date (claude-sonnet-4-20250514 -> claude-sonnet-4,
gpt-4o-2024-08-06 -> gpt-4o) unless that dated id is listed itself (gpt-4o-2024-05-13 has its own price).
``above``: (prompt tokens, input, output) for providers that charge more for a long prompt.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, Optional, Tuple

SETTINGS_KEY = "ai_model_prices"
MAX_PRICE = 10_000.0

_P = Dict[str, Any]


def _p(inp: float, out: float, as_of: str, above: Optional[Tuple[int, float, float]] = None) -> _P:
    return {"input": inp, "output": out, "as_of": as_of, **({"above": above} if above else {})}


PRICES: Dict[str, Dict[str, _P]] = {
    "openai": {
        "gpt-4o": _p(2.50, 10.00, "2024-10-01"), "gpt-4o-2024-05-13": _p(5.00, 15.00, "2024-05-13"),
        "gpt-4o-mini": _p(0.15, 0.60, "2024-07-18"),
        "gpt-4.1": _p(2.00, 8.00, "2025-04-14"), "gpt-4.1-mini": _p(0.40, 1.60, "2025-04-14"),
        "gpt-4.1-nano": _p(0.10, 0.40, "2025-04-14"),
        "o3": _p(2.00, 8.00, "2025-06-10"), "o3-mini": _p(1.10, 4.40, "2025-01-31"), "o4-mini": _p(1.10, 4.40, "2025-04-16"),
        "gpt-5": _p(1.25, 10.00, "2025-08-07"), "gpt-5-mini": _p(0.25, 2.00, "2025-08-07"),
        "gpt-5-nano": _p(0.05, 0.40, "2025-08-07"),
    },
    "anthropic": {
        "claude-opus-4-5": _p(5.00, 25.00, "2025-11-24"), "claude-opus-4-1": _p(15.00, 75.00, "2025-08-05"),
        "claude-opus-4": _p(15.00, 75.00, "2025-05-22"),
        "claude-sonnet-4-5": _p(3.00, 15.00, "2025-09-29", (200_000, 6.00, 22.50)),
        "claude-sonnet-4": _p(3.00, 15.00, "2025-05-22", (200_000, 6.00, 22.50)),
        "claude-3-7-sonnet": _p(3.00, 15.00, "2025-02-24"),
        "claude-haiku-4-5": _p(1.00, 5.00, "2025-10-15"), "claude-3-5-haiku": _p(0.80, 4.00, "2024-10-22"),
    },
    "gemini": {
        "gemini-2.5-pro": _p(1.25, 10.00, "2025-06-17", (200_000, 2.50, 15.00)),
        "gemini-2.5-flash": _p(0.30, 2.50, "2025-06-17"), "gemini-2.5-flash-lite": _p(0.10, 0.40, "2025-07-22"),
        "gemini-2.0-flash": _p(0.10, 0.40, "2025-02-05"),
    },
    "mistral": {
        # versioned ids only: the "-latest" aliases move to newer models with other prices
        "mistral-large-2411": _p(2.00, 6.00, "2024-11-18"), "mistral-medium-2505": _p(0.40, 2.00, "2025-05-07"),
        "mistral-small-2503": _p(0.10, 0.30, "2025-03-17"), "codestral-2501": _p(0.30, 0.90, "2025-01-13"),
    },
    "xai": {
        "grok-4-0709": _p(3.00, 15.00, "2025-07-09"), "grok-3": _p(3.00, 15.00, "2025-04-09"),
        "grok-3-mini": _p(0.30, 0.50, "2025-04-09"),
    },
}

_DATED = re.compile(r"-(\d{4}-\d{2}-\d{2}|\d{8})$")


def override_key(provider: str, model: str) -> str:
    return f"{provider}:{model}"


def price(provider: str, model: Optional[str], overrides: Optional[Dict[str, _P]] = None) -> Optional[_P]:
    """The price of a model (with "source": "tenant" | "list"), or None when it is not known."""
    if not model:
        return None
    hit = (overrides or {}).get(override_key(provider, model))
    if hit:
        return {**hit, "source": "tenant"}
    table = PRICES.get(provider, {})
    found = table.get(model) or table.get(_DATED.sub("", model))
    return {**found, "source": "list"} if found else None


def cost_usd(provider: str, model: Optional[str], usage: Optional[Dict[str, Optional[int]]],
             overrides: Optional[Dict[str, _P]] = None, raw_model: Optional[str] = None) -> Optional[float]:
    """USD for one call, or None when the price or the token counts are not known. ``raw_model``: the model the
    service said answered (priced first; Azure answers with the real model behind a deployment)."""
    u = usage or {}
    if u.get("input") is None or u.get("output") is None:
        return None
    p = (price(provider, raw_model, overrides) if raw_model else None) or price(provider, model, overrides)
    if p is None:
        return None
    inp, out = p["input"], p["output"]
    above = p.get("above")
    if above and u["input"] > above[0]:
        inp, out = above[1], above[2]
    return round((u["input"] * inp + u["output"] * out) / 1_000_000, 8)


# ─── tenant overrides ────────────────────────────────────────────────────────

def tenant_overrides(db, tenant_id: Optional[int]) -> Dict[str, _P]:
    from grc.models import Tenant
    t = db.query(Tenant).filter(Tenant.id == tenant_id).first() if tenant_id is not None else None
    stored = ((t.settings or {}) if t else {}).get(SETTINGS_KEY)
    return dict(stored) if isinstance(stored, dict) else {}


def set_override(db, tenant_id: int, provider: str, model: str, inp: Optional[float], out: Optional[float],
                 changed_by: Optional[str]) -> Dict[str, _P]:
    """Set (both prices given) or remove (both None) a tenant price. Never commits. Raises ValueError."""
    from grc.models import Tenant
    model = (model or "").strip()
    if not model or len(model) > 200:
        raise ValueError("Enter the model name.")
    t = db.query(Tenant).filter(Tenant.id == tenant_id).first()
    if t is None:
        raise ValueError("No tenant")
    prices = tenant_overrides(db, tenant_id)
    if inp is None and out is None:
        prices.pop(override_key(provider, model), None)
    else:
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= MAX_PRICE for v in (inp, out)):
            raise ValueError(f"Prices are USD per 1M tokens, from 0 to {MAX_PRICE:,.0f}.")
        prices[override_key(provider, model)] = {"input": float(inp), "output": float(out),
                                                 "as_of": datetime.utcnow().date().isoformat(), "updated_by": changed_by}
    t.settings = {**(t.settings or {}), SETTINGS_KEY: prices}   # a new dict: JSON columns track reassignment
    return prices
