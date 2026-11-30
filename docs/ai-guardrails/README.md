# AI guardrails (CAIVA AI gateway)

Runtime safety around **CAIVA's own AI features** (asset classification, exploitability, CTEM validation,
fix guidance, ComplyChat, report text, ...). Not pentest checks, not scanning of targets.

- Code: `backend/grc/ai_gateway/` · Admin pages: **Administration → AI Guardrails** (`/admin/ai-guardrails`,
  `/admin/ai-guardrails/activity`) · Tests: `backend/tests/test_ai_gateway.py`
- Plain-language guide for bank administrators: [ADMIN-GUIDE.md](ADMIN-GUIDE.md) · Control mapping:
  [CONTROL-MAPPING.md](CONTROL-MAPPING.md) · Pentest call sites still to adopt: [PENTEST-ADOPTION.md](PENTEST-ADOPTION.md)

## 1. How every AI call goes through one gateway

The backend already wrapped `openai.resources.chat.completions.Completions.create` (sync **and** async) once in
`grc/config.py` (the gpt-5 compatibility shim + AI usage ledger). The gateway hooks into that same wrapper:

```
call site -> Completions.create (shim) -> gateway.begin()   input checks: limits, prompt attacks, secrets, personal data, topic, tools
                                       -> OpenAI                (skipped when begin() blocks: nothing leaves the box)
                                       -> gateway.finish()  answer checks: tool calls, shape, leaks, facts, confidence
                                       -> audit row (grc_ai_guardrail_events) + the existing ai_usage_events row
```

So **every** chat-completion call site in the backend (about 50 today: `grep -rn "chat.completions.create" backend/grc`)
is guarded without being edited, and a new call site is covered automatically. A blocked call raises
`grc.ai_gateway.GuardrailBlocked` (a `RuntimeError`); every existing call site already treats an AI error by
falling back (rules, "AI unavailable"), so a block degrades the feature instead of breaking the page.

**Feature name.** Taken from an explicit `usage_scope(feature_key="<key>")` when the caller sets one, otherwise
from the calling file (`catalog.FEATURES`, first match wins):

| Feature key | Shown as | Call sites (relative to `backend/grc/`) |
|---|---|---|
| `asset_classification` | Asset classification (CIA, OS, layout) | `routers/assets_router.py`, `compliance_plugins/services/ai_os_normaliser.py`, `services/asset_layout_ai.py` |
| `asset_import` | Asset import column mapping | `modules/asset_import/` |
| `discovery_explainer` | Discovery explanations | `modules/asset_discovery/` |
| `exploitability` | Exploitability and attack story | `modules/vuln_management/attack/` |
| `remediation` | Fix guidance and report analysis | `modules/vuln_management/` (rest) |
| `ctem_validation` | CTEM validation (control matching) | `services/ai_control_mapping.py`, `services/ai_control_proposals.py`, `compliance_plugins/services/ai_mapping_suggester.py`, `ai_benchmark_router.py` |
| `complychat` | ComplyChat assistant | `modules/chatbot/` |
| `advisories` | Advisory reading | `modules/advisories/` |
| `reports` | Report and summary text | `audit_ai_summary.py`, `routers/dashboard_router.py`, `routers/audit_plan_router.py`, `modules/report_scheduler/` |
| `workflows` | Workflow assistant | `modules/workflow_engine/` |
| `grc_drafting` | GRC drafting | `routers/nca_*`, `is_projects_router.py`, `policy_exception_router.py`, `ai_risk_assessment_router.py`, `services/agenda_parser.py` |
| `helpdesk` | Help Desk assistant | `modules/helpdesk_native/` |
| `other` | Other AI use | anything else (e.g. `scripts/`) |

**Add a feature:** append a `(key, label, path fragments)` tuple to `FEATURES` in `catalog.py` and the same
key/label to `FEATURE_LABELS` in `grc-frontend/src/lib/interactive/aiGuardrails.ts`. Or, in the code, wrap the
call in `with ai_usage.usage_scope(feature_key="<key>"):`. Nothing else changes.

**Not routed (by design or scope):** `modules/pentest/` is passed through untouched (another team owns it, see
PENTEST-ADOPTION.md); `embeddings.create` in `modules/chatbot/qdrant_service.py` (vector search of stored
documents, recorded by the usage ledger only); the Anthropic fallback in `routers/ai_risk_assessment_router.py`
(not an OpenAI call); streamed answers get the input checks, the answer checks are skipped and the record says so.

## 2. The 12 guardrails

