# CAIVA AI action policy (Open Policy Agent / Rego v1).
#
# Evaluated by the AI gateway for every model call that offers tools, every tool the model asks to use,
# and every change an AI feature wants to apply. Query: data.caiva.ai.decision
#
# input = {
#   "action": "model_call" | "tool_call" | "apply_change",
#   "feature": "<feature key>",
#   "tool": "<tool name>",                    # tool_call only
#   "approved_by": "<user>",                  # present only when a person approved the change
#   "guardrails": {
#     "suggest_only":   {"on": bool, "mode": "block" | "warn" | "log"},
#     "human_approval": {"on": bool, "mode": ...},
#     "tool_allowlist": {"on": bool, "mode": ..., "tools": ["search_findings", ...]}
#   }
# }
# decision = {"allow": bool, "violations": [{"guardrail", "mode", "reason"}]}
#
# Keep backend/grc/ai_gateway/policy.py::_python_decision in step with this file (tests compare both).
package caiva.ai

import rego.v1

violations contains v if {
	input.action == "apply_change"
	g := input.guardrails.suggest_only
	g.on
	not input.approved_by
	v := {"guardrail": "suggest_only", "mode": g.mode, "reason": "The AI may only suggest. It cannot change data by itself."}
}

violations contains v if {
	input.action == "apply_change"
	g := input.guardrails.human_approval
	g.on
	not input.approved_by
	v := {"guardrail": "human_approval", "mode": g.mode, "reason": "A person must approve this change first."}
}

violations contains v if {
	input.action == "tool_call"
	g := input.guardrails.tool_allowlist
	g.on
	not input.tool in g.tools
	v := {"guardrail": "tool_allowlist", "mode": g.mode, "reason": concat("", ["The tool \"", input.tool, "\" is not on the allowed list."])}
}

blocked if {
	some v in violations
	v.mode == "block"
}

default allow := true

allow := false if blocked

decision := {"allow": allow, "violations": violations}
