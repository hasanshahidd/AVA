# DB & Device Health: hands-on walkthrough (from scratch, with PostgreSQL)

This guide walks you through the whole feature on your own laptop, using the PostgreSQL you already have.
Each step says **where to click**, **what you should see** and **what is happening behind the scenes**,
so you can explain it in a demo.

> Branch: `feature/asset-intelligence` (local only). App: http://localhost:3310. API: http://127.0.0.1:4100.

---

## 0. What this feature is, in one minute

CAIVA already knew **what** is installed on a database (version, users, tables). This feature adds
**is it healthy right now, what is going wrong, and what changed**. It brings the ideas of
PerformanceMonitor, DBA Dash, oracle-health-checks, PMM, Cicada and Coroot into CAIVA.

| Step | What happens |
|---|---|
| Save a login | Read-only monitoring login, SNMP device, website / port, host or Kubernetes cluster |
| Checks run | On a schedule (default hourly, down to every minute) or with "Run now". Read-only, 5-second query limit. |
| Each check gets a status | Healthy / Warning / Critical / Not applicable / Check error. History is kept 30 days. |
| Critical twice in a row | A **finding** in Vulnerabilities, linked to the asset. The asset's **risk score** goes up. |
| Alerts | Email, Slack, Microsoft Teams, webhook and CAIVA bell. Workflows can open Help Desk tickets. |
| Fixed | The finding closes itself |

**What can be monitored:**

| Group | Engines |
|---|---|
| Databases | PostgreSQL, SQL Server, MySQL/MariaDB, Oracle, MongoDB, Redis/Valkey, ProxySQL |
| Network | SNMP v2c and **v3** devices (their LLDP/CDP links feed the inventory network map) |
| Hosts | Linux (SSH) and Windows (WinRM): CPU, memory, disk, load, services |
| Kubernetes | Nodes, pods, crash loops, deployments, volumes |
| Endpoints | Websites / APIs, TCP ports, ping, FTP, Modbus (read-only), IPMI sensors, Zabbix / Munin / Check_MK agents |

Your demo uses **PostgreSQL**; everything else is built and unit-tested but needs real servers
(see section 19).

---

## 1. Start the app (only if it is not running)

Open two PowerShell windows.

**Backend (API):**

```powershell
cd C:\liztek\caiva\.worktrees\asset-intelligence\backend; $env:DISABLE_WORKFLOWS_RUNTIME = "1"; C:\liztek\caiva\backend\.venv\Scripts\python.exe -c "from dotenv import load_dotenv; load_dotenv('C:/liztek/caiva/backend/.env'); import uvicorn; uvicorn.run('grc_dev_server:application', host='127.0.0.1', port=4100)"
```

**Frontend (website):**

```powershell
cd C:\liztek\caiva\.worktrees\asset-intelligence\grc-frontend; $env:BACKEND_URL = "http://127.0.0.1:4100/grc"; node node_modules/next/dist/bin/next dev -p 3310
```

Open http://localhost:3310 and sign in with your local admin account.

> **Schedules:** automatic runs need the Celery worker + beat. This dev setup does not start them, so
> in this walkthrough you press **Run now**. On a server with Celery, everything below also happens by itself.

---

## 2. Create a read-only monitoring login in PostgreSQL

**Where the admin password is:** `C:\liztek\caiva\backend\.env`, line 21, `POSTGRES_ADMIN_URL`.
It is the part between the username's `:` and the `@`. Open it with `notepad` and never share it.

Open `psql` or pgAdmin's Query Tool as the `postgres` admin and run:

```sql
CREATE ROLE caiva_monitor LOGIN PASSWORD 'choose-a-strong-password';
GRANT pg_monitor TO caiva_monitor;             -- read-only statistics: enough for every check
```

**Optional extras:**

| Grant / setting | What it unlocks |
|---|---|
| `GRANT pg_read_server_files TO caiva_monitor;` | The **statements** inside deadlocks (read from the server log) |
| `GRANT pg_signal_backend TO caiva_monitor;` | The **Cancel query / Terminate session** actions in section 11. Skip it if you don't want to demo actions. |
| `shared_preload_libraries = 'pg_stat_statements'` in `postgresql.conf`, restart PostgreSQL, then `CREATE EXTENSION pg_stat_statements;` | The **Slowest queries** check, **Query analytics** and **View plan** for those queries |

