"""What a model call cost (plan §8.21): USD per 1M input / output tokens.

PRICES is the providers' public list price for standard (not batch, cached, regional or fast-mode) text calls, each
row with the official page it was read from (``source``) and the day it was checked there (``as_of``). A model whose
price that page does not state is not listed: a cost is never guessed. A tenant can price any (provider, model),
including models not listed here (stored in Tenant.settings["ai_model_prices"], set on the AI model connections
page). Self-hosted models, Mistral (its pricing page gives no per-model price) and every Azure OpenAI deployment
(regional prices differ) cost ``None`` unless the tenant priced them.

Matching: the exact model id; for Anthropic also the id without its release date (claude-sonnet-4-20250514 ->
claude-sonnet-4: the docs say the alias resolves to that dated id). Other providers' dated snapshots can cost
something else than the alias (gpt-4o-2024-05-13), so they are not mapped. ``above``: (prompt tokens, input,
output) for a model that charges more, on the whole call, when the prompt is longer than that.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, Optional, Tuple

SETTINGS_KEY = "ai_model_prices"
MAX_PRICE = 10_000.0

_P = Dict[str, Any]


CHECKED = "2026-12-07"
_OPENAI = "https://developers.openai.com/api/docs/pricing"
_ANTHROPIC = "https://platform.claude.com/docs/en/about-claude/pricing"
_GEMINI = "https://aistudio.google.com/docs/pricing"          # the text / image / video input price
_XAI = "https://docs.grok.com/docs/models"
_XAI_LONG = 200_000 - 1    # xAI charges more from 200k prompt tokens; ``above`` means "more than"


def _p(inp: float, out: float, source: str, above: Optional[Tuple[int, float, float]] = None) -> _P:
    return {"input": inp, "output": out, "source": source, "as_of": CHECKED, **({"above": above} if above else {})}


PRICES: Dict[str, Dict[str, _P]] = {
    "openai": {
        "gpt-4o": _p(2.50, 10.00, _OPENAI), "gpt-4o-mini": _p(0.15, 0.60, _OPENAI),
        "gpt-4.1": _p(2.00, 8.00, _OPENAI), "gpt-4.1-mini": _p(0.40, 1.60, _OPENAI), "o3": _p(2.00, 8.00, _OPENAI),
        "gpt-5": _p(1.25, 10.00, _OPENAI), "gpt-5-mini": _p(0.25, 2.00, _OPENAI), "gpt-5-nano": _p(0.05, 0.40, _OPENAI),
        "gpt-5.1": _p(1.25, 10.00, _OPENAI), "gpt-5.2": _p(1.75, 14.00, _OPENAI),
        "gpt-5.4": _p(2.50, 15.00, _OPENAI, (272_000, 5.00, 22.50)),
        "gpt-5.4-mini": _p(0.75, 4.50, _OPENAI), "gpt-5.4-nano": _p(0.20, 1.25, _OPENAI),
        "gpt-5.5": _p(5.00, 30.00, _OPENAI, (272_000, 10.00, 45.00)),
    },
    "anthropic": {
        "claude-fable-5-2": _p(8.00, 40.00, _ANTHROPIC), "claude-opus-5-5": _p(4.00, 20.00, _ANTHROPIC),
        "claude-sonnet-5-5": _p(2.00, 10.00, _ANTHROPIC),
        "claude-haiku-5-5": _p(0.10, 0.50, _ANTHROPIC, (100_000, 0.50, 2.50)),
        "claude-fable-5-1": _p(10.00, 50.00, _ANTHROPIC), "claude-fable-5": _p(10.00, 50.00, _ANTHROPIC),
        "claude-mythos-5-2": _p(8.00, 40.00, _ANTHROPIC), "claude-mythos-5-1": _p(10.00, 50.00, _ANTHROPIC),
        "claude-opus-5": _p(5.00, 25.00, _ANTHROPIC), "claude-opus-4-8": _p(5.00, 25.00, _ANTHROPIC),
        "claude-opus-4-7": _p(5.00, 25.00, _ANTHROPIC), "claude-opus-4-6": _p(5.00, 25.00, _ANTHROPIC),
        "claude-sonnet-5": _p(2.00, 10.00, _ANTHROPIC), "claude-sonnet-4-6": _p(3.00, 15.00, _ANTHROPIC),
        "claude-opus-4-5": _p(5.00, 25.00, _ANTHROPIC), "claude-opus-4-1": _p(15.00, 75.00, _ANTHROPIC),
        "claude-opus-4": _p(15.00, 75.00, _ANTHROPIC), "claude-sonnet-4-5": _p(3.00, 15.00, _ANTHROPIC),
        "claude-sonnet-4": _p(3.00, 15.00, _ANTHROPIC), "claude-haiku-4-5": _p(1.00, 5.00, _ANTHROPIC),
    },
    "gemini": {
        "gemini-4-carbon": _p(4.00, 20.00, _GEMINI), "gemini-4-neon": _p(3.00, 15.00, _GEMINI),
        "gemini-4-hydrogen": _p(1.50, 7.50, _GEMINI),
        "gemini-3.1-pro-preview": _p(2.00, 12.00, _GEMINI, (200_000, 4.00, 18.00)),
        "gemini-3.5-flash-lite": _p(0.30, 2.50, _GEMINI), "gemini-3.1-flash-lite": _p(0.25, 1.50, _GEMINI),
        "gemini-2.5-flash-lite": _p(0.10, 0.40, _GEMINI),
    },
    "xai": {
        "grok-4.7": _p(2.00, 6.00, _XAI, (_XAI_LONG, 4.00, 12.00)),
        "grok-4.6": _p(2.00, 6.00, _XAI, (_XAI_LONG, 4.00, 12.00)),
        "grok-4.5": _p(2.00, 6.00, _XAI, (_XAI_LONG, 4.00, 12.00)),
        "grok-4.3": _p(1.25, 2.50, _XAI, (_XAI_LONG, 2.50, 5.00)),
    },
}

_DATED = re.compile(r"-(\d{4}-\d{2}-\d{2}|\d{8})$")


def override_key(provider: str, model: str) -> str:
    return f"{provider}:{model}"


def price(provider: str, model: Optional[str], overrides: Optional[Dict[str, _P]] = None) -> Optional[_P]:
    """The price of a model (with "set_by": "tenant" | "list"), or None when it is not known."""
    if not model:
        return None
    hit = (overrides or {}).get(override_key(provider, model))
    if hit:
        return {**hit, "set_by": "tenant"}
    table = PRICES.get(provider, {})
    found = table.get(model) or (table.get(_DATED.sub("", model)) if provider == "anthropic" else None)
    return {**found, "set_by": "list"} if found else None


def call_price(provider: str, model: Optional[str], overrides: Optional[Dict[str, _P]] = None,
               raw_model: Optional[str] = None, by_name: bool = False) -> Optional[_P]:
    """The price a call is charged at: the answering model's, else the asked-for model's. ``by_name``: when the
    provider has no price for it (an OpenAI-compatible server, Ollama or Azure serving a known model), the list price
    of a model with that exact id under any provider ("set_by": "list"); used by the customer gateway, which shows
    such a cost as "at list price"."""
    p = (price(provider, raw_model, overrides) if raw_model else None) or price(provider, model, overrides)
    if p is None and by_name:
        p = next((hit for m in (raw_model, model) for prov in PRICES if (hit := price(prov, m))), None)
    return p


def cost_usd(provider: str, model: Optional[str], usage: Optional[Dict[str, Optional[int]]],
             overrides: Optional[Dict[str, _P]] = None, raw_model: Optional[str] = None,
             by_name: bool = False) -> Optional[float]:
    """USD for one call, or None when the price or the token counts are not known. ``raw_model``: the model the
    service said answered (priced first; Azure answers with the real model behind a deployment)."""
    u = usage or {}
    if u.get("input") is None or u.get("output") is None:
        return None
    p = call_price(provider, model, overrides, raw_model, by_name)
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
