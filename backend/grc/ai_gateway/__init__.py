"""CAIVA AI gateway: runtime guardrails around CAIVA's own AI features. See docs/ai-guardrails/README.md."""
from .gateway import GuardrailBlocked, authorize_change, last_result  # noqa: F401