---

## 3. Add the PostgreSQL login to CAIVA

1. Left menu: **IT Asset → IT Asset Discovery → Connections** tab.
2. Click **+ Add connection**, then **Agentless**, then pick **PostgreSQL** in *What are you connecting?*
3. Fill in:

   | Field | Value |
   |---|---|
   | Friendly label | `Demo Postgres` |
   | Host or IP | `127.0.0.1` |
   | Port | `5432` |
   | Database name | `postgres` |
   | DB user | `caiva_monitor` |
   | Password | your role's password |

4. Click **Connect server** (or **Validate & add to inventory**).

**What you see:** a green "connected" message with a link to **DB & Device Health**.

**Behind the scenes:**
- **Pre-flight:** CAIVA first logs in once to test the login. A wrong password is rejected and nothing is saved.
- **Saving:** the password is stored encrypted.
- **Inventory:** an asset is created or linked for this database.

> The same list now also has **MongoDB**, **Redis** and **ProxySQL**; for MongoDB and Redis the user and
> password are optional. **SNMP device** has a v2c / **v3** switch.

---

## 4. Open DB & Device Health

Left menu: **IT Asset → DB & Device Health**.

**Top card:**
- A short explanation of the page.
- Buttons:

  | Button | What it does |
  |---|---|
  | **Add website / port check** | Add one endpoint check |
  | **Bulk import** | Paste many checks at once |
  | **Export data / Export PDF** | Export the page |

- **"Use this data in Grafana or an AI assistant (MCP)"** (section 17).

**Filter chips** (All / Critical / Warning / Healthy / Not checked yet) and the **engine** filter are kept in
the URL, so a link shows the same view.

**Seven tabs:**

| Tab | What it shows | Section |
|---|---|---|
| **Performance** (opens first) | Server list, server card and the DBA Dash charts (CPU, waits, I/O, blocking, execution ...) | 20 |
| **Fleet overview** | Count tiles, "Needs attention", one card per server | 21 |
| **Databases and devices** | The full list with filters | below |
| **Alert history** | Every alert and recovery, per channel | 24 |
| **Alert rules** | Alert settings of every login on one screen | 24 |
| **Custom views** | Your own saved dashboards | 25 |

Your `Demo Postgres` row says **Not checked yet**. Click **Run now**.

**What you see:** the status turns **Healthy**, **Warning** or **Critical** within a few seconds.

---

## 5. Look inside: the drawer

Click the row name to open the drawer.

**Header:**
- **Links:** Open asset · Findings (in Vulnerabilities) · Automate (Workflows)
- **Buttons:** Explain a query · Run now

**The checks table (PostgreSQL):**

| Check | What it tells you |
|---|---|
| Instance up | Hours since start, primary / standby |
| Version still supported | End-of-life date |
| Connections vs. max_connections | % of connection slots used |
| Blocked sessions | Sessions waiting on locks |
| Long-running / idle-in-transaction | Old open transactions |
| Transaction ID wraparound | % of the limit; at 100% PostgreSQL stops writes |
| Replication lag | Standby delay; a disconnected replica (inactive slot) is critical |
| Dead rows | Vacuum health per table |
| WAL archiving | Archiver failures |
| Slowest queries | Top 10 by mean time, each with **View plan** |
| Deadlocks per day | Plus a **deadlock graph** when statements are readable |
| Buffer cache misses | % of reads from disk |
| Temp files | GB per day spilled to disk |
| Invalid indexes | Failed index builds |
| **Security / config advisors** | About 10 rules (ssl, md5 passwords, extra superusers, trust auth …); each with evidence and a fix |
| Database size | GB per database |
| Configuration changes | Settings changed since the last run |
| **Schema / object changes** | Tables, columns, indexes, functions, roles or privileges changed since the last run |

**Things to try:**
- **History** (under each number): a full chart for 1h / 6h / 24h / 7d / 30d.
- **7 days / 30 days** at the top switches the sparklines.
- **Investigate** (under Warning / Critical checks) answers four things, and offers a **suggested action** when one helps (section 11):
  - **Problem:** what is wrong.
  - **Likely cause:** why it probably happened.
  - **Fix:** what to do about it.
  - **Evidence:** the numbers behind it.
