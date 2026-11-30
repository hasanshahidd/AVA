# CAIVA software agents and the agent library

Branch `idash/agents`. Backend: `backend/grc/routers/software_agents_router.py` (+ `software_agent_apps.py`).
Go: `agent/collectors/*` (one file per software type) and `agent/swagent` (the binary). Frontend:
`grc-frontend/src/components/agents/SoftwareAgentInstall.tsx`, `src/lib/interactive/softwareAgents.ts`,
the library at `/admin/agents` (`_library.tsx`).

## Three levels of agent

| Level | What it is | Binary |
|---|---|---|
| **Full agent** | OS agents (Windows, Linux, macOS) and dedicated software collectors: PostgreSQL, MySQL, MariaDB, Microsoft SQL Server, Apache httpd, Nginx, IIS. Instance identity + the product's own security facts + its CIS rules run locally. | `ava-agent-*` (OS), `ava-swagent-<key>-<os>-<arch>` |
| **App agent** | One generic application agent for every other product (browsers, chat, AI apps, office, remote access, VPN, security tools, runtimes, queues, …). Reads version, install path, auto-update, signed publisher, running / starts at boot / listening ports; browsers add managed policies and installed extensions. What to look for is server-defined (an AppSpec), so a new product is one row in `software_agent_apps.py`. | `ava-swagent-app-<os>-<arch>` run as `--app <key>` |
| **Not built yet** | Listed honestly; never offered a command. | — |

The library has 72 products in 19 categories (3 OS, 7 Full, 57 App, 5 Not built yet).

## Same model as the OS agent

* Single-use enrollment token (24 h) → long-lived api token (`POST /agents/enroll`).
* Shared: `POST /agents/heartbeat`, `GET /agents/jobs`, `POST /agents/jobs/results`.
* The agent row is a normal `ComplianceAgent` with `mode = "sw:<key>"` (no schema change).
* Agent hosts are never reached remotely; the agent does everything locally, read-only.
* Database logins never leave the server: the agent reads an optional local file
  `/etc/ava-agent-<key>/local.json` or `C:\ProgramData\AvaAgent-<key>\local.json`
  (`{"user": "...", "password": "...", "host": "...", "port": 5432, "database": "...", "instance": "...", "binary": "...", "config": "..."}`).
  Linux PostgreSQL uses peer auth as the `postgres` OS user; Linux MySQL/MariaDB the root socket login; Windows SQL Server
  Windows authentication as the service account. Queries run inside a read-only session (PostgreSQL
  `default_transaction_read_only`, MySQL `START TRANSACTION READ ONLY … ROLLBACK`, SQL Server a transaction that is always
  rolled back) and pass the same read-only SQL filter the backend applies.
* Each agent keeps a log: `agent.log` in its state directory.

## API contract (for the Track-as-asset drawer)

All user-facing endpoints need a signed-in user (`require_auth`) and are tenant-scoped.

### `GET /agents/software-agents/for-software`

Query: `software_key` (a software_key **or** a product name: `postgresql-18`, `PostgreSQL 18 (x64)`, `Google Chrome`,
`chrome`, `WhatsApp Desktop` …), `host_asset_id` (optional), `child_asset_id` (optional), `reachability` (`public` | `private`, default public).

```json
{
  "available": true,
  "agent": {"key": "postgresql", "name": "PostgreSQL", "versions": ["1.0.0"], "os_supported": ["linux", "windows"],
            "collects": ["..."], "cis": "CIS PostgreSQL 10 to 18"},
  "agent_id": 412,
  "bound_asset_id": 57,
  "expires_in": 86400,
  "install": {
    "linux":   {"command": "curl -fsSL \"https://…/api/agents/software-agents/installer/postgresql/linux/enr_…?tenant_slug=ava\" | sudo sh",
                "steps": ["…", "…", "…", "…"], "service": "ava-agent-postgresql", "state_dir": "/etc/ava-agent-postgresql"},
    "windows": {"command": "iwr \"https://…/installer/postgresql/windows/enr_…?tenant_slug=ava\" -UseBasicParsing | iex",
                "steps": ["…"], "service": "AvaAgent-postgresql", "state_dir": "C:\\ProgramData\\AvaAgent-postgresql"}
  },
  "reason": null
}
```

* `available: false` → `install: null` and `reason` says why (no agent covers it / the agent is not built yet). `agent` is
  filled when the product is in the library but not built.
* An OS the agent does not support is `null` (e.g. IIS has no `linux`).
* **Each call issues a fresh single-use token** and deletes this user's earlier *unused* token for the same agent + asset
  (so reopening the drawer does not pile up pending rows). Call it once per drawer open.
* Binding: with `child_asset_id` the token is bound to that software asset. Without it, the agent attaches on its first
  report to the matching software asset under the host it runs on (host found by host name, then IP; it never creates a
  host), creating that child if it does not exist yet. This works the same for hosts CAIVA knew only agentless.
* 404 when an asset id is not in the tenant; 400 when `child_asset_id` is not on `host_asset_id`.

