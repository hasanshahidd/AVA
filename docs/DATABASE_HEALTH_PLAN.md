# Database Health module: plan

Goal: move CAIVA from "what is installed on this database" to "is this database healthy right now, and
what is going wrong". The ideas come from PerformanceMonitor, DBA Dash, oracle-health-checks, PMM and
Cicada. Only ideas are taken from PMM (AGPL) and Cicada (GPL). Code from the MIT repos may be reused,
but only with credit.

## What we reuse (already in CAIVA)

| Need | Existing piece |
|---|---|
| DB connections and credentials | `IntegrationConnection` (category `database`), `compliance_plugins/services/credentials.py` |
| Read-only per-engine queries | `asset_discovery/services/platform_collectors/{postgres,mssql,mysql,oracle,snmp}.py` and `status.py` sections |
| Schedules | `connectors/schedule.py` (cron) and Celery beat |
| Findings and risk | `Vulnerability` and `VulnerabilityAssetLink`, `unified_risk` FACTORS and `rescore_later` |
| Dashboard and export | `components/dashboard/WidgetExport.tsx` (ExportScope, Card `exportRows`) |

## Phase 1: health checks (core value)

1. **Model** (`models/_65_db_health_models.py`):
   - `DbHealthRun`: id, tenant, connection, asset, engine, status, trigger, started/finished, summary.
   - Each check's result (status ok/warn/crit/error/n_a, value, thresholds, detail) is stored as JSON on the run. No separate results table.
   - Settings (enabled, schedule, thresholds) live in `provider_config["db_health"]`.
   - **Status:** built for Postgres. 10 checks; API under `/db-health`; Celery `db_health.run_due`; runs kept for 30 days.
2. **Check catalogue** (`modules/db_health/checks/{postgres,mssql,mysql,oracle}.py`):
   - One function per check. Each is read-only, returns `(status, value, detail)` and fails per check, never per run.
   - Checks by engine:
     - All engines: up/open, version supported, storage % used, connections vs. max, blocking sessions, long-running queries.
     - Backups and jobs: last backup age (MSSQL `msdb`, Oracle RMAN views; Postgres/MySQL only if visible), failed jobs (Agent / Scheduler / `pg_cron` if present).
     - Oracle: Fast Recovery Area %, archive log destinations, invalid objects, TEMP pressure.
     - Postgres: replication lag, transaction ID wraparound age, dead tuples / bloat estimate, unused indexes.
     - MSSQL: deadlocks (system_health), tempdb, log reuse wait, top waits.
     - MySQL: replication IO/SQL thread, buffer pool hit %, InnoDB deadlocks.
   - Default thresholds live in code. A per-tenant override is stored as JSON, using the same pattern as the unified_risk weights.
3. **Runner** `db_health/service.py: run_connection(db, conn)`:
   - Opens one connection and runs every check for that engine.
   - Writes the results and links them to the asset by host or IP. This is the same matching the deep scan uses.
4. **Schedule:**
   - A Celery task `db_health.run_due` runs every 5 minutes. It uses `schedule.is_due` per connection; the default is hourly.
   - Manual "Run now" is available through `POST /db-health/connections/{id}/run`.

## Phase 2: history and dashboard

- **Status:** built.
  - Trends come from the stored runs (30 days), so there is no separate metrics table. Add one only if longer history is needed.
  - The fleet page is `/db-health` (sidebar: IT Asset → Database Health). Its filters are `?status=` and `?engine=`.
  - The drawer opens with `?conn=`. It has a 7/30-day trend toggle, run now, recent runs, and schedule/threshold settings.
  - The asset page shows a "Database health" card.
  - New API: `/db-health/connections/{id}/trend` and `/db-health/assets/{id}`.
- **API:**
  - `GET /db-health/overview` returns a fleet grid: per DB, worst status and counts.
  - `GET /db-health/connections/{id}` returns the latest checks and trends.