- **Explain a query:**
  - Paste `SELECT * FROM pg_class WHERE relname = 'x'` and you get the plan tree and "What to look at".
  - The query is **never executed**. `DELETE …` or `SELECT pg_sleep(10)` are refused before CAIVA even connects.
  - **Save snapshot** stores the plan (e.g. "before index") for comparison.
- **Query analytics over time:** the statements that used the most time in 24h / 6h / 7d / 30d.
  - Click one for its history: mean ms and calls, and **today vs the same window yesterday**.
- **Saved query plans:** tick two snapshots, then **Compare**. You see:
  - a verdict: regressed / improved / same;
  - the cost change;
  - operators that are new or gone.
- **Recent runs:** coloured squares, one per run.
- **Export** icon: CSV / Excel / PNG of the checks.

---

## 6. Make a problem on purpose and watch the whole flow

1. In the drawer open **Schedule and thresholds**. On **Connections vs. max_connections** set **warn = 1, crit = 2**, then **Save**.
   - Try **warn = 5, crit = 2** first: it is refused ("warn must be <= crit").
2. **Run now**: the status is **Critical**. **Run now** again: it is critical twice in a row, so a **finding** is opened.
3. Click **Findings** (or **Cybersecurity → Vulnerabilities**, search `DBH-`). You see the finding, linked to the asset, with a fix.
4. **Open asset**:
   - its **Database health** card is open and shows the problem;
   - **Unified asset risk** has gone up.
5. Set the defaults back (**warn 80, crit 90**), **Save**, **Run now**. It is **Healthy** again and the finding **closes itself**.

**Rules to mention in a demo:**

| What happens | Result |
|---|---|
| One bad sample | No finding |
| Critical on 2 runs in a row | One finding, never duplicated |
| Warning | The finding stays open |
| "Could not check" (error) | Nothing changes |
| A lost permission | Never closes a finding |
| You set it to accepted or false positive | CAIVA never changes it back |

---

## 7. Calculated metrics (your own formula)

1. In **Schedule and thresholds → Calculated metrics**, click **Add calculated metric**:
   - **Label:** `Pressure`
   - **Expression:** `connections + blocking * 10`
   - **warn** `50`, **crit** `90`
2. **Save**, then **Run now**. A new row **Pressure** appears in the checks table, with History, findings and alerts like any other check.
3. Only numbers, `+ - * /`, `min max abs round` and check names are allowed. Anything else is refused: no code execution.

---

## 8. Configuration and schema change tracking (DBA Dash)

1. In psql (as admin) run: `CREATE TABLE demo_change (id int);`
2. **Run now** in CAIVA. **Schema / object changes** shows **1 change** (`table public.demo_change`, before: empty).
3. `ALTER SYSTEM SET work_mem = '8MB'; SELECT pg_reload_conf();`, then **Run now**. **Configuration changes** lists `work_mem` before → after.
4. Clean up: `DROP TABLE demo_change; ALTER SYSTEM RESET work_mem; SELECT pg_reload_conf();`

Only names and fingerprints are stored, never row data, and settings that look like passwords are dropped.

---

## 9. SLOs: service level objectives (Coroot / SRE)

In the drawer: **Service level objectives**.

1. Add **Name** `Demo availability`, **Kind** Availability, **Target** `99.9`, **Window** `30`, then **Add SLO**.
2. You see:
   - **Status:** healthy / warning / critical.
   - **Achieved %**.
   - **Error budget left.**
   - **Burn rate** over 1h / 6h. Fast burn → critical, slow burn → warning (the Google SRE rules).
3. **Chart** shows the good % per day.
4. A **Latency** SLO works the same way, e.g. "Response time ≤ 500 ms, 99%" on an endpoint check.

---

## 10. Alerts: every channel

In **Schedule and thresholds → Alerts**:

| Channel | What to enter |
|---|---|
| Email | Addresses. Uses the workspace mailbox (**Help Desk → Settings → Email**). |
| Slack | Incoming webhook URL (`https://hooks.slack.com/services/…`) |
| Microsoft Teams | Incoming webhook or Teams workflow URL (`…webhook.office.com…`) |
| Other webhook (JSON) | Any public `https://` URL |
| In CAIVA (bell) | Tick the users who should get a bell notification |

**Alert when status becomes:** Critical, or Warning or worse.

