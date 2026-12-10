"""Install-wide product switches, read once from the environment at import.

CAIVA_AI_GOVERNANCE: the AI Governance area (AI inventory/overview, LLM evaluations, customer AI gateway, AI
observability, AI model connections). Unset -> on. off/0/false/no -> its routes, beat jobs and AI discovery are
not loaded and the frontend hides it. CAIVA's own AI (provider, guardrails, usage, RCA, pentest) is unaffected.
"""
import os

AI_GOVERNANCE_ENABLED = os.getenv("CAIVA_AI_GOVERNANCE", "").strip().lower() not in ("off", "0", "false", "no")


def public_features() -> dict:
    """What the frontend may know (no secrets)."""
    return {"ai_governance": AI_GOVERNANCE_ENABLED}