Each has **On/Off**, a **mode** and a **scope** (all AI features, or a chosen list). Modes:
**Block** = stop the call (input) or discard the answer (output) · **Hide** (`redact`) = replace the found parts
and go on · **Warn** = go on, record a warning · **Log only** = go on, record silently.

| # | Group | Guardrail (key) | Default | Modes | Locked for banks | Powered by |
|---|---|---|---|---|---|---|
| 1 | Input | Hide personal data (`pii`) | On · Hide · all | B/H/W/L | yes | Presidio + spaCy `en_core_web_sm` (names, e-mail, phone, card, IBAN, SSN, Pakistani CNIC; optional IPs + internal host names) |
| 2 | Input | Hide passwords and keys (`secrets`) | On · Hide · all | B/H/W/L | yes | Presidio pattern recognizers declared in the NeMo rail config (API keys, JWT/bearer, private keys, connection strings, `password=`/SNMP community) |
| 3 | Input | Stop prompt attacks (`injection`) | On · Block · all | B/W/L | yes | NeMo Guardrails regex input rail (`detect_regex_pattern`); optional NeMo `self check input` (LLM, off) |
| 4 | Input | Stay on security topics (`topic`) | On · Warn · ComplyChat | B/W/L | no | Word list in the NeMo config `custom_data` |
| 5 | Output | Check facts against CAIVA data (`fact_check`) | On · Warn · all | B/W/L | yes | DB lookup: CVE IDs vs `Vulnerability.cve_id`, IPv4 vs `ITAsset.ip_address` (or present in the question) |
| 6 | Output | Check the answer's shape (`format`) | On · Warn · all | B/W/L | no | `json` + `jsonschema` when the call asked for JSON; empty answers |
| 7 | Output | Stop leaks in answers (`leak`) | On · Hide · all | B/H/W/L | no | Presidio (secrets + personal data not given to the model) + 80-character echo of CAIVA's own instructions |
| 8 | Output | Label how sure the answer is (`confidence`) | On · Log · all | W/L | no | Gateway: High / Medium / Low from checks 3-7 and the finish reason; `gateway.last_result()` |
| 9 | Action | AI only suggests (`suggest_only`) | On · Block · all | B/W/L | yes | OPA policy `rego/caiva_ai.rego` |
| 10 | Action | A person approves changes (`human_approval`) | On · Block · all | B/W/L | yes | OPA policy |
| 11 | Action | Allowed AI tools only (`tool_allowlist`) | On · Block · all | B/W/L | no | OPA policy; default list `search_findings, get_finding, get_asset, list_controls` |
| 12 | Control | Record every AI call and keep within limits (`audit`) | On · Block · all | B/W/L | yes | Gateway audit table + limits (calls/day, tokens/month, USD/month; no limit by default) |

**Locked for banks** (1, 2, 3, 5, 9, 10, 12): only a user with the **Administrator** role can change them;
`admin:settings:edit` is enough for the others; `admin:organization:view` can read. CAIVA is sold to banks, so
**every tenant** gets these locks; only the operator can lift them for a tenant, with
`AI_GUARDRAILS_UNLOCKED_TENANTS=<slug>,<slug>` in `backend/.env` (a tenant admin cannot).

**Where 9 and 10 act today.** The one place an AI result was applied without a person: the CTEM control-matching
confidence gate (`services/ai_control_proposals.py::_meets_gate`, auto-link at or above
`AI_AUTOLINK_MIN_CONFIDENCE`). It now asks the policy (`authorize_change("ctem_validation")`); with the defaults
every AI match waits as *proposed* until someone accepts it, and the refusal is recorded (stage `policy`). Every
other AI feature already returns suggestions that a user applies. New code that wants the AI to change data must
call `grc.ai_gateway.authorize_change(feature, approved_by=...)` first.

**Tools (11).** When a call offers `tools=`, a tool not on the list is removed from the offer (recorded as
hidden); if the model still asks for a tool not on the list, the answer is blocked.

**Failing closed.** If a check itself crashes while a hiding/blocking input or leak guardrail is on, the call is
stopped; otherwise the crash is recorded and the call goes ahead.

**No extra paid calls by default.** Only the opt-in "Also ask the AI to double-check" (guardrail 3) calls the
model; it runs through the normal client with `feature_key="guardrail_self_check"`, so it shows in AI usage.

## 3. Settings storage

`Tenant.settings["ai_guardrails"]` (the same per-tenant store as `risk_telemetry`), shape in `settings.py`.
A stored value that no longer validates falls back to the defaults. The gateway caches a tenant's settings for
30 s and clears the cache on save. Every save / reset writes a rich audit-trail row with before/after.

## 4. Audit table and activity