Alerts are **per check**, like PerformanceMonitor:
- **New problem:** you get a message when any check newly reaches that level, e.g. "Demo Postgres: Connections vs. max_connections became CRIT". This happens even if the server was already critical because of another check (e.g. security advisors).
- **Recovered:** you get one when that check is back to normal, e.g. "Connections vs. max_connections back to normal (still CRIT)" while another check is still bad.
- **No repeats** while nothing changes.
- **Not evaluated:** a check that could not run this time (error or lost permission) never sends "recovered".

**Security:**
- Webhook URLs must be public `https://`.
- Internal addresses, localhost and cloud-metadata addresses are refused.
- Redirects are never followed.

**Quick demo without Slack (CAIVA bell):**
1. In the **Demo Postgres** drawer, open **Schedule and thresholds**.
2. Under **Alerts → In CAIVA (bell)**, tick **the user you are signed in as** (the bell only shows to ticked users; the letter on your avatar, top right, tells you who you are).
3. Leave **Alert when status becomes** on **Critical**, then **Save**.
4. On **Connections vs. max_connections** set **warn = 1, crit = 2**, **Save**, then **Run now**.
5. The bell (top right) shows "**Connections vs. max_connections became CRIT**". It still alerts if the login was already critical because of the security advisors.
6. Set **warn = 80, crit = 90**, **Save**, **Run now**. The bell shows "**… back to normal**".
7. Both messages are listed in the **Alert history** tab (section 24).

> Your local PostgreSQL stays **Critical** overall because of real security advisor findings (SSL off, MD5 passwords,
> extra superusers, PUBLIC create). That is expected on a dev install; the per-check alerts above still work.

---

## 11. Remediation actions: cancel a slow query (PerformanceMonitor-style)

This is the **only** part that changes a database, so it is guarded:
- it is off by default for every login;
- only an **Administrator** can switch it on;
- every action needs a typed confirmation;
- every action is logged.

1. Grant `pg_signal_backend` to `caiva_monitor` (section 2).
2. **Schedule and thresholds:**
   - tick **Allow remediation actions** (admins only);
   - set **Long-running** warn `10`, crit `20`;
   - **Save**.
3. In another psql window (as any user), run a slow query: `SELECT pg_sleep(600);`
4. **Run now**. **Long-running** turns red and lists the session (pid, masked query).
5. Click **Investigate**. Under **Suggested action** click e.g. **cancel query 12345**. The **Actions** panel opens, pre-filled.
6. Type the login's name (`Demo Postgres` or whatever the drawer shows) to confirm, then **Run action**.
   - The psql window shows "canceling statement due to user request".
   - **Action history** records who did what, and when.
7. Switch actions **off** again after the demo.

Available actions:

| Engine | Actions |
|---|---|
| PostgreSQL | cancel query, terminate session |
| SQL Server | kill session, start an Agent job (e.g. a backup job) |
| MySQL | kill query, kill connection |
| Oracle | kill session |
| MongoDB | kill operation |
| Redis | disconnect client |

---

## 12. Templates: apply settings to many logins

1. In the drawer click **Templates → Save as template** and give it a name. It stores schedule, thresholds, alerts and calculated metrics.
2. On another login of the same engine, click **apply here** or **apply to all N**. All PostgreSQL logins get the same settings in one click.

---

## 13. Automation with Workflows, and the home dashboard

- **Workflows** has the template **"Database / device critical: open a ticket"** (trigger "Database / device health changed"). Enable it and every critical status opens a Help Desk incident plus a bell alert.
- **Performance** (home) has a **DB & device health** card. Click a segment to open the page filtered to that status.

---

## 14. Website, port and agent checks; bulk import (Cicada)

**Add website / port check**, pick a type:

| Type | Checks |
|---|---|
| Website / API (HTTP) | Status code, response time, TLS certificate days left |
| TCP port | Port answers, response time |
| Ping | Replies |
| FTP server | Banner, optional anonymous login (never uploads) |
| Modbus TCP | Reads holding registers. **Read-only**: CAIVA never writes to a PLC. |
| IPMI / BMC | Sensor health. Needs `ipmitool` on the CAIVA server; the password is stored encrypted and never on a command line. |
| Zabbix / Munin / Check_MK agent | Disk %, available memory, load per core from the agent |

`localhost`, link-local and cloud-metadata addresses are **blocked on purpose**, so CAIVA cannot be used to
probe itself. Use LAN IPs or real sites.

