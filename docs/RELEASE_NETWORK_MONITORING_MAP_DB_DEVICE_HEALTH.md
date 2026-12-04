# Release: Network Monitoring, Network Map, DB & Device Health

Branch `feature/network-monitoring-map-db-device-health`, built on `origin/main` (`ed2781b3`).
For review and merge by a colleague. Nothing on this branch has been merged into `main`.

## What is in it

These three features come from `feature/asset-intelligence`:

- **DB & Device Health** (`/db-health`, sidebar: IT Asset > DB & Device Health). It runs read-only health checks on saved database / SNMP / endpoint logins. It also includes:
  - performance tab, fleet overview, alerts and alert rules;
  - custom views, SLOs, templates;
  - Excel / PDF report;
  - a card on the asset page and a tile on the Performance dashboard.
- **Network map** (IT Asset Inventory > Network map). It draws the inventory as a network diagram, with full screen and PNG / PDF / SVG download.
- **Network monitoring** (the tabs next to the map). It covers:
  - SNMP interface polling, alarms, traps and syslog, maintenance windows;
  - traffic analysis (NetFlow / IPFIX / sFlow) and path trace;
  - config backup and compliance;
  - business services + SLA, branch collectors (sites);
  - SMS / Telegram / WhatsApp alarm channels, the "Ask" network assistant;
  - hourly / daily rollups.

Each feature file is copied unchanged from the tip of `feature/asset-intelligence` (148 files). The only exceptions are these small edits (and one test fix):

| File | Change | Why |
|---|---|---|
| `backend/grc/modules/db_health/findings.py`, `router.py`, `netcfg/service.py` | `CLOSED` now comes from `risk_posture.service.TERMINAL_VULN_STATUSES` (same 8 statuses). | `vuln_search` (asset intelligence) is not part of this release. |
| `db_health/findings.py`, `netcfg/service.py` | Removed the `unified_risk.rescore_later` call after findings change. | `unified_risk` is not part of this release. Findings are still created, updated and resolved. |
| `tests/test_db_health.py`, `tests/test_db_health_features.py` | Removed the monkeypatch / assert for `rescore_later`. | Same reason. |
| `backend/grc/modules/connectors/schedule.py` | New file, copied as is. | It parses the cron schedules of health checks. |
| `grc-frontend/src/components/dashboard/WidgetExport.tsx` | New file, copied as is. | It provides the Export menu on `/db-health`. |
| `backend/tests/test_db_health_engines_net.py` | `test_endpoint_munin` now waits up to 2 s for the fake node to log `quit`. | The test was flaky (failed about 2 runs in 5): the client returns before the fake server's thread has logged `quit`. The product code was already correct. |

Shared files got only the lines for these features:
- `main.py` (routers);
- `models/__init__.py` (models `_65`-`_68`, `_91`-`_96`);
- `celery_app.py` (tasks + 7 beat entries);
- `tasks/connectors.py` (health + netmon tasks);
- `Sidebar.tsx`, `RouteGuard.tsx`, `dashboard/page.tsx`, `assets/[id]/page.tsx`, `asset-discovery/page.tsx`.

**Not included** (asset intelligence, stays on `feature/asset-intelligence`):
- software search, vulnerability search, unified asset risk;
- connector telemetry, Qualys / Defender VM connectors;
- deep inventory scan;
- the pentest re-score hook.

## Database

There are no changes to existing tables. The release adds 26 new tables, created by the normal tenant start-up (`safe_metadata_create_all`). Tested on a fresh DB and on an "existing production" DB (feature tables missing, data present). In both cases all tables were created, existing data was kept, and a restart was safe.

`grc/db.py` now creates the schema with `create_all_batched`: each DDL statement is committed on its own. Reason: one transaction for ~530 tables runs out of Postgres lock slots on a fresh database.

## Deploying

1. **Backend / frontend:** deploy as usual. Then run `pip install -r backend/requirements.txt`: 4 new read-only database drivers (`pymssql`, `PyMySQL`, `oracledb` in thin mode, `pymongo`). No new npm packages.
2. **Celery worker + beat** must run for the scheduled parts. New beat entries:

   | Entry | Every |
   |---|---|
   | `db-health-run-due` | 5 min (each login's own cron decides) |
   | `netmon-poll` | 5 min |
   | `netmon-rollup` | 15 min |
   | `netsvc-sla` | 15 min |
   | `netcfg-backup-daily` | daily |
   | `netmon-purge-daily` | daily |
   | `netflow-purge-daily` | daily |

   `db-health-run-due` and `netmon-poll` take a Redis lock, so a slow tick never overlaps the next one.
3. **Optional receivers.** Run them as separate long-running processes, only if traps / syslog / flows should be received:
   - `python -m grc.modules.netmon.receiver`: SNMP traps on UDP 162 and syslog on UDP 514.
     - Env: `NETMON_BIND`, `NETMON_TRAP_PORT`, `NETMON_SYSLOG_PORT`, `NETMON_TENANT_SLUG` (pin one tenant), `NETMON_ENGINE_ID` (SNMPv3 informs).
   - `python -m grc.modules.netflow.receiver`: NetFlow / IPFIX on UDP 2055, plus sFlow.
     - Env: `NETFLOW_BIND`, `NETFLOW_PORT`, `SFLOW_PORT`, `NETFLOW_TENANT_SLUG`.

   Ports below 1024 need the right privileges, or a port redirect.
4. **Optional env:** `DB_HEALTH_LOCAL_HOST_METRICS`, `FRONTEND_BASE_URL` (links in alarm messages).
5. **Permissions:**
   - pages and reads need `assets:asset_inventory:view`;
   - run now, add / delete checks and settings need `compliance:discover:execute`;
   - alarm work and maintenance need `assets:asset_inventory:edit`.

## How it was verified (4 Dec 2026)

- **Completeness:** the 148 feature files are byte-for-byte equal to `feature/asset-intelligence`, except the 5 edits listed above. Every import in the feature and wiring files (1298 names, incl. lazy imports inside functions) resolves on this branch.
- **Backend tests:**
  - feature tests (DB health, netmon, netflow, netcfg, netsvc, network map) with a real Postgres: 294 tests, 0 skipped; all pass after the munin test fix below;
  - full suite with Postgres: the same 50 failures as `main` at `ed2781b3`, none new.
- **Frontend:**
  - `tsc`: the same 17 errors as `main`, none new;
  - `npm run build` (production): passes, and `/db-health` and `/assets` are built.
- **App, end to end** (local backend + frontend on a copy of a seeded tenant):
  - all 6 DB health tabs and all 10 network tabs open with no console errors;
  - the network map draws 598 devices / 597 links;
  - a website check came out healthy, a closed port critical;
  - the Excel report downloads;
  - the dashboard tile shows the counts.
- **Edge cases:**
  - loopback and cloud-metadata targets are refused (SSRF guard);
  - duplicate name → 409; empty host → 422; unknown device → 404;
  - a bad IP in path trace gives a clear message;
  - a user with no role gets 403 on every read and write tried (15 calls).
- **Scheduled jobs:** all 7 Celery tasks ran synchronously against a throwaway DB (target 192.0.2.1, TEST-NET). An unreachable SNMP device raised a critical alarm; a closed port stored a critical run.
- **Receiver:** run on real UDP. A "link down" syslog stored an event and opened a major alarm; a garbage packet was counted as bad without crashing.

See also `docs/HANDOVER_DB_HEALTH_AND_NETWORK_MAP.md` and `docs/DB_HEALTH_WALKTHROUGH.md`.
