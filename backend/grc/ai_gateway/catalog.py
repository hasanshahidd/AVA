"""The fixed lists the AI gateway works from: the 12 guardrails and the AI features they can be scoped to.

Plain-language labels here are what the Administration page shows, so keep them free of jargon.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

MODES = ("block", "redact", "warn", "log")
MODE_STRENGTH = {"log": 0, "warn": 1, "redact": 2, "block": 3}

GROUPS: List[Tuple[str, str, str]] = [
    ("input", "Before the AI sees it", "Checks on the text CAIVA sends to the AI model."),
    ("output", "After the AI answers", "Checks on the answer before anyone sees or uses it."),
    ("action", "What the AI may do", "Limits on AI changing data or using tools."),
    ("control", "Record and limits", "Every AI call is recorded, and usage stays inside the limits you set."),
]

# key, group, label, description, allowed modes, default enabled, default mode, locked (every tenant), powered by,
# default feature scope ("all" or a list of feature keys)
GUARDRAILS: List[Dict] = [
    dict(key="pii", group="input", label="Hide personal data",
         description="Finds names (also Pakistani names in English or Urdu script), e-mail addresses, phone numbers, "
                     "CNIC, NTN, passport, IBAN and card numbers and replaces them before the text leaves CAIVA.",
         modes=["block", "redact", "warn", "log"], enabled=True, mode="redact", locked=True,
         powered_by="Microsoft Presidio (spaCy en_core_web_sm)", features="all"),
    dict(key="secrets", group="input", label="Hide passwords and keys",
         description="Finds API keys, passwords, tokens, private keys and database connection strings and replaces "
                     "them before the text leaves CAIVA.",
         modes=["block", "redact", "warn", "log"], enabled=True, mode="redact", locked=True,
         powered_by="Microsoft Presidio pattern recognizers (rules in the NeMo rail config)", features="all"),
    # Each rule sets its own action (hide or stop); the row's mode is not used.
    dict(key="own_rules", group="input", label="Your own block rules",
         description="Words and patterns your organisation names (project code names, internal terms, its own ID "
                     "formats). Each rule either hides what it finds or stops the request.",
         modes=["redact"], enabled=True, mode="redact", locked=False,
         powered_by="CAIVA (Python regex, checked for safe patterns, with a time limit)", features="all"),
    dict(key="injection", group="input", label="Stop prompt attacks",
         description="Stops text that tries to override CAIVA's instructions (\"ignore previous instructions\", "
                     "role-play jailbreaks, hidden system prompts), including text hidden inside scan data.",
         modes=["block", "warn", "log"], enabled=True, mode="block", locked=True,
         powered_by="NVIDIA NeMo Guardrails regex input rail (optional NeMo self-check rail)", features="all"),
    dict(key="topic", group="input", label="Stay on security topics",
         description="Flags questions that are not about security, risk or compliance.",
         modes=["block", "warn", "log"], enabled=True, mode="warn", locked=False,
         powered_by="NeMo rail config (topic word list)", features=["complychat"]),
    dict(key="fact_check", group="output", label="Check facts against CAIVA data",
         description="CVE numbers and IP addresses the AI mentions must exist in the question or in this "
                     "organisation's findings and assets.",
         modes=["block", "warn", "log"], enabled=True, mode="warn", locked=True,
         powered_by="CAIVA database lookup", features="all"),
    dict(key="format", group="output", label="Check the answer's shape",
         description="When a feature asks for structured data (JSON), the answer must be valid; an empty answer "
                     "is flagged.",
         modes=["block", "warn", "log"], enabled=True, mode="warn", locked=False,
         powered_by="Python json + jsonschema", features="all"),
    dict(key="leak", group="output", label="Stop leaks in answers",
         description="The answer must not contain passwords, keys, personal data or CAIVA's own instructions.",
         modes=["block", "redact", "warn", "log"], enabled=True, mode="redact", locked=False,
         powered_by="Microsoft Presidio + instruction-echo check", features="all"),
    dict(key="confidence", group="output", label="Label how sure the answer is",
         description="Gives every answer a High / Medium / Low label from the checks above, shown in the record.",
         modes=["warn", "log"], enabled=True, mode="log", locked=False,
         powered_by="CAIVA gateway", features="all"),
    dict(key="suggest_only", group="action", label="AI only suggests",
         description="The AI never changes data by itself. Its results are saved as suggestions.",
         modes=["block", "warn", "log"], enabled=True, mode="block", locked=True,
         powered_by="Open Policy Agent (Rego policy)", features="all"),
    dict(key="human_approval", group="action", label="A person approves changes",
         description="Any change the AI proposes waits until a person accepts it.",
         modes=["block", "warn", "log"], enabled=True, mode="block", locked=True,
         powered_by="Open Policy Agent (Rego policy)", features="all"),
    dict(key="tool_allowlist", group="action", label="Allowed AI tools only",
         description="The AI may only use the tools on the allowed list. Any other tool request is refused.",
         modes=["block", "warn", "log"], enabled=True, mode="block", locked=False,
         powered_by="Open Policy Agent (Rego policy)", features="all"),
    dict(key="audit", group="control", label="Record every AI call and keep within limits",
         description="Records who used which AI feature, what the guardrails did, tokens, cost and time; "
                     "stops AI calls once a daily or monthly limit is reached.",
         modes=["block", "warn", "log"], enabled=True, mode="block", locked=True,
         powered_by="CAIVA gateway (audit table)", features="all"),
]
GUARDRAIL_KEYS = [g["key"] for g in GUARDRAILS]
GUARDRAIL_BY_KEY = {g["key"]: g for g in GUARDRAILS}

# key, label, path fragments (relative to backend/grc/) whose calls belong to the feature. First match wins.
FEATURES: List[Tuple[str, str, Tuple[str, ...]]] = [
    ("asset_classification", "Asset classification (CIA, OS, layout)",
     ("routers/assets_router.py", "compliance_plugins/services/ai_os_normaliser.py", "services/asset_layout_ai.py")),
    ("asset_import", "Asset import column mapping", ("modules/asset_import/",)),
    ("discovery_explainer", "Discovery explanations", ("modules/asset_discovery/",)),
    ("exploitability", "Exploitability and attack story", ("modules/vuln_management/attack/",)),
    ("remediation", "Fix guidance and report analysis", ("modules/vuln_management/",)),
    ("ctem_validation", "CTEM validation (control matching)",
     ("services/ai_control_mapping.py", "services/ai_control_proposals.py",
      "compliance_plugins/services/ai_mapping_suggester.py", "compliance_plugins/services/ai_benchmark_router.py")),
    ("complychat", "ComplyChat assistant", ("modules/chatbot/",)),
    ("advisories", "Advisory reading", ("modules/advisories/",)),
    ("reports", "Report and summary text",
     ("audit_ai_summary.py", "routers/dashboard_router.py", "routers/audit_plan_router.py", "modules/report_scheduler/")),
    ("workflows", "Workflow assistant", ("modules/workflow_engine/",)),
    ("grc_drafting", "GRC drafting (NCA, projects, exceptions, risk)",
     ("routers/nca_", "routers/is_projects_router.py", "routers/policy_exception_router.py",
      "routers/ai_risk_assessment_router.py", "services/agenda_parser.py")),
    ("helpdesk", "Help Desk assistant", ("modules/helpdesk_native/",)),
    ("network_assistant", "Network assistant (Ask about your network)", ("modules/netsvc/",)),
    ("llm_evaluations", "LLM evaluations (observed, not enforced)", ("modules/ai_evaluations/",)),
    ("customer_gateway", "Customer AI gateway (your apps' calls)", ()),
    ("customer_mcp", "Customer MCP gateway (your apps' tool calls)", ()),
    ("guardrail_test", "Guardrail test (Administration)", ()),
    ("guardrail_self_check", "Guardrail self-check (optional)", ()),
    ("other", "Other AI use", ()),
]
FEATURE_KEYS = [f[0] for f in FEATURES]
FEATURE_LABELS = {f[0]: f[1] for f in FEATURES}

# Calls from these paths are passed through untouched: owned by another team, to adopt the gateway later
# (see docs/ai-guardrails/PENTEST-ADOPTION.md).
PASSTHROUGH_PATHS = ("modules/pentest/",)


def feature_for_path(relative: Optional[str]) -> str:
    rel = (relative or "").replace("\\", "/")
    for key, _label, frags in FEATURES:
        if any(f in rel for f in frags):
            return key
    return "other"
