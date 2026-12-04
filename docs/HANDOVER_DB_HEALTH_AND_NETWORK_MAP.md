# Handover: DB & Device Health + Inventory Network Map

This handover is for a developer, or their Claude Code session, who will review, merge or continue the work. It lists what was built, every file that changed, how the pieces connect, how to run and test them, and what is still open.

## 1. Where the code is

| Item | Value |
|---|---|
| Repo | CAIVA (`grc` FastAPI backend + `grc-frontend` Next.js) |
| Branch | `feature/asset-intelligence` (local only, **never pushed**; push to `origin` is disabled on this machine) |
| Range for this feature | `4207a78d^..658d22fb` (16 commits, 27 Nov to 1 Dec 2026) |
| Earlier commits on the branch | `ef4a9663` to `8eb611c9` are a different feature (asset intelligence: software search, connectors, unified risk). They are not covered here. |
| Base | `origin/main` is ~923 commits ahead of this branch. A dry-run merge gives conflicts in 26 files. Almost all are in unrelated areas: connectors, vuln_management, helpdesk, dashboards, `lib/api.ts`, `celery_app.py`, `models/__init__.py`. **Not merged yet.** |

To see the full diff:

```
git log --oneline 4207a78d^..658d22fb
git diff --stat 4207a78d^ 658d22fb
```

## 2. What the feature does (big picture)

### A. DB & Device Health (`/db-health`, sidebar: IT Asset → DB & Device Health)

1. **Scheduled, read-only health checks.** They run on the database / device logins already saved in CAIVA as `IntegrationConnection`. Supported engines:
   - databases: PostgreSQL, SQL Server, MySQL/MariaDB, Oracle (thin mode), MongoDB, Redis, ProxySQL;
   - network devices: SNMP v2c/v3;
   - opt-in targets: website/port/agent endpoints, Linux/Windows hosts, Kubernetes.
2. **What each run stores.** Each run stores per-check results (`ok/warn/crit/error/n_a`, value, thresholds, detail) as JSON and links the run to the inventory asset by host/IP.
3. **Persistent problems become findings.** A critical check that stays failing becomes a finding (`Vulnerability` + asset link), which feeds unified risk.
4. **Performance tab (default).** Laid out like DBA Dash:
   - server picker;
   - CPU/memory/sessions/TPS/latency charts with drill-down;
   - "Running now" (active sessions, blockers, idle-in-transaction);
   - top queries by time / I/O;
   - query plans drawn as a tree, with plan comparison.
5. **Other tabs:**
   - **Fleet overview:** all servers at a glance.
   - **Databases and devices:** list, plus a drawer per server.
   - **Alerts:** history.
   - **Alert rules.**
   - **Custom views.**
6. **Extras:**
   - Ops: templates, bulk import, SLOs, remediation actions (cancel a query), alerts via the existing channels and workflow triggers.
   - Reporting: Excel report, a Grafana JSON datasource and an MCP endpoint.
   - Asset page: a health card.
   - Home dashboard: a health lens.

### B. Inventory Network Map (IT Asset Inventory → Menu → "Network map", URL `/assets?tab=network`)

1. **Source data.** It draws the whole IT asset inventory as a network diagram (servers, PCs, firewalls, routers, switches, printers, cameras…).
2. **Classification.** Each asset gets a kind from the discovery fingerprint, `platform_kind`, OS, vendor and name rules.
3. **Links carry evidence:**

   | Evidence | Source | Drawn as |
   |---|---|---|
   | **measured** | SNMP LLDP/CDP/FDB, from discovery observations (`raw.snmp_topology`) or DB-health SNMP runs (`neighbors` check). Carries ports and link-down. | solid line |
   | **declared** | `AssetRelationship` `connects_to`. `hosts` / `runs_on` are shown as VMs. | dash-dot line |
   | **inferred** | Same /24 (IPv4) or /64 (IPv6) subnet → the subnet's switch, else router, else firewall, else a `.1`/`.254` host, else a virtual subnet node. | dashed line, can be hidden |

4. **Layout.** Top-down: Internet → firewall/router → core → distribution → access switches. The servers/PCs behind each switch are grouped into one box, which keeps the map readable at hundreds of assets.
5. **On the page:**
   - KPIs and a "Where are the problems?" list;
   - search, problems-only filter, zoom/pan/fit, SVG download;
   - a list of "assets not on the map" with the reason for each.
6. **Click behaviour.** Clicking a device opens its asset page `/assets/{id}`. The Internet and virtual subnets have no asset, so clicking them opens the side panel instead.
7. **Edge cases covered:**
   - Hidden from the map: retired/decommissioned assets, application/data/third-party assets, and other tenants' assets (tenant isolation).
   - Assets with no IP and no link are listed rather than drawn.
   - Addressing:
     - public vs. private addresses use RFC1918 rules, so TEST-NET/CGNAT count as outside;
     - a multi-homed firewall can be the gateway for several subnets;
     - a subnet without a gateway is placed behind the nearest perimeter device;
     - IPv6 is supported.
   - Above 2500 nodes, only healthy hosts are dropped; network gear always stays.
   - Empty and error states are handled.

