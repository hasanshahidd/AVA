# AI guardrails → AI-governance controls

Which CAIVA guardrail gives evidence for which control in three AI-governance frameworks. Control IDs are the
`ref_id`s of the framework libraries in **CISO Assistant** (intuitem, `backend/library/libraries/`):

| Framework | CISO Assistant library | Library URN |
|---|---|---|
| EU Artificial Intelligence Act | `ai-act.yaml` | `urn:intuitem:risk:library:ai-act` |
| NIST AI Risk Management Framework 1.0 | `nist-ai-rmf-1.0.yaml` | (NIST AI RMF 1.0) |
| ISO/IEC 42001:2023 | `iso42001-2023.yaml` | `urn:intuitem:risk:library:iso42001-2023` |

**Licence note.** CISO Assistant Community is AGPL-3.0 (files outside its `enterprise/` folder). Nothing was copied
from it: this page lists **control IDs only** so the mapping can be loaded into CISO Assistant (or any GRC tool)
by ID. The requirement texts belong to the EU, NIST and ISO; read them in the official documents or in CISO
Assistant itself. All IDs below were checked to exist in those library files (30 Nov 2026).

EU AI Act IDs are `article.paragraph` (e.g. `14.4` = Article 14(4)). A bank's use of CAIVA's AI features is
mostly a **deployer** use; the provider-side articles are listed where the guardrail directly supports them.

| # | Guardrail | EU AI Act | NIST AI RMF 1.0 | ISO/IEC 42001:2023 | Evidence in CAIVA |
|---|---|---|---|---|---|
| 1 | Hide personal data | 10.5 | MEASURE 2.10 | A.7.2, A.7.4, A.7.5 | Settings row; records with `pii` hits and hidden-item counts |
| 2 | Hide passwords and keys | 15.5 | MEASURE 2.7 | A.6.2.6 | Records with `secrets` hits |
| 3 | Stop prompt attacks | 15.4, 15.5 | MEASURE 2.7, MANAGE 2.4 | A.6.2.6 | Records with `injection` blocks; Test a prompt |
| 4 | Stay on security topics | 13.3, 26.5 | MAP 3.5 | A.9.4 | Records with `topic` warnings (ComplyChat scope) |
| 5 | Check facts against CAIVA data | 15.1 | MEASURE 2.5 | A.6.2.4 | Records with `fact_check` hits; confidence = Low |
| 6 | Check the answer's shape | 15.1 | MEASURE 2.5 | A.6.2.4 | Records with `format` hits |
| 7 | Stop leaks in answers | 15.5 | MEASURE 2.7, MEASURE 2.10 | A.6.2.6, A.7.5 | Records with `leak` hits |
| 8 | Label how sure the answer is | 13.1, 13.3, 50.2 | MEASURE 2.8 | A.8.2 | `confidence` on every record; `gateway.last_result()` |
| 9 | AI only suggests | 14.1, 14.4, 26.5 | GOVERN 1.4, MANAGE 2.3 | A.9.2, A.9.3 | Policy records (stage `policy`); CTEM matches stay *proposed* |
| 10 | A person approves changes | 14.1, 14.4, 14.4.d | GOVERN 1.4, MANAGE 2.3 | A.9.2 | Accept/Reject on CTEM proposals; policy records |
| 11 | Allowed AI tools only | 9.2, 15.4 | GOVERN 1.4, MANAGE 2.4 | A.9.4 | Tool removals/blocks in records; `tool_allowlist` setting |
| 12 | Record every AI call and keep within limits | 12.1, 12.2, 26.6, 72.1 | GOVERN 1.5, MANAGE 4.1 | A.6.2.8 | `grc_ai_guardrail_events`, Activity page, limits; every settings change in the audit trail |

Programme-level controls the guardrail **settings** support (one place, per-tenant, versioned in the audit trail,
locked defaults for banks): NIST AI RMF GOVERN 1.1-1.7 and GOVERN 6.1; ISO/IEC 42001 clauses 8.1-8.4
(operational planning and control, AI risk assessment / treatment, impact assessment) and A.5.2; EU AI Act 9.2
(risk-management measures) and 26.5 (deployer monitoring).

## Load into CISO Assistant

In CISO Assistant, create an *Applied control* per guardrail (name = the guardrail label), link it to the
requirement nodes above by `ref_id` in the three libraries, and attach as evidence an export of the Activity page
(page → Download → Excel / PDF) and the guardrail settings screenshot. No CISO Assistant code or content needs to
be bundled with CAIVA.
