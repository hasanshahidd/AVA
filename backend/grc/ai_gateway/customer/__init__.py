"""The customer AI gateway (plan §8.23): an OpenAI-compatible endpoint the tenant's own apps call with a virtual
key, routed to the tenant's AI model connections (grc.modules.ai_models), guarded by the same guardrail engine as
CAIVA's own AI calls (feature key ``customer_gateway``) and logged per request without prompt or answer bodies."""