Extra query params: `name` (product name, used when `software_key` maps to nothing) and `issue=false` (preview:
the card only, `install: null`, no token minted; the drawer uses it before the software asset exists).

### Through the host's OS agent (agent-managed hosts)

Track as asset -> Agent on a host that runs the OS agent queues `agent_software_scan` on the new asset.
`GET /agents/jobs` returns it under `software: [{asset_id, software_key, name, version, library_key, level, spec}]`;
the OS agent (from the next agent release; the current 1.3.2 ignores it) runs the same collector and posts
`POST /agents/software-results {asset_id, result: <software report>}`, which lands on the asset exactly like a
software agent report. A software agent report also flips the asset's "Waiting for the agent".

### Logs

Agent tokens never reach a log line: `services/log_redact.py` masks `enr_…` / `aak_…` as `enr_***` / `aak_***` in
every record (uvicorn access log included).

### `GET /agents/software-agents/status/{agent_id}`

```json
{"agent_id": 412, "status": "pending|active|stale|expired|revoked", "connected": false, "reported": false,
 "hostname": null, "asset_id": 57, "asset_name": "PostgreSQL 18 @ db01", "product": null, "version": null,
 "last_heartbeat_at": null, "last_result_at": null}
```
"Waiting for the agent" = not connected; "Connected" = `connected`; done = `reported` (version + facts landed).

### Other endpoints

* `GET /agents/software-agents/library` — every card (key, name, category, level, built, os, arch, version, collects, cis,
  mode, binaries present on the server).
* `POST /agents/software-agents/{key}/enroll` `{reachability, host_asset_id?, child_asset_id?}` — same output as for-software.
* Agent-facing (no session; token is the auth): `GET /agents/software-agents/installer/{key}/{linux|windows}/{token}`,
  `GET /agents/software-agents/bin/{key}/{linux-amd64|linux-arm64|windows-amd64}`, `GET /agents/software-agents/app-spec`
  (api token), `POST /agents/software-agents/report` (api token; a token may only report for its own `sw:<key>`).

## Frontend component

```tsx
import SoftwareAgentInstall from '@/components/agents/SoftwareAgentInstall';
<SoftwareAgentInstall softwareKey={entry.software_key ?? entry.name} hostAssetId={host.id} childAssetId={child?.id} defaultOs="windows" />
```
Renders Linux / Windows tabs, numbered steps, the command with a Copy button, live status
(`data-sw-status="waiting|connected|reported"`), and "New command". Unavailable products render the backend `reason`.

## What a report does to the asset

* Child asset: `os_version` = "PostgreSQL 18.0", `os_normalized` = normalised key (`postgresql-18`, drives the CIS benchmark),
  `platform_kind = database` for databases, `platform_properties` gets the sections the asset page already renders
  (`instance`, `settings`, `roles`, `databases`, … each `{status, data, note?}`) plus `software_agent` {version, ports, config
  paths, reported_at}, `app_attributes_json` gets ports / config paths / edition, `detected_software_json` = the product +
  version. All changes go through the asset change journal (`@change_source("agent")`), so the asset History shows them.
* A collector connection (`assigned_collector_agent_id`) typed with the product's runner (`postgres_sql`, `mysql_sql`,
  `mssql_sql`, or the host's shell family for web/app products). A CIS scan of the child dispatches to the agent:
  SQL rules run as read-only SQL on the agent and are scored server-side with the same evaluator as the agentless SQL
  runners; shell rules run in `sh` (Linux) or PowerShell (Windows) with the existing read-only command gates.
* First report: automatic CIS scan of the child (same guard as the OS agent) and a CVE pass from the reported version
  (existing installed-software CPE + grype matcher). A version change re-runs the CVE pass.
* A re-install supersedes the older agent row for the same software asset.

## Building

```
cd agent
go vet ./... && go test ./collectors/
for p in postgresql mysql mariadb mssql apache nginx iis app; do
  GOOS=linux  GOARCH=amd64 go build -trimpath -ldflags "-s -w -X main.profile=$p" -o ava-swagent-$p-linux-amd64 ./swagent
  GOOS=linux  GOARCH=arm64 go build -trimpath -ldflags "-s -w -X main.profile=$p" -o ava-swagent-$p-linux-arm64 ./swagent
  GOOS=windows GOARCH=amd64 go build -trimpath -ldflags "-s -w -X main.profile=$p" -o ava-swagent-$p-windows-amd64.exe ./swagent
done   # iis: windows only
```
Copy the binaries into `AVA_AGENT_DIST` (prod `/root/AVA/agent-dist`). `ava-swagent-<profile> collect` prints what would be
reported without sending anything (the app agent needs `--app <key>` and `AVA_APP_SPEC=<spec.json>` for a dry run).

## Adding a product

* App-level: one `_app(...)` row in `software_agent_apps.py` (Windows display-name regex / Store package / processes /
  services / updater tasks / policy keys / browser data dir; Linux packages / processes / units / policy files). No rebuild.
* Full agent: a `collectors/<name>.go` that registers a `Collector` (Collect, and Query for databases), a library row with
  `runner`, then build the new profile.