**Bulk import:**
1. Paste CSV (`name,kind,target,port` plus options).
2. Click **Validate** first. Nothing is created unless every line is valid.
3. Click **Import**.

Credential columns are refused; add credentials through the form instead.

---

## 15. SNMP devices, SNMPv3 and the network map

The network map lives in **IT Asset Inventory → Menu → Network map** (`/assets?tab=network`):
- It draws the whole inventory.
- Real cabling comes from these SNMP devices' LLDP / CDP neighbour tables.
- A red link with "✕ port down" means the port is down.
- Old `/db-health?tab=map` links redirect there.

When adding an **SNMP device**, choose **v3** for authenticated, encrypted SNMP:
- **Auth:** MD5 / SHA / SHA-256.
- **Privacy:** AES-128.

SNMP devices also report **CPU load** and **storage** (HOST-RESOURCES-MIB) when they expose it.

---

## 16. Linux / Windows hosts and Kubernetes (opt-in)

Existing **Linux (SSH)**, **Windows (WinRM)** and **Kubernetes** logins appear on the page as **paused**, so
adding this module never starts polling every host by itself.

To switch one on: open it, then **Schedule and thresholds → Run on schedule**, **Save**, **Run now**.

| Login | Checks |
|---|---|
| Linux / Windows | CPU, memory, disk (worst volume), load per core (Linux), failed/stopped services, restart detection |
| Kubernetes | NotReady nodes, not-ready pods, restarts, CrashLoopBackOff / image pull errors, unavailable deployments, pending volumes, node pressure |

---

## 17. Grafana and AI assistants (MCP)

On the page, open **"Use this data in Grafana or an AI assistant (MCP)"**:

- **Grafana:** add a *JSON API / SimpleJSON* data source.
  - URL: `<CAIVA>/grc/db-health/grafana`
  - Headers: a read-only CAIVA user's Bearer token and `X-Tenant-Slug`.
  - Metric names: `conn:<id>:<check>`. Status changes appear as annotations.
- **MCP:** add an HTTP MCP server at `<CAIVA>/grc/db-health/mcp`, with the same headers.
  - Read-only tools: list_health, get_connection_health, get_run, get_trend, investigate, top_queries.
  - Secrets and snapshots are never returned.

---

## 18. Clean up after the demo

- **Thresholds and actions:** reset the thresholds and switch actions **off**.
- **Database:** drop the demo table, reset `work_mem` (section 8), and optionally `DROP ROLE caiva_monitor;`
- **SLOs, templates, imported checks:** delete them from the drawer / page.
- **Old demo connection:** "QA local Postgres (db-health)" is old demo data whose host name no longer resolves, so Run now on it always fails ("could not connect"). Use your own login from section 3; ask Claude to remove the old one for a clean list.
- **Custom views and Live:** delete the demo view (section 25) and turn **Live** off (section 21).

---

## 19. What to tell your mentor

- **Built:** every engine and feature above. That is 20 of the 21 items left from the reference repos, plus all alert channels.
  - **Tested on real servers:** PostgreSQL and a real TCP port.
  - **Unit-tested with realistic fakes:** SQL Server, MySQL/MariaDB, Oracle, MongoDB, Redis/Valkey, ProxySQL, SNMP v2c/v3, Linux/Windows, Kubernetes, and every probe type.
  - SNMPv3 crypto is checked against the RFC 3414 test vectors.
  - Reviewed by an independent reviewer; findings fixed.
- **Dashboards like the reference tools (sections 20-25):** fleet overview, performance charts (CPU, memory, waits, I/O, blocking, query time) with Live refresh, top queries by I/O with data bars, drawn query plans, plan comparison table, deadlock findings, alert history, alert rules and custom views.
- **Not built (1):** the **SSMS extension** (DBA Dash). It is a Windows desktop plugin for SQL Server Management Studio, not part of a web product.
- **Not demoed live:** no other database servers, switches, BMCs or Kubernetes cluster on this laptop. Test servers (Docker) or read-only logins on real ones are needed.
- **Design choices worth saying out loud:**
  - Everything is read-only except the guarded actions.
  - Secrets are never stored in results.
  - All outbound connections are SSRF-guarded.
  - Health polling of existing hosts is opt-in.

---