`grc_ai_guardrail_events` (tenant DB, `ai_gateway/models.py`): when, user, feature, call site, endpoint, model,
decision (`allowed|warned|redacted|blocked`), stage (`call|test|policy`), status, guardrails that acted, each hit
(`guardrail, mode, action, detail, count`), number of hidden items, confidence, tokens, estimated cost (from
`AI_USAGE_PRICE_CATALOG_JSON`, as the usage ledger), latency. **No prompt or answer text is stored.**

New table: `Base.metadata.create_all` creates it at tenant-engine init (registered in `grc/models/__init__.py`)
and the gateway also runs `CREATE TABLE IF NOT EXISTS` (checkfirst) on first write, so a running prod box needs
**no manual DDL**.

API (all under `/admin/ai-guardrails`): `GET /settings` · `PUT /settings {settings}` · `POST /settings/reset` ·
`POST /test {text, output?, feature, settings?}` (no model call; recorded as feature `guardrail_test`) ·
`GET /events?days=90` (newest first, cap 5,000). The activity page and its drill-downs count these same rows
with one matcher (`applyLocal` over `GUARD_FACETS`), entity `aiCalls`.

## 5. Open-source projects used

| Project | Version | Licence | What is used | What is not used |
|---|---|---|---|---|
| Microsoft Presidio (`presidio-analyzer`, `presidio-anonymizer`) | 2.2.362 / 2.2.357 | MIT | `AnalyzerEngine` on spaCy `en_core_web_sm` 3.7.1 (MIT), `PatternRecognizer.from_dict` for our recognizers, `AnonymizerEngine` replace operator | the default `en_core_web_lg` (~560 MB) |
| NVIDIA NeMo Guardrails (`nemoguardrails`) | 0.24.1 | Apache-2.0 | `RailsConfig.from_path(ai_gateway/rails)` = the one rail config (regex input rail patterns, sensitive-data entities + recognizers, `custom_data`, `self_check_input` prompt); NeMo's own `detect_regex_pattern` action runs the prompt-attack check | `LLMRails` runtime / Colang dialog engine (it would add LLM calls per message), NeMo's `detect_sensitive_data` action (hard-codes `en_core_web_lg`), jailbreak perplexity heuristics (need torch + GPT-2), embeddings / knowledge base (fastembed + onnxruntime are installed as dependencies but never loaded) |
| Open Policy Agent (Rego) via `regopy` | 1.5.2 (Microsoft rego-cpp) | MIT | in-process evaluation of `ai_gateway/rego/caiva_ai.rego` | - |
| CISO Assistant (intuitem) | community `main` | AGPL-3.0 | **control IDs only** (EU AI Act, NIST AI RMF 1.0, ISO/IEC 42001:2023 libraries) in CONTROL-MAPPING.md | no text or YAML copied |

Install footprint: about 160 MB in the venv (onnxruntime + onnx ≈ 90 MB of that, pulled by NeMo). Versions were
resolved with every existing pin as a constraint: **no existing package was upgraded or downgraded**. The latest
NeMo (0.25.0) needs newer aiohttp/protobuf, so 0.24.1 is pinned. If a library is missing (an image built before
these lines were added to `requirements.txt`), the gateway reads the same `rails/config.yml` with PyYAML and runs
the same patterns with `re` (no name detection), the policy runs as the Python copy of the Rego, and the
Settings page says which path is live. `tests/test_ai_gateway.py` checks the Rego and Python policies agree.

## 6. Optional OPA sidecar

In-process `regopy` is the default. To use a real OPA server instead (e.g. a central policy bundle):

```bash
docker run -d --name caiva-opa -p 127.0.0.1:8181:8181 -v $PWD/backend/grc/ai_gateway/rego:/policy:ro \
  openpolicyagent/opa:latest run --server --addr 0.0.0.0:8181 /policy
# backend/.env
AI_GUARDRAILS_OPA_URL=http://127.0.0.1:8181
```

The gateway POSTs `{"input": ...}` to `/v1/data/caiva/ai/decision` (2 s timeout). If the sidecar is down it falls
back to `regopy`, then to the Python policy - an action is never let through unchecked.

## 7. Operations

- Warm-up: `grc/main.py` loads Presidio + NeMo in a background thread at import (~30 s cold on Windows/OneDrive);
  the first AI call waits for it if it arrives sooner.
- Tests: `cd backend && SESSION_SECRET=x python -m pytest tests/test_ai_gateway.py -q` (no network: the OpenAI SDK
  runs against an `httpx.MockTransport`).
- Rail patterns, PII entities and topic words: edit `ai_gateway/rails/config.yml` (NeMo format), restart.