## 3. Backend changes (`backend/`)

### Wiring
| File | Change |
|---|---|
| `grc/main.py` | Includes the routers `db_health.router`, `router_data`, `router_ops`, `router_perf` and `network_map.router`. |
| `grc/celery_app.py` | Beat entry `db-health-run-due` every 5 min (queue `parsing`). |
| `grc/tasks/connectors.py` | Task `db_health.run_due`. Each login's own cron (default hourly) decides if it is due. |
| `grc/db.py` | `create_all_batched()`: DDL in autocommit. The fresh-tenant `create_all` of ~460 tables failed with "out of shared memory" (max_locks_per_transaction). |
| `grc/models/__init__.py` | Imports the new models. |
| `requirements.txt` | Adds `pymssql==2.4.6`, `PyMySQL==1.2.4`, `oracledb==26.2.0`, `pymongo==4.20.2`. |

### Models (new tables, one Postgres DB per tenant, created by `create_all`; there are **no Alembic migrations**)
| File | Tables |
|---|---|
| `grc/models/_65_db_health_models.py` | `grc_db_health_runs` (`DbHealthRun`: results JSON, `asset_id`, status) |
| `grc/models/_66_db_health_data_models.py` | `grc_db_health_metrics`, `grc_db_health_query_stats`, `grc_db_health_plans` |
| `grc/models/_67_db_health_ops_models.py` | `grc_db_health_templates`, `grc_db_health_slos` |
| `grc/models/_68_db_health_perf_models.py` | `grc_db_health_perf`, `grc_db_health_perf_ext`, `grc_db_health_alerts`, `grc_db_health_views`, `grc_db_health_query_io` |

Per-connection settings (enabled, cron, thresholds, alerts) live in `IntegrationConnection.provider_config["db_health"]`. No table is used for them.

### Module `grc/modules/db_health/`
| File | Purpose |
|---|---|
| `service.py` | `run_connection()` runner, settings merge, latest-run queries, asset linking, DB-health `network_map` (nodes with `issue`) |
| `engine.py` | Engine registry: integration type → check module |
| `postgres_checks.py`, `mssql_checks.py`, `mysql_checks.py`, `oracle_checks.py`, `mongodb_checks.py`, `redis_checks.py`, `proxysql_checks.py` | Read-only checks per engine. One function per check, which fails alone and never fails the whole run. Includes `running()` for "Running now". |
| `snmp_checks.py` | SNMP device health: availability, interfaces down/errors, LLDP/CDP neighbours |
| `os_checks.py`, `hostmetrics.py`, `k8s_checks.py`, `endpoint_checks.py` | Linux/Windows host, Kubernetes, and website/port/agent checks (opt-in) |
| `findings.py` | Persistent critical checks → `Vulnerability` findings and unified-risk rescore |
| `alerts.py`, `perfalerts.py` | Alert rules and history, routed through the existing notification channels |
| `metrics.py`, `perf.py` | Calculated metrics; performance sampling (CPU, memory, sessions, TPS, latency, cache hit) |
| `explain.py` | Query plans → tree, plan compare, deadlock parsing |
| `investigate.py` | "Investigate" helper on a run |
| `actions.py` | Remediation actions, e.g. cancel a query (needs execute permission) |
| `ops.py` | Templates, bulk import, SLOs |
| `report.py` | Excel report (`/db-health/report.xlsx`) |
| `mcp_server.py` | MCP endpoint for AI assistants |
| `netguard.py` | Blocks endpoint checks to internal or metadata addresses (SSRF guard) |
| `router.py` | `/db-health`: connections, run, runs, trend, settings, endpoints, plan, investigate, actions |
| `router_data.py` | Metrics, queries, plans, plan compare, Grafana datasource, `/mcp` |
| `router_ops.py` | Templates, import, SLOs |
| `router_perf.py` | Fleet, perf sample, running now, perf series, alert history/rules, views |

Permissions:
- read routes need `assets:asset_inventory:view`;
- write/execute routes (run now, settings, actions, templates…) need `compliance:discover:execute`.

### Module `grc/modules/network_map/`
| File | Purpose |
|---|---|
| `router.py` | `GET /network-map`, with `assets:asset_inventory:view` |
| `service.py` | `build(db, tenant_ids)` → `{nodes, edges, subnets, hosts, unplaced, stats}`. `classify()`, `subnet_of()`, `is_lan()` / `is_outside()`, `_Edges` (the strongest evidence wins, ports accumulate, and down status is sticky), gateway/anchor selection, internet uplinks, size cap. It reuses `asset_discovery/services/snmp_topology.correlate_edges`. |

### Changes to existing modules
| File | Change |
|---|---|
| `asset_discovery/services/platform_collectors/snmp.py` | SNMPv3, plus LLDP/CDP/interface collection |
| `asset_discovery/services/platform_collectors/postgres.py` | Small fixes |
| `compliance_plugins/services/credentials.py` | Credential handling for the new engines |
| `routers/connect_wizard_router.py` | Connect wizard accepts the new DB/SNMP types |
| `workflows/templates_library.py`, `workflows/triggers.py` | DB-health workflow trigger and template |