# Part 2: Dashboards (PerformanceMonitor / DBA Dash / PMM look)

Sections 20-25 are the screens your mentor compared with the reference tools. They use the same data as above,
drawn as dashboards in CAIVA's theme.

> **Before you start:** the backend must have been restarted after this update. If a tab says **Not Found**,
> restart it (section 1) and refresh the page with **Ctrl+F5**.

## 20. Performance (the first tab, DBA Dash "Performance" layout)

**DB & Device Health** now opens on **Performance**. The steps are shown at the top of the screen:

1. **Pick a server** in the list on the left. Coloured dot = status; the first reachable server is selected for you.
2. **Pick a time range** (1h / 6h / 24h / 7d), or tick **Live** to take a sample every 15 seconds.
3. **Hover a chart** for exact values. **Open checks** (or a click on the server card) opens health checks, slow
   queries, plans, alerts and settings.

**Server card** (top, like PerformanceMonitor): status, last check and six tiles:

| Tile | What it shows |
|---|---|
| CPU | SQL Server: SQL % and other %. PostgreSQL / MySQL: host CPU (all processes), see below |
| Threads free / Sessions | SQL Server worker threads; other engines active of total sessions |
| Memory | Used % and GB of the host, buffer pool size (**BP**) and cache hit % |
| Blocking | Blocked sessions and the longest wait |
| Deadlocks | Count and rate per hour |
| Checks passing | How many health checks ran fine in the last run |

**Charts** (the first five full width, as in DBA Dash):

| Chart | What it shows | Engines |
|---|---|---|
| CPU % | SQL Server: SQL vs other processes (stacked). PostgreSQL / MySQL: host CPU | all three |
| Waits | Stacked bars per wait type, "Top waits: A, B, C" | SQL Server, MySQL (ms per second); PostgreSQL (sessions waiting) |
| I/O: MB/s and latency | Read / write MB/s bars, read / write latency on the right axis | all three (PostgreSQL writes need version 16+) |
| Blocking | Blocked sessions (bars) and the longest wait (line) | all three |
| Execution stats: total duration | ms of query execution per second (bars) and transactions/s (line) | SQL Server; PostgreSQL with pg_stat_statements; MySQL with performance_schema |
| Memory used % | Host memory over time | all three |
| Buffer cache hit % | Hit ratio; the caption shows the buffer pool size | all three |
| IOPS and transactions/s | Operations per second | all three |
| Sessions | Active vs total | all three |
| Deadlocks per minute | Rate between samples | all three |
| Query time | Total query time per interval (from query analytics) | where slowest queries are available |

When you open a server, CAIVA takes one fresh sample if the newest is older than 2 minutes, so the charts are
never empty. Only users with the execute permission trigger that.

### Running now, click-to-drill-down and performance alerts

- **Running now** (under the KPI tiles): every statement executing right now, longest first, with user,
  database, state, duration, what it waits on and **who blocks it** (red badge). Query text is masked
  (literals become `?`). Refresh by hand, or it refreshes every 15 s while **Live** is on. Needs the execute
  permission; the server is asked at most once every 5 seconds.
- **Click any point on a chart** to open **What ran at this time**: the top statements by total time from
  the check run that covers that moment, with calls, average time and share. (Statements are collected by the
  Slowest queries check on every run; PostgreSQL needs `pg_stat_statements`.)
- **Performance alerts:** in a server's **Schedule and thresholds**, add rules like **CPU is above 90 % for
  5 minutes**, **Blocked sessions above 0**, **Cache hit below 95 %** (up to 10). Each rule is checked on every
  performance sample and sent on the same channels as check alerts (email, Slack, Teams, webhook, bell): one
  message when it starts, one when it recovers, never repeated. They appear in **Alert history** too.
  *Demo:* add "CPU is above 1 % for 1 minute", save, turn on Live for 2 minutes: the bell and Alert history show it.

**Server drawer (Health checks):** problems are listed first and open by themselves; the chips at the top
filter All / Needs attention / Healthy / Not applicable. **Security / configuration advisors** show each failed
rule as a card: risk level, what was found and **How to fix**; passed rules are folded under "n rules passed".

### Why your PostgreSQL now shows CPU and memory (the mentor's question)

PostgreSQL and MySQL do **not** report CPU or the server's memory over SQL; no SQL login can read them (PMM
uses a separate agent on the host for the same reason). CAIVA now takes them from the host:

