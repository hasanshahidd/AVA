"""Gap 8: the organisation's own rules apply to the customer AI gateway (apps calling /ai-gateway/v1) as well as to
CAIVA's own AI calls (test_ai_gateway_pk_data.py). Same fixtures as test_ai_gateway_customer.py."""
import pytest

from grc.ai_gateway import own_rules
from test_ai_gateway_customer import env, rows, sdk, set_rule, setup_gateway  # noqa: F401 - env is a fixture


def _rules(env, *rules):
    set_rule(env, "own_rules", rules=own_rules.validate_rules(list(rules)))


def test_own_hide_rule_reaches_the_provider_hidden(env):
    _rules(env, {"name": "Code name", "kind": "keyword", "pattern": "Project Bluefin", "action": "redact"})
    k = setup_gateway(env)
    sdk(env, k["key"]).chat.completions.create(model="chat-default", messages=[
        {"role": "user", "content": "Summarise the quarterly plan for project Bluefin"}])
    body = env["seen"][0].content.decode()
    assert "Bluefin" not in body and "<HIDDEN>" in body
    (row,) = rows(env)
    assert any(h["stage"] == "prompt" and h["guardrail"] == "own_rules" and h["action"] == "redacted"
               for h in row.guardrail_hits)


def test_own_stop_rule_blocks_before_any_network(env):
    _rules(env, {"name": "Account numbers", "kind": "regex", "pattern": r"\bACC-\d{8}\b", "action": "block"})
    k = setup_gateway(env)
    with pytest.raises(Exception) as exc:
        sdk(env, k["key"]).chat.completions.create(model="chat-default", messages=[
            {"role": "user", "content": "Why was ACC-12345678 frozen?"}])
    assert exc.value.status_code == 400 and exc.value.body["code"] == "guardrail_blocked"
    assert "Your own block rules" in exc.value.body["message"] and env["seen"] == []
    (row,) = rows(env)
    assert row.outcome == "blocked" and any(h["guardrail"] == "own_rules" for h in row.guardrail_hits)