### Tests (`backend/tests/`)
- `test_db_health*.py`: 11 files covering engines, data, ops, perf, plans, actions and features.
- `test_network_map.py`: classification and subnets; gateways, evidence and edge cases; size cap.
- `pg_scratch.py`: scratch Postgres DB helper. It needs a reachable Postgres; set `POSTGRES_ADMIN_URL` if it is not `postgres:postgres@localhost:5432`.

Run the tests:

```
cd backend
python -m pytest -q tests/test_network_map.py tests/test_db_health_features.py
python -m pytest -q tests -k "db_health or network_map"
```

## 4. Frontend changes (`grc-frontend/src/`)

| File | Change |
|---|---|
| `app/(dashboard)/db-health/page.tsx` | Page shell and tabs: `?tab=perf\|fleet\|list\|alerts\|rules\|views`, plus `?server=<id>` |
| `db-health/_perftab.tsx`, `_perf.tsx` | Performance tab, charts, Running now, number formatting (no "-0") |
| `db-health/_fleet.tsx`, `_analytics.tsx`, `_alerts.tsx`, `_custom.tsx`, `_ops.tsx` | Fleet overview, query analytics/plans, alert history and rules, custom views, ops |
| `db-health/_views.tsx` | Server list and drawer, plan viewer, deadlock view, endpoint form, remediation actions |
| `db-health/_shared.tsx` | Shared helpers (status palette, `daysLeft()`, etc.) |
| `lib/dbHealthApi.ts` | API client and types for `/db-health/*` |
| `app/(dashboard)/assets/_network/NetworkMap.tsx` | **Inventory** network map panel: layout engine `layoutTree`, groups, toolbar, side panel; clicking a node calls `router.push('/assets/{id}')` |
| `lib/networkMapApi.ts` | Types and client for `GET /network-map` |
| `app/(dashboard)/assets/page.tsx` | Adds a `network` view to the inventory page's Menu (`?tab=network`) |
| `app/(dashboard)/assets/[id]/_db-health-card.tsx`, `[id]/page.tsx` | Health card on the asset page |
| `app/(dashboard)/dashboard/_components/HealthLens.tsx`, `dashboard/page.tsx` | Health lens on the home dashboard |
| `app/(dashboard)/admin/integrations/connect/page.tsx`, `components/integrations/SqlDbForm.tsx` | Add-login forms for the new engines and SNMP v3 |
| `components/layout/Sidebar.tsx` | "DB & Device Health" item under IT Asset |
| `components/RouteGuard.tsx` | Permission for the `/db-health` prefix |

Notes:
- There is one network map, in IT Asset Inventory. The DB & Device Health tab for it was removed, and old `/db-health?tab=map` links redirect to `/assets?tab=network`. SNMP runs still feed it with measured links, and `db_health.service._map_issue` gives each device its issue text.
- Type check: `node node_modules/typescript/bin/tsc --noEmit -p .`. The errors in `AssetCveSidebar.tsx`, `pentest/*` and `vulnerabilities/*` were already there and are unrelated.
- Do not spread `Map`/`Set` iterators. The TS target needs `Array.from(...)`.

## 5. Docs already in the repo

- `docs/DATABASE_HEALTH_PLAN.md`: design, phases, reused pieces, gap list.
- `docs/DB_HEALTH_WALKTHROUGH.md`: step-by-step demo using PostgreSQL. It covers every tab. Its last section, "Where things are in the code (for developers)", is the developer map.
- `docs/sample-health-report.xlsx`: sample Excel report.

## 6. How to try it locally

1. Start the backend (FastAPI) and the frontend (`next dev`) as usual, then sign in to a tenant.
2. Add a read-only DB login, or an SNMP device. Go to IT Asset Discovery → Connections → Add, or Admin → Integrations → Connect. Then open DB & Device Health and press **Run now**.
3. For the inventory map:
   - assets need an IP (from discovery or added by hand);
   - real cabling appears when switches answer SNMP with LLDP/CDP on;
   - without it, links are inferred from subnets.
4. Demo data used during development lives outside the repo (local scratch scripts). It is **not** part of the branch. To make a demo, create a few `ITAsset` rows with IPs in two or three /24 subnets and names like `fw-01`, `core-sw-01`, `access-sw-01`.

## 7. Open items / next steps

- **Merge `origin/main` into this branch.** Resolve the 26 conflicts, then re-run the tests and the type check. Watch `celery_app.py` (keep the `db-health-run-due` beat entry) and `models/__init__.py` (keep the `_65`–`_68` imports).
- **Database schema.** There are no Alembic migrations, because the tables come from `create_all`. If main has moved to migrations, add one for the 11 `grc_db_health_*` tables.
- **Install requirements.** The new Python drivers in `requirements.txt` must be installed in each environment. `oracledb` thin mode needs no Oracle client.
- **Website/endpoint monitors.** They appear in Fleet overview but not in the Performance tab. This was left as is on purpose.