1. **A host login for the same machine:** save a Linux (SSH) or Windows (WinRM) login in Asset Discovery with
   the same host name / IP as the database login. CPU and memory come from it on every sample (read-only,
   fixed commands, same SSRF guard as the host checks).
2. **The database runs on the CAIVA server itself** (your local demo: 127.0.0.1). CAIVA reads its own CPU and
   memory, only when the operator sets `DB_HEALTH_LOCAL_HOST_METRICS=1` in the backend environment. It is off
   by default, so on a shared server no workspace can read the CAIVA host's load. The local demo launcher sets it.

The CPU chart caption says where the numbers came from ("from this server ..." or "from host login 'x'").
Without either source the CPU tile says **needs a host login** and the chart explains how to add one.

**Try it with PostgreSQL:**
1. Tick **Live** and wait about a minute.
2. In psql, run some load: `SELECT count(*) FROM generate_series(1, 20000000);` a few times.
3. CPU, Execution stats, transactions/s and I/O move within 15-30 seconds.
4. For blocking: in two psql windows run `BEGIN; UPDATE t SET x = 1;` (same row), and the Blocking chart shows 1.

**Security:**
- Sampling is read-only, with the same 5-second query limit; nothing is changed on the target.
- Live and the automatic sample need the execute permission; at most one sample per server every 10 seconds;
  a server that fails is not contacted again for 60 seconds; Live switches itself off after 30 minutes.
- Raw counters are never sent to the browser; a host login is only used for the same workspace and the same host.

## 21. Fleet overview (PerformanceMonitor "Fleet Overview")

**DB & Device Health -> Fleet overview** (second tab).

| Part | What it shows |
|---|---|
| Count tiles | Monitored, Healthy, Warning, Critical, Offline, Blocking (recent), Deadlocks (recent) |
| **Needs attention** | Only servers with a problem, each with a short summary and a severity pill; click one to open it |
| Toolbar | Search, **Needs attention only**, sort by Severity or Name, **Updated ...** time and refresh (auto every 60 s) |
| Server cards | The same server card as on the Performance tab, one per login |

**Try it:** run section 6 (connections warn 1, crit 2) and **Run now**. Your server moves into **Needs attention** and its card turns red.

## 22. Query analytics: top queries by time or I/O (PMM "Top queries")

In the drawer: **Query analytics over time**.

- **Order by: Time | I/O | Reads**
  - **Time:** total time spent.
  - **I/O:** time spent reading from disk.
  - **Reads:** blocks / pages read.
- **Columns:** Total ms, Share, Calls, Mean ms, I/O ms, Reads. Each number has a light **data bar** sized against the biggest value in that column, so the heavy queries stand out.
- **I/O columns per engine:**
  - **PostgreSQL:** shared blocks read and read time. Read time needs `track_io_timing = on`; otherwise I/O ms stays empty.
  - **SQL Server:** physical reads.
  - **MySQL:** rows examined.
  - When a column is empty for an engine, it is hidden and a note says why.
- Click a row for its history (mean ms, calls, today vs yesterday), as before.

## 23. Query plans as a drawing, plan comparison, deadlock findings

**Drawn query plan:** in the drawer, click **View plan** on a slow query (or **Explain a query**).
- **Summary tiles:** cost, estimated rows, operators, warnings, scans, seeks, parallel, memory grant (SQL Server).
- **Diagram:**
  - Operator boxes laid out like SSMS: the result on the left, the tables on the right.
  - Each box shows a coloured tag (SEEK green, SCAN amber, JOIN blue, SORT, AGG, PAR), the operator, the table, **cost %** (red at 50% or more) and estimated rows.
  - Arrows get thicker with more rows; nodes with a warning get an amber badge.
- **Side panel:**
  - **What to look at:** the insights.
  - **Warnings:** click one to jump to its node.
  - **Properties** of the selected node.
- **Controls:** **Zoom - / + / reset**, and **Diagram | Tree** to switch to the old indented list. Nodes work with Tab and Enter.

**Plan comparison:**
1. Save two snapshots (e.g. "before index" and "after index"), tick both under **Saved query plans**, then **Compare**.
2. The table shows **Before / After / Change** for cost, rows, operators, warnings, memory grant, scans, seeks, parallelism and the top operator.
   - Better values are green, worse are red.