- **UI pages:**
  - `/db-health`: fleet cards (crit/warn/ok), filters (engine, status, tag) kept in the URL, drill-down into a DB, export via ExportScope.
  - DB detail: check table plus sparklines.
- **Asset page:** adds a "Database health" card for database assets.

## Phase 3: findings and risk

- **Findings:** a check that stays `crit` for 2 runs creates a `Vulnerability` with source `db_health` and vuln_id `DBH-{check}`. It is linked to the asset and auto-resolves when the check goes back to ok. This is the same lifecycle as `cve_match`.
- **Risk:** a new unified-risk factor `db_health` (weight 0.05, configurable), or it is folded into `posture`. Re-scoring uses `rescore_later`.
- **Status:** built in `db_health/findings.py`, using the folded-into-posture option, so no new factor.
  - **Severity per check:** wraparound is critical. Availability, version, connections, replication and WAL archiving are high. Blocking and long-running are medium. Dead rows are low.
  - **Remediation:** advice text only.
  - **warn:** keeps the finding open.
  - **error (could not evaluate):** changes nothing.
  - **accepted / false_positive:** stay as the user set them.
  - **Connect failure:** counts as the availability check.
  - **Runs without a linked asset:** create no findings.

## Phase 4: performance (later)

- **Top queries by total time:**
  - Postgres: `pg_stat_statements`, only if the extension is present.
  - MSSQL: `sys.dm_exec_query_stats`.
  - MySQL: `performance_schema.events_statements_summary_by_digest`.
  - Oracle: `v$sqlarea`.
  - Only normalised text and stats are stored; literal values are never stored.
- **Plan viewer:** skipped (DBA Dash / PerformanceMonitor territory).
- **Network devices:** extend the existing `snmp.py` for interface up/down and error counters, following the Cicada idea.
- **Status:** built.
  - Postgres `top_queries` reads `pg_stat_statements`, which stores normalised text, so no literal values are kept. If the extension is missing, the check reports `n_a` with instructions to enable it.
  - New `snmp_checks.py` engine (`snmp_v2c`) reuses the dependency-free collector client. Its checks: reachability and recent restart, enabled-but-down interfaces, and interface error %.
  - Both feed findings the same way the other checks do.

## Safety rules

- **Read-only, always.** Remediation appears only as text, never executed. No kill session and no plan forcing.
- **Least privilege per engine:**

  | Engine | Role |
  |---|---|
  | Postgres | `pg_monitor` |
  | MSSQL | `VIEW SERVER STATE` |
  | Oracle | `SELECT_CATALOG_ROLE` |
  | MySQL | `PROCESS`, `REPLICATION CLIENT` |

  A missing grant results in status `n_a` with a note, not an error.
- **No secrets in results or logs.**
- **Short query timeouts** (5 s per check) so a slow DB is not loaded further.

## Open points (need the user's decision)

1. **DB drivers:** `pymssql`, `pymysql` and `oracledb` are not in `requirements.txt`; only `psycopg2` is. MSSQL, MySQL and Oracle checks need those drivers, and installing them needs the user's OK. **Recommendation:** start with Postgres and add the others once the drivers are approved.
2. **MongoDB and Redis** (PMM covers them): not in scope unless requested. That would need `pymongo`.
3. **Alerts:** in-app status only to start. Email or webhook notification can reuse report_scheduler later.

## Tests

- `tests/test_db_health.py`:
  - Check functions run against a scratch Postgres (`tests/pg_scratch`).
  - Threshold logic.
  - A per-check failure does not stop the run.
  - The finding create/resolve lifecycle.
  - Engines without a driver are reported as `n_a`.

## Estimate (rough)

| Phase | Effort |
|---|---|
| Phase 1, Postgres only | about 1 working session |
| Phase 1, other engines | about 0.5 session each, once drivers are approved |
| Phase 2 | about 1 session |
| Phase 3 | about 0.5 session |
| Phase 4 | about 1 to 2 sessions |

