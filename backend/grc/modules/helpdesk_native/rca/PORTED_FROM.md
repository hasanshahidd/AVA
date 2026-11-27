# Ported from Avacom

Source: the `avacomm` repository (AVACOMM, "Copyright (c) 2026 Avacom. All rights reserved."), commit **e53a30d**.
Each copied file starts with a one-line header naming its source path, commit and copyright. The source
repository's LICENSE says the code is proprietary and needs a written licence from Avacom. The owner instructed
the copy; the licence position is theirs to confirm.

Scope (owner's lock): only the RCA AI. No other Avacom module (alert grouping, topologies, providers, workflows,
rules engine, Teams bot, actions) is copied: where the RCA imports one, a thin CAIVA adapter in `compat/` stands in.

## Copied (verbatim, imports rewritten)

| Avacom | CAIVA | Lines |
| --- | --- | --- |
| `avacom/rca/` (incl. `fault_map/`) | `rca/` | 9,138 |
| `avacom/incident_report/` | `incident_report/` | 1,719 |
| `avacom/memory/` | `memory/` | 1,637 |
| `avacom/ai/` (client, egress, settings) | `ai/` | 653 |
| 11 test files under `avacom/tests/` (rca, memory, ai egress) | `backend/tests/test_helpdesk_rca_avacom_*.py` | |

Code changes inside the copied files are limited to data access (about 50 lines over 17 files):
ticket ids instead of UUIDs, the two `OPEN_STATUSES` names, the platform OpenAI client in `ai/client.py`
(`server_configured`, `for_tenant`), `fix_runner.without_sign_in()` is always False (CAIVA always signs in),
the ticket's first response and resolution read as status changes (`facts._activity`, `episodes._times`),
the ticket's actions taken added to the incident report timeline (`facts.build_facts`), thread pools that
carry the tenant binding (`compat.threads`).

## Adapters (new CAIVA code)

| File | Stands in for |
| --- | --- |
| `grc/models/_71_helpdesk_rca_models.py` | Avacom's RCA tables (`grc_hd_rca_*`), plus RCA approval columns |
| `compat/db.py` | `avacom.api.core.db`: per-tenant sessions, SQLModel `exec`, tenant config, `add_audit` (+ `hd_audit`) |
| `compat/models.py` | Avacom's models: a ticket read as an `Incident`, the CMDB as the service topology |
| `compat/alerts.py` | `AlertDto`: the Problem / major incident and its linked / child incidents as alerts |
| `compat/evidence.py`, `compat/collector.py` | `base_evidence_provider`, `evidence_bl`: CAIVA's sources asked at once |
| `sources.py` | the evidence providers: tickets (notes, activity, replies, work logs, symptom/workaround/resolution), changes, the asset change journal, SIEM/EDR connector syncs |
| `compat/grouping.py` | `alert_grouping` (dimensions read straight from the ticket's CI and service) |
| `compat/topology.py` | `topologies.blast_radius` (one hop over the CMDB) |
| `compat/providers.py`, `secrets.py`, `tasks.py`, `config.py`, `consts.py`, `sql.py`, `threads.py`, `ai_utils.py` | provider registry (none installed), secret manager (no per-tenant AI key), background runner, settings, model name, SQLModel names |
| `service.py`, `router.py` | tenant binding + switches + ticket hooks; the Help Desk API |

## Not ported, and why

- RCA delivery to Teams/Slack/Jira/ServiceNow (`rca/delivery.py` is copied but has no route in CAIVA, so no
  endpoint or UI): it sends through Avacom's providers.
- SSH fix execution: CAIVA has no SSH provider, so every fix step has no runner and is done by a person
  after approval (the plan, approvals, four-eyes and audit trail all work).
- Re-analysis as an incident grows (`rca/reanalysis.py`): it is driven by Avacom's alert-grouping events; copied,
  not triggered.
- Per-tenant AI service settings (Settings → AI with its own key): CAIVA uses the platform AI configuration.
- Embeddings: off by default as in Avacom; with them off, similarity is Avacom's term-based method
  (`memory/similarity.py`), which needs no vector database.