3. **Key differences** lists the changes, e.g.:
   - "Estimated cost down 80% (improved)";
   - "Seq Scan on demo_orders replaced by Index Scan";
   - "Warning removed: ...".

**Demo idea (PostgreSQL):**
1. `CREATE TABLE demo_orders AS SELECT g AS id, g % 1000 AS customer FROM generate_series(1, 200000) g;`
2. Explain `SELECT * FROM demo_orders WHERE customer = 5`, then **Save snapshot** as "before".
3. `CREATE INDEX ON demo_orders(customer); ANALYZE demo_orders;`
4. Explain the same query again, **Save snapshot** as "after".
5. **Compare**: the scan is replaced and the cost drops.
6. Clean up: `DROP TABLE demo_orders;`

**Deadlock findings:** under a deadlock graph, a **Findings** block now shows:
- **Victim:** the session that was cancelled.
- **Cycle:** "session A waits for X held by session B ...".
- **Objects and lock modes.**
- **What to do:**
  - access the objects in the same order;
  - keep transactions short;
  - index the filtered columns;
  - row versioning where it fits;
  - retry on the deadlock error.

## 24. Alert history and alert rules

**Alert history** tab: every alert and recovery CAIVA sent.

| Column | Meaning |
|---|---|
| Time, login | Click the login to open it |
| Alert / Recovered | What happened |
| Status, subject, checks | Which checks were bad |
| Channels | Green = delivered, red = failed (hover for the reason): email, Slack, Teams, webhook, CAIVA bell |

Filter by login or event; **Load more** shows older entries. The history never stores webhook URLs or email
addresses, only the channel, success / failure and how many recipients.

**Try it:** tick yourself under **In CAIVA (bell)** (section 10), repeat section 6, and the alert and its recovery appear here.

**Alert rules** tab: every login on one screen.
- **Columns:** enabled, alert level (Critical / Warning or worse), channels with counts, and how many thresholds you changed. Expand a row to see those thresholds.
- **Edit** opens that login's **Schedule and thresholds**.

## 25. Custom views (your own dashboard)

**Custom views -> New view**:
1. **Name:** e.g. `Demo: Postgres overview`.
2. **Add panels**, up to 12. Each panel is a login and a metric:
   - CPU, memory, sessions, waits, I/O MB/s, I/O latency, blocking, query time;
   - or any check, e.g. *Connections vs. max_connections*.
3. Optional title per panel, then **Save**.

The view opens as a grid of charts with its own time range; everyone in the workspace sees it.
Editing or deleting needs the execute permission, and a view can only use your workspace's own logins.

---

## Where things are in the code (for developers)

| Area | Path |
|---|---|
| Engines (one file each) | `backend/grc/modules/db_health/*_checks.py` (postgres, mssql, mysql, oracle, mongodb, redis, proxysql, snmp, os, k8s, endpoint) |
| Shared plumbing (run, mask, change tracking) | `backend/grc/modules/db_health/engine.py` |
| Runs, schedule | `service.py` |
| Findings lifecycle | `findings.py` |
| Alerts (all channels) / SSRF guard | `alerts.py`, `netguard.py` |
| Remediation actions | `actions.py` |
| Plans / investigation | `explain.py`, `investigate.py` |
| Metrics, query analytics, plan snapshots, Grafana, MCP | `metrics.py`, `router_data.py`, `mcp_server.py` |
| Calculated metrics, templates, import, SLOs | `ops.py`, `router_ops.py` |
| API | `router.py`, `router_data.py`, `router_ops.py` (`/grc/db-health/...`) |
| Performance samples, fleet, alert history, alert rules, custom views | `perf.py`, `hostmetrics.py` (host CPU / memory), `router_perf.py`, `models/_68_db_health_perf_models.py` |
| UI | `grc-frontend/src/app/(dashboard)/db-health/` (`page.tsx`, `_perftab.tsx` (Performance tab), `_fleet.tsx`, `_perf.tsx`, `_alerts.tsx`, `_custom.tsx`, `_views.tsx`, `_analytics.tsx`, `_ops.tsx`, `_shared.tsx`) |
| SNMPv3 client | `backend/grc/modules/asset_discovery/services/platform_collectors/snmp.py` |
| Tests | `backend/tests/test_db_health*.py` |