## Not implemented from the reference repos (gap list)

Importance: **High** = a mentor or customer will notice it missing; **Medium** = useful, has a workaround; **Low** = niche or out of CAIVA's scope.

| # | Feature | From | Importance | Why not yet / note |
|---|---|---|---|---|
| 1 | High-resolution metrics (per-minute time series, Grafana-style dashboards, per-query history over time) | PMM, PerformanceMonitor | High | CAIVA samples on a schedule (5 min minimum, hourly default). It needs a time-series store and a collector loop. |
| 2 | OS metrics of the database host (CPU, memory, disk I/O, network) | PMM (node exporter), PerformanceMonitor | High | Needs an agent or OS login on the DB host. CAIVA's endpoint agent / SSH collect could feed it. |
| 3 | Query Analytics over time (per-query trend, compare with yesterday) | PMM QAN, PerformanceMonitor | High | Today: the top 10 slowest queries now, with plans. No history per query. |
| 4 | SNMPv3 (authenticated, encrypted) | Cicada | High | v2c only. Banks often require v3. |
| 5 | Plan comparison (two plans side by side, regression after a release) | DBA Dash | Medium | The plan viewer shows one plan. |
| 6 | Schema / object change tracking (DDL: tables, procedures, permissions) | DBA Dash | Medium | Only configuration settings are tracked. |
| 7 | SQL Server Agent job timeline, backup chain / restore-time estimate | DBA Dash | Medium | Failed jobs and backup age only. |
| 8 | Query Store insights (regressed queries, forced plans) | PerformanceMonitor, DBA Dash | Medium | Read-only analysis is possible. Plan forcing is deliberately not done (writes). |
| 9 | Advisors / best-practice rule packs (security and config advisors) | PMM Advisors | Medium | Partly covered by CIS benchmarks in CAIVA. |
| 10 | Backup management (schedule / run / restore backups) | PMM | Low | Writes to the database: out of scope for a read-only monitor. |
| 11 | AI agent that acts (kill session, force plan, change alerts) | PerformanceMonitor | Low | Deliberately not done: CAIVA never changes the target. |
| 12 | MCP server for external AI tools | PerformanceMonitor | Low | CAIVA has its own chatbot. |
| 13 | WMI, IPMI, Modbus TCP, FTP probes | Cicada | Medium (WMI) / Low | Windows WMI overlaps with CAIVA's WinRM collect. IPMI and Modbus are OT-specific. |
| 14 | Polling Zabbix / Check-mk / Munin agents | Cicada | Low | Use connectors instead. |
| 15 | Calculated metrics, metric templates, bulk device import | Cicada | Medium (bulk import) | Devices come from discovery today. Bulk import of SNMP devices would help. |
| 16 | Grafana data source / external dashboards | Cicada, PMM | Low | CAIVA dashboards plus export cover reporting. |
| 17 | ProxySQL / Valkey specific checks | PMM | Low | Redis checks work on Valkey (same protocol). Not tested. |
| 18 | Logs, traces, Kubernetes and SLO investigations | Coroot agent skills | Low | CAIVA collects no logs or traces. Only check investigation applies. |
| 19 | SSMS extension, standalone visualizer app | DBA Dash | Low | Desktop tooling, not a web product feature. |
| 20 | Oracle deadlock lock graph | oracle / DBA Dash | Low | Only in server trace files. CAIVA shows time and message. |
| 21 | Postgres deadlock statements | PMM | Low | Only in the server log. CAIVA shows the count and rate. |

