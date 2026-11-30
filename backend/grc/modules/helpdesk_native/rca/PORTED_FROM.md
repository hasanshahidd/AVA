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
| `compat/providers.py` | provider registry: the tenant's connected Teams / Slack / Jira Service Management / ServiceNow connectors as Avacom's teams / slack / jira / servicenow providers (`ConnectorChannel.notify` sends what `rca/delivery.render` built through the connector's client); no SSH or MSN provider |
| `compat/secrets.py`, `tasks.py`, `config.py`, `consts.py`, `sql.py`, `threads.py`, `ai_utils.py` | secret manager (no per-tenant AI key), background runner, settings, model name, SQLModel names |
| `service.py`, `router.py` | tenant binding + switches + ticket hooks; the Help Desk API |

## Not ported, and why

- SSH fix execution: CAIVA has no SSH provider, so every fix step has no runner and is done by a person
  after approval (the plan, approvals, four-eyes and audit trail all work).
- Avacom's route administration (named routes, email routes, automatic routes by severity): in CAIVA each connected
  connector is a route of its own (`router._route_for`), sent to by hand from the RCA card.
- Per-tenant AI service settings (Settings → AI with its own key): CAIVA uses the platform AI configuration.
- Embeddings: off by default as in Avacom; with them off, similarity is Avacom's term-based method
  (`memory/similarity.py`), which needs no vector database.

## Wired in later (night-c)

- RCA delivery: `POST/GET /helpdesk/tickets/{name}/rca/deliveries` over `rca/delivery.py` and `compat/providers.py`;
  changes in the copied code: the link back is the CAIVA ticket (`HELPDESK_PORTAL_URL` + `/helpdesk/tickets/{id}`,
  `delivery.incident_link`) and the channel texts say CAIVA, not Avacom (`delivery_format.py`).
- Re-analysis: the ticket events `major_incident_child_linked`, `problem_incident_linked` and a reply or note on a
  Problem call `reanalysis.request` (`service._reanalyse`); the Help Desk 5-minute beat calls `start_due`
  (`service.start_due_reanalyses`). Changes in `reanalysis.py`: `load` reads the tenant switch
  `rca_reanalyse_auto` (default off) as `enabled`; `_runner_mode` is False and `wake_at` does nothing (the beat
  replaces the process timer, which would carry no tenant database).
- Fault map graph: `tickets/[name]/_rca_faultgraph.tsx` ports Avacom's fault-map.tsx, nodes.tsx and edges.tsx on
  React Flow, with the three-column layout by hand instead of dagre (not a CAIVA dependency); the hover tracing,
  legend fading and side panel's metric sparkline are left out.
- Memory admin: `helpdesk/admin/memory/page.tsx` ports Avacom's memory page (episodes and playbooks); episode
  editing and restoring, playbook drafting/editing and its settings tab have no CAIVA endpoint and are left out (the
  memory's switches are in Settings → AI root cause analysis).