Summary: 21 items. 4 High, 8 Medium (counting #13 and #15 by their more important part), 9 Low. Items 10, 11, 12 and 19 are out of scope by design (read-only product, or desktop tools).

## Independent review (2026-11-27)

A separate reviewer read the whole module and reported 36 findings: 2 critical, 7 high, 14 medium and 13 low. All were fixed, with regression tests, except the known limitations listed below. Fixed highlights:

- **Query text:** masked everywhere, including Postgres sessions. Masking also handles unterminated, escaped, double-quoted, hex and dollar-quoted literals.
- **Settings snapshots:** drop values that embed passwords (`primary_conninfo`, `*_command`, URLs with credentials).
- **SSRF:**
  - Webhooks must be public https, with no redirects, and are re-checked at send time.
  - Endpoint checks never contact loopback, link-local or cloud metadata, including after a redirect.
- **SNMP:** a lost or partial walk is an error, never "0 interfaces down".
- **Replication:** a disconnected replica (inactive slot, or Redis `min-replicas`) is critical, not "not configured".
- **Alerts:** a run that could not be evaluated never sends "recovered".
- **Findings:** a lost grant never resolves a finding. Verified findings reopen if the problem comes back.
- **Scheduler:** a Redis overlap lock per tick. Postgres TCP keepalive / user timeout.
- **Engine fixes:**
  - MongoDB uses `directConnection`.
  - An Oracle mounted standby is `n_a`, not unreachable.
  - SQL Server uses worker threads and alerts only on damaged database states.
  - Redis uses rates, a 24-hour slowlog window and an EOL table.
  - MariaDB has an EOL table. MySQL now detects idle-in-transaction sessions.
- **UI:** the settings form is keyed per login and sends only real overrides; detail rendering and deadlock times fixed.

Known limitations (documented, not bugs):
- Interface error % is cumulative since counter reset.
- Admin-up but unplugged access ports count as down (raise the `interfaces_down` thresholds, or shut the unused ports).
- Postgres deadlock statements are in the server log only.
- End-of-life dates exist only for the versions listed in each module.

---

## Phase 5: Dashboards and monitoring (PerformanceMonitor / DBA Dash / PMM look)

Goal: the module should look and feel like the reference tools' dashboards, in the CAIVA theme (light, Tailwind,
recharts). Gaps found by comparing their screenshots with what CAIVA had:

| # | Gap | Type | Where it goes |
|---|---|---|---|
| 1 | Fleet overview: count tiles, "Needs attention" strip, one card per server with CPU / threads / memory / blocking / deadlocks / collectors tiles | visual + data | DB & Device Health, new default tab |
| 2 | CPU (SQL vs other) and memory of database servers over time | data + visual | Drawer > Performance |
| 3 | Wait statistics over time, stacked by wait type | data + visual | Drawer > Performance |
| 4 | Disk I/O over time: MB/s, latency, IOPS | data + visual | Drawer > Performance |
| 5 | Blocking and query duration over time on the same screen, with a time picker and "Live" (refresh every 15 s) | visual | Drawer > Performance |
| 6 | Top queries by I/O (PMM "Top queries by I/O wait / block reads") and data bars in query tables | data + visual | Query analytics |
| 7 | Graphical query plan (operator boxes and arrows, warnings, properties) | visual | Plan viewer |
| 8 | Plan comparison table (cost, rows, memory grant, operators, warnings: before / after / change) | data + visual | Saved plans > Compare |
| 9 | Deadlock findings (victim, cycle, objects, what to change) | visual | Deadlock graph |
| 10 | Alert history (every alert / recovery, per channel delivered or failed) | data + visual | New tab |
| 11 | Alert rules overview (every login: channels, level, custom thresholds) | visual | New tab |
| 12 | Custom views (saved dashboards: pick servers + charts) | data + visual | New tab |

Security rules for this phase:
- Performance collection is read-only, uses the same 5-second statement timeout and the SSRF guard.
- "Live" sampling needs the execute permission and is rate-limited (one sample per login per 10 seconds).
- API output never contains raw counters, query text from samples, webhook URLs or email addresses.
- Every list / view is tenant-scoped; a custom view can only reference the tenant's own logins.

Not planned: dark theme (CAIVA is light), SSMS extension (desktop only).
