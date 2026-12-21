# CIS Benchmark dashboard: plan v2 (for owner OK before any build)

Branch: `cis-dashboard-plan` from CAIVA main `77a13639`. This branch holds the plan and mockup only. No app code has changed.
Mockups (each one self-contained file, no network calls):
- `docs/cis-dashboard/mockup-v2.html`: **current**. Adds one Filters panel, the Assets table with scan history, movers, the rule drawer, and per-asset Scan runs with run diff and run compare (§3.5).
- `docs/cis-dashboard/mockup.html`: v1, kept for comparison.

Serve the folder over `http://127.0.0.1` to use the clicks and tooltips (`python -m http.server --bind 127.0.0.1`). A `file://` open shows the layout, but some browsers block the script.

Numbers in this plan come from three places:
- reading the code at `77a13639`
- read-only queries on a local copy of the CIS library: 31,553 rules and 169 benchmarks. This matches `rules_per_benchmark.csv` in the repo root.
- a small local run history: about 9k runs on 15 assets

No production system was touched.

---

## 1. Current pages and why they are weak

### 1.1 What is reachable from IT Asset Inventory today

| # | Route | File | What it shows | API it calls |
|---|---|---|---|---|
| A | `/assets?tab=cis&cis=dashboard` | `grc-frontend/src/app/(dashboard)/assets/_cis/CisDashboard.tsx` (487 lines) | Three rows of cards:<br>1. overall pass-rate ring, scan coverage bar, hardening bands<br>2. pass rate by OS family, pass rate by benchmark<br>3. top 10 failing rules, 8 worst assets | `GET /compliance-plugins/assets-overview`, then **one `GET /compliance-plugins/per-asset-coverage?asset_id=N` for every asset that has a failing check** |
| B | `/assets?tab=cis&cis=hierarchy` | `assets/_cis/CisHierarchy.tsx` (598 lines) | Rule library tree (family → product → build → benchmark → section → rule), two stat cards, a rule drawer with an AI verdict | `GET /compliance-plugins/library-tree`, `GET /library-tree/benchmark-sections`, `GET /library-tree/rule-targets` |
| C | `/assets/[id]`, Compliance tab | `assets/[id]/_tabs/CompliancePanel.tsx` (1,674 lines) + `ManualChecksPanel.tsx` | Score ring and a benchmark line, then four sub-tabs: Host group, Benchmark match, Scan sessions, Activity. Manual attestations. A "raise ticket" button on a failed run. | `GET /compliance-plugins/runs?asset_id=N&limit=3000`, `GET /match-preview`, `GET /asset/{id}/manual-checks`, ip-peers, `POST /scan-all`, `POST /agents/scan-now-push/{id}` |
| D | `/compliance-plugins/asset/[id]` (the "CIS scans" button on the asset record) | `compliance-plugins/asset/[id]/page.tsx` (563 lines) | Asset header, status tiles (passed, failed, error, never run), filters, a paged rule table | `GET /per-asset-coverage`, `GET /runs`, `POST /scan-all` |
| E | Drill drawers, opened from any number on page A | `lib/interactive/entities/cis.tsx` (entities `cisAssets`, `cisResults`) | A register of assets or check results | `assets-overview`, then **`per-asset-coverage` for every scanned asset** (client fan-out) |
| F | Admin pages, reached by links on C and D (not in the menu) | `compliance-plugins/page.tsx` (1,893 lines), `[id]`, `library`, `os-registry`, `ingest`, `classify` | Rule administration, the OS→benchmark registry, PDF ingest | various |
| — | `compliance-overview/_cis-overview.tsx` (821 lines) | — | **Dead code.** Nothing imports it since CIS moved into the Inventory tab. | — |

The Performance dashboard lens `CisCompliance` (`dashboard/_components/lenses.tsx`) also reads `assets-overview`.

### 1.2 Why they read as "poor"

1. **It is a snapshot with no time.** No page shows a trend, drift, "since last scan", or "first failed on". The code itself says *"no CIS time-series exists"*, yet every run is kept: `grc_compliance_plugin_runs` is immutable and holds the full history. We keep history and show none of it.
2. **The charts are all the same shape.** Every card is a horizontal bar list or a 100% stacked bar. There is no heatmap, no distribution, no sparkline, no matrix. "Pass rate by benchmark" shows one average per benchmark. It hides whether 800 Windows 11 PCs sit at about 68% or split between 30% and 95%.
3. **There is no section-level view.** CIS is organised by section (for example *17 Advanced Audit Policy* or *18 Administrative Templates*). No page groups results by section, so "what kind of hardening is missing" cannot be answered.
4. **There is no grouping by business context.** Results cannot be grouped by criticality, department or environment, although `grc_it_assets` has those columns.
5. **Errors have no reason attached.** Errored checks are one grey segment. In the sample, 3,528 of 9,072 runs are errors, and most share three causes ("SCAP datastream missing on the server", "rule not present in oscap results", "oscap produced no results file"). The cause is stored in `error_message` and never aggregated.
6. **Agent vs agentless is invisible.** `executed_by_agent_id` is on every run. No page shows which method checked which asset.
7. **Remediation is a dead end.** The top-failing list has no remediation text, no ticket state and no "raise for all N hosts" action. Tickets can be raised only one run at a time from page C, and the ticket is not linked back. `HDTicket.key` exists, but the CIS prefill key is used only for the draft cache.
8. **Two per-asset pages disagree.** C (sessions and activity) and D (rule table) cover the same asset with different layouts and different status sets. D uses generic gray Tailwind, not the app's tokens. Neither has section bars, evidence inline, or history.
9. **It will not scale to 2,000 assets.**
   - Page A and every drill drawer fan out one `per-asset-coverage` request per failing or scanned asset. At 2,000 assets that is up to 2,000 requests. Each one reloads that asset's full run history and the tenant's connections.
   - `assets-overview` still pulls **every run row in the tenant** (all history, 4 columns) into Python and folds it to "latest". At 2,000 assets × ~470 rules × weekly scans, that is about 50M rows after a year. The per-OS fix removed the matcher cost, but this one remains.
   - Page C downloads up to 3,000 full run rows (with `raw_output`) to build "sessions" in the browser.
10. **The library page is browsing, not insight.** Page B is a rule catalogue with two stat cards. It is useful as an admin tool, but it does not belong as half of the CIS menu.

---

## 2. Data inventory: what exists and what it costs to aggregate

### 2.1 Tables

| Table | Key fields | Fill (local library, 31,553 rules) |
|---|---|---|
| `grc_compliance_plugins` (rule) | `benchmark`, `rule_id`, `title`, `severity`, `runner_type`, `remediation`, `rationale`, `audit_steps_text`, `level`, `benchmark_section_path`, `cis_controls_json`, `mitre_techniques_json`, `references_json`, `os_keys` | severity: 100% (critical 1,814 · high 6,919 · medium 22,677 · low 143)<br>remediation: 75% (**0 of 5,121 oscap rules**)<br>rationale: 82%<br>level L1/L2: 18%<br>`benchmark_section_path`: 11%<br>**`cis_controls_json`: 4 rules**<br>mitre: 224 rules<br>section titles: **not stored** |
| `grc_compliance_plugin_runs` (one row per rule per asset per execution, immutable) | `status`, `result_summary` (for example *"current value: registry value not set; CIS expects: 0"*), `result_detail`, `raw_output`, `evidence_snapshot`, `evidence_hash`, `error_message`, `remediation_shown`, `duration_ms`, `triggered_by`, `triggered_by_user_id`, `executed_by_agent_id`, `connection_id`, `started_at`, `completed_at`, `is_leaked` | `status` values: passed, failed, error, skipped (= **not applicable**), pending, running.<br>Manual attestations use the same table (runner_type `manual`; pass/fail/na). |
| `grc_benchmark_os_mappings` + `grc_os_versions` | OS pattern → benchmark (the strict matcher) | complete for the supported OS list |
| `grc_it_assets` | `criticality`, `department`, `environment`, `location`, `owner_name`, `os_normalized`, `os_family`, `cde_environment`, CIA ratings | criticality: well filled<br>**department / environment: mostly empty** in sample data |
| `grc_plugin_control_mappings` (rule → framework control) | `framework_control_id`, `normalized_control_id` | **0 rows** |
| `grc_hd_ticket` | `key` (free string), subject, status, SLA fields | no structured CIS link today |
| `grc_exceptions` / `grc_policy_exceptions` | control-level / policy-level exceptions | **no rule × asset exception** for CIS |

### 2.2 Facts that shape the design

- **Score rule (keep it):** pass % = passed ÷ (passed + failed). Errors, not-applicable and unanswered manual checks are coverage, not failures. Every page already uses this (asset card, Performance lens, risk posture). The new pages must produce the same numbers.
- **Applicable set:** only rules of the asset's *currently matched* benchmark (strict matcher, resolved once per OS), plus that asset's manual rules. Results from a superseded benchmark are ignored. Any new table must keep this filter.
- **Agent vs agentless:** `executed_by_agent_id IS NOT NULL` → agent; otherwise agentless (`connection_id`); runner `manual` → attestation. Agent and agentless results go through the same `_finalize_run`, so they are byte-identical.
- **Sections:**
  - Windows, network, database and cloud rule ids are numeric (`18.10.43.6`), so the section = the first segment. Section *titles* are not stored.
  - **The 5,121 oscap rules (the Linux rules actually scanned on Ubuntu, RHEL and Rocky) have SCAP ids** such as `mount_option_dev_shm_nosuid`, with no CIS number. The SSG datastreams on the server carry a CIS reference per rule, so this can be backfilled.
- **Volume at 2,000 assets:** about 470 applicable rules per asset → **~0.94M "latest" results**. History grows by the same amount per full scan.

### 2.3 Cheap vs expensive today

| Aggregate | Cost today | With the proposed tables |
|---|---|---|
| per-asset passed/failed/error/na, matched benchmark, last scan | full-history scan of runs (expensive) | read 2,000 rows |
| top failing rules × host count | 1 request per asset (very expensive) | one `GROUP BY plugin_id` over ~0.94M rows, indexed, < 300 ms |
| section × group heatmap | impossible without per-asset fetches | `GROUP BY section, group` on latest results |
| trend / drift | needs a replay of history per day | daily snapshot table + `status_changed_at` |
| error causes | per-asset fetch | `GROUP BY error_code` on latest results |

---

## 3. Proposed page set

The CIS menu keeps its place under **IT Asset Inventory → CIS Benchmark**. The segmented switch becomes:

**Dashboard · Rules · Remediation · Library**

The current Hierarchy view moves to "Library", unchanged. One per-asset view replaces pages C and D: D redirects into the asset's Compliance tab.

All widgets live in one shared design system:
- `dashboard/_components/kit.tsx`: `Card`, `Figure`, `Pill`, `Eyebrow`, `Empty`, `Loading`, `T` / `SEV` tokens, Poppins, brand `#005B96`, canvas `#EDF0F5`
- `components/interactive`: `Drill`, `TileMenu`, `StackBar`, `LegendRows`, `EntityRegister`, `FilterChips`, `SavedViews`

There is **no new UI library**. Charts stay inline SVG, as today (recharts is mocked in this repo).

**Filters (v2): one button, one panel.** There are no rows of always-visible dropdowns. The full design is in §3.5.1. The same `?pf.*` URL facets drive every widget, and the saved-views component is reused.

### 3.1 Dashboard (`/assets?tab=cis&cis=dashboard`)

Every number drills (`Drill`) into the `cisAssets` or `cisResults` register, which becomes server-paged (see §4).

| # | Widget | Shows | Data source / query |
|---|---|---|---|
| D1 | **Estate score** (hero) | Ring with the pass %; change in points vs 30 days ago; 90-day sparkline; one stacked bar passed / failed / error / N/A / manual pending with counts | `summary`: SUM over `cis_asset_posture`; delta and sparkline from `cis_posture_daily` |
| D2 | **KPI strip** (6 tiles, each with a 30-day micro-trend) | Assets scanned / in scope · Failing checks (with critical+high) · Weak assets (< 55%) · Newly failing in 7 days (checks / hosts) · Stale scans (> 30 days) · Errored checks + top cause | `summary`; drift counts from `cis_latest_result.status_changed_at` |
| D3 | **Score trend, 90 days** | Line: estate pass %. Bars under it: failing critical+high per day. Markers on days where the scanned-asset count jumped (so a coverage change is not read as a posture change). | `trend`: `cis_posture_daily` grouped by day |
| D4 | **Coverage and trust** | Scanned / awaiting scan / no benchmark / errors only<br>agent / agentless / manual<br>scan-age buckets < 7 d, 7–30, 30–90, > 90 | `summary`: from `cis_asset_posture` (`last_scan_at`, `method_mix`) |
| D5 | **Score by benchmark** with distribution | One row per benchmark: assets · pass % bar · **dot strip of every asset's score** (shows spread, not only the mean) · critical+high failing · change over 30 days | `by_benchmark`: `cis_asset_posture GROUP BY matched_benchmark` + per-asset scores (≤ 2,000 numbers) |
| D6 | **Score by criticality / department / environment** (switch) | Bars + asset counts. Department and environment show only when ≥ 50% of assets have the field; otherwise "fill department on N assets" with a link. | `summary`: `cis_asset_posture JOIN grc_it_assets GROUP BY …` |
| D7 | **Section heatmap** | Rows = benchmark sections (title + rule count). Columns = criticality, department or OS build. Cell = pass %, coloured on the green → amber → red ramp; empty = not measured. Click → results for that section × group. | `heatmap?benchmark=&by=`: `cis_latest_result JOIN cis_asset_posture`, `GROUP BY section, group` |
| D8 | **Top failing rules** | Rank · rule id · title · severity · benchmark/section · hosts failing / hosts applicable (bar) · new in 7 days · ticket state or "Raise for N hosts" · exception chip | `top-rules?limit=25`: `GROUP BY plugin_id WHERE status='failed'`, joined to tickets by `key` |
| D9 | **Worst assets** | Name · OS · criticality pill · score bar · critical/high fails · last scan age · method icon | `cis_asset_posture ORDER BY score` with criticality weight as tie-break |
| D10 | **Drift, 7 days** | Newly failing vs newly fixed (checks, hosts). The 5 biggest regressions (rule × hosts that flipped). | `drift?days=7`: `cis_latest_result WHERE status_changed_at > now()-7d GROUP BY plugin_id, status, prev_status` |
| D11 | **Why checks error** | Top error causes × checks × hosts, each with its fix ("install SCAP content", "upgrade agent ≥ 1.3.3", "add a login") | `GROUP BY error_code` on latest results (normalised `error_message`) |
| D12 | **Remediation queue** (summary) | Open CIS tickets, checks they cover, overdue SLA, untracked critical rules, active exceptions / expiring in 30 days | `cis_latest_result` × `grc_hd_ticket` (key) × `cis_exception` |
| D13 | **Framework impact** | Shown **locked** with the reason (see §7) until the mapping data exists | none today |

### 3.2 Rules (`cis=rules`)

A server-paged register over `cis_latest_result` grouped by rule. Columns: rule · benchmark · section · severity · level (when known) · hosts failing / applicable · trend · ticket · exception.

Facets: status, severity, section, benchmark, method, changed within N days.

The row drawer shows:
- rationale, audit steps, remediation
- the hosts failing, with "found" values (`result_summary`)
- a raise-ticket action (one ticket per rule, listing the hosts)

### 3.3 Remediation (`cis=remediation`)

A full queue: failing rules ranked by **hosts × severity weight × asset criticality**. For each: ticket state and SLA, owner, exception state. Bulk "raise ticket" (one per rule, or per rule × department). Accepted-risk list with expiry. Built on the HD ticket API that already exists.

### 3.4 Per-asset view: the asset record's Compliance tab, redesigned

| # | Block | Data source |
|---|---|---|
| P1 | Header: score ring, change vs previous scan, matched benchmark + applicable count (automated / manual), scan count and method mix ("14 times since 14 Oct · 9 agent · 4 agentless · 1 attestation"), last scan + duration, Rescan / Raise ticket / Export | `GET /compliance-plugins/asset/{id}/posture` (new): one row from `cis_asset_posture` + the latest `cis_scan_session` row. Duration is the session's wall clock (`completed_at − started_at`), **not** the sum of `duration_ms`, which adds up per-rule time. |
| P2 | Status strip: passed / failed / error / N/A / manual pending (sums to applicable) | same |
| P3 | **Section bars**: one row per section with pass %, pass/fail counts and the change | `cis_latest_result WHERE asset_id GROUP BY section` |
| P4 | **Scan runs** (v2, replaces the 12-point history): see §3.5.5–3.5.7 | `cis_scan_session WHERE asset_id` |
| P5 | **Rule table** with chips (Failed · Critical/High · Section · Changed since last scan · Has ticket) and search | `cis_latest_result WHERE asset_id`, server-paged |
| P6 | Expandable **evidence row**: found vs expected (`result_summary`), remediation, run id, evidence hash, method, previous result and date | `GET /compliance-plugins/runs/{run_id}` (exists) |
| P7 | Existing sub-tabs (Host group, Benchmark match, Manual checks) kept as secondary tabs; "Scan sessions" reads server sessions instead of 3,000 raw runs | existing endpoints |

### 3.5 v2 additions (owner feedback on v1)

#### 3.5.1 Filters: one button, one panel

- **Toolbar:** a `Filters` button with a count badge. Next to it, one removable chip per active filter, then "Clear all". Nothing else is always visible.
- **Panel:** a right-side drawer, 440 px wide, with focus trap, `Esc` to close, and focus returned to the button on close. Groups:

| Group | Filters |
|---|---|
| Search | Asset, host name, IP, rule id or title |
| What is checked | Benchmark · OS family (with counts) · benchmark section |
| Business context | Criticality (with counts) · department · environment · exclude retired assets |
| Results | Result status (passed, failed, error, N/A, manual pending) · severity · asset score band · only results that changed in the last run · has a ticket · accepted risk |
| Scanning | Scan method (agent, agentless, attestation) · period presets 7 d / 30 d / 90 d / 1 y / custom from–to · last-scan age |

- **Footer:** "Clear all", a live "N assets match" count, and "Show results".
- The match count comes from `summary?count_only=1` with the draft filters, debounced at 300 ms.
- Filters live in the URL (`?pf.*`), so a link or a saved view reproduces the page.
- **Filters that are not filled yet:** a filter whose field is filled on fewer than half the assets still shows, with a note such as "filled on 31% of assets". The same applies to department and environment.
- The per-asset rule table uses the same button + chips + drawer pattern. Its facets are status, severity, section, changed, and ticket.
- **Component:** extend `components/interactive/FilterChips` with a `FilterDrawer`. Do not add a new library.

#### 3.5.2 UI and UX rules for every card

- **Card shell:** one shell, from kit `Card`: 14 px radius, 20–22 px padding, header (title, one-line purpose, actions), body, and a footer naming the data source.
- **Sections:** cards sit under quiet section labels: Posture · Assets · Where it is weak · Act · States.
- **Tooltips:** every number and every chart mark has a tooltip (`data-tip` → one shared tooltip). The tooltip also shows on keyboard focus.
- **Keyboard:**
  - Every clickable row, cell and point takes `tabIndex=0` and opens on Enter.
  - Sortable headers set `aria-sort`.
  - The focus ring is `:focus-visible`, 2 px, brand colour.
- **Motion:**
  - Bars grow in (0.9 s, ease-out).
  - Drawers slide in (0.32 s).
  - Chips fade out when removed.
  - All of it is turned off under `prefers-reduced-motion`.
- **Four states per card**, all shown in the mockup's "States" section:
  - Loading: a skeleton in the card's real shape.
  - Never scanned: says "unmeasured, not passing" and offers a Scan button.
  - Filtered to nothing: names the filter that emptied the card and offers Edit / Clear.
  - Partial: for example, during the history backfill it shows the percentage done.
- **Colours:**
  - Only kit tokens (`T`, `SEV`).
  - Score bands: green ≥ 85, amber 55–84, red < 55.
  - Method colours: agent = brand blue, agentless = slate, attestation = violet.

#### 3.5.3 Dashboard: "Assets and their scan history" table (new D14)

Server-sorted and paged, and driven by the filter panel. There are presets: all scanned · declining · never rescanned.

| Column | Meaning | Source |
|---|---|---|
| Asset | Name, OS, criticality pill | `grc_it_assets` |
| Benchmark | Matched benchmark | `cis_asset_posture.matched_benchmark` |
| Scans | Number of scan sessions | `COUNT(*)` on `cis_scan_session` per asset |
| Last scan | Date (red when > 30 days old) + method | latest session: `started_at`, `method` |
| Latest / Previous | Score after the latest and the one before | latest two sessions' `score_after` |
| Change | Latest − previous, as a ▲ / ▼ pill; "first run" when there is only one session | derived |
| Every run's score | Sparkline, one point per session; the last point is coloured by direction | `array_agg(score_after ORDER BY started_at)` (capped at the last 30) |
| Pass · fail · error · N/A | Mini stacked bar + counts | `cis_asset_posture` |

Sortable by asset, scans, last scan, latest, previous and change. The default sort is **change ascending**, so the biggest drops come first.

#### 3.5.4 Dashboard: Biggest movers (new D15)

- Two lists: top 5 improving and top 5 declining. Each row shows start → end score, a slope line and the change.
- Window: since the previous run · 30 d · 90 d.
- **Only assets with a session inside the window count.** A stale asset never shows as "holding steady".
- Computation: the score of the last session in the window minus the score of the last session before the window starts. If there is none before the window, use the first session in the window.

#### 3.5.5 Per-asset: Scan runs (score-over-runs chart + runs table)

**Chart:** one point per session.
- Filled = full scan; hollow = partial (one-rule recheck or attestation).
- Colour = method.
- Clicking a point selects that run.

**Table:** one row per session, newest first.

| Column | Source (all from the session row, see §4.4) |
|---|---|
| Run # and full / partial | `ROW_NUMBER()` by `started_at`; `is_partial` |
| Date and time | `started_at` |
| Method | `method` (agent / agentless + integration type / attestation) |
| Triggered by | `triggered_by` mapped to a label ("Agent weekly scan", "Estate scan", "Rescan button", "Recheck 1 rule", "Manual rules answered") + user display name from `triggered_by_user_id` |
| Duration | `completed_at − started_at` ("—" for attestation) |
| Rules | `rules_checked` |
| Pass · fail · err · N/A | posture **after** the run: `passed`, `failed`, `error`, `na` |
| Score | `score_after` |
| Change | `score_after − previous session's score_after` |
| New fails / Fixed | `newly_failed`, `newly_fixed` |

#### 3.5.6 Per-asset: What changed in run N (run diff)

- **Header:** "vs run N−1 · date · method · trigger".
- **Summary tiles:** newly failing · newly passing · score change · rules checked.
- **Two lists:** newly failing (passed → failed) and newly passing (failed → passed). Each row: rule id, title, severity, transition. Show 8 rows, then "+ N more / show all".
- A partial run says "Partial run: only N rules checked" instead of an empty list.
- Also shown, as a secondary list: error ↔ pass / fail flips, because coverage changes matter.

#### 3.5.7 Per-asset: Compare two runs

- Two run pickers, defaulting to latest vs the previous full run of the **other** method. Agent vs agentless parity is then one click.
- **Left side:**
  - method, trigger, duration, rules checked
  - passed / failed / error / score, each with Δ
  - section dual bars (A above B) with Δ per section
- **Right side:** every rule whose status differs ("result in B → result in A"), paged, with an export.

#### 3.5.8 Rule drawer (opened from Fix-first, Rules page, heatmap cell, evidence row)

- **Header:** rule id, title, benchmark, section, level, runner.
- **Tiles:** failing / passing / error / N/A / new in 7 d.
- **Charts:**
  - Hosts failing over time: 90-day line. Built from the daily rollup, see §4.4.
  - Failing by criticality: bars with failing / applicable.
- **Every asset's result for this rule:**
  - Server-paged.
  - Columns: asset, result, found value (`result_summary`), since (`status_changed_at`), method.
  - Default sort: failing first, then critical first.
  - Export CSV.
- **Text:** how to fix (`remediation`) and why it matters (`rationale`).
- **Actions:** raise one ticket for all failing hosts · request exception · recheck all.

---

## 4. New and changed backend

### 4.1 New tables (migration + one-off backfill)

**1. `grc_cis_latest_result`**: one row per (tenant, asset, plugin).
- Fields: `status`, `prev_status`, `status_changed_at`, `last_run_id`, `started_at`, `method` (`agent` | `agentless` | `manual`), `benchmark`, `section`, `severity`, `error_code`.
- Upserted inside `_finalize_run`. That is the one shared path for agent, agentless and manual results, so parity holds by construction.
- Indexes: PK (tenant_id, asset_id, plugin_id); (tenant_id, plugin_id, status); (tenant_id, status, status_changed_at).
- Size: about 0.94M rows at 2,000 assets.
- Backfill: one `DISTINCT ON (asset_id, plugin_id) … ORDER BY started_at DESC` pass. `prev_status` comes from the second row.

**2. `grc_cis_asset_posture`**: one row per asset.
- Fields: `matched_benchmark`, `applicable`, `passed`, `failed`, `error`, `na`, `manual_pending`, `score`, `last_scan_at`, `method_mix`, `crit_high_failed`.
- Recomputed for one asset when its scan session settles (debounced), and nightly for all assets. This is where the "currently applicable" filter is applied, with the same code `assets-overview` uses now.

**3. `grc_cis_posture_daily`**: (tenant, day, asset_id) → passed, failed, error, na, benchmark.
- Written nightly and at scan end. About 2,000 rows per day, about 0.7M per year.
- History can be backfilled from runs because runs are immutable: replay to end-of-day state. This is an offline job, run once.

**4. `grc_cis_benchmark_sections`**: (benchmark, number, title). About 3k rows, seeded from the PDF headings (the ingest parser already walks them) and from SSG for oscap.

**5. A `cis_ref` value on oscap rules** (a column, or inside `check_definition`), filled from SSG datastream references. This gives the 5,121 Linux SCAP rules a CIS section and lets their rationale and remediation be copied from the same datastream.

**6. `grc_cis_exception`** (Phase 5): tenant, plugin_id, asset_id or NULL = all hosts, justification, approved_by, expires_at, status. Accepted failures stay **failed** in the score and are shown as "accepted". They are never counted as passed.

**7. (v2) `scan_session_id` column on `grc_compliance_plugin_runs`** (UUID, nullable, indexed):
- Set once when a scan starts, then copied onto every run row the scan creates. That covers the `scan-all` batch, the Rescan button, the agent's pending rows for one upload, a one-rule recheck, and one manual-answer save.
- Agent: the server creates the pending rows, so it stamps the id there, and `record_result` keeps it. **No agent change is needed.**
- Old rows stay NULL. The backfill assigns them a session (see table 8).

**8. (v2) `grc_cis_scan_session`**: one row per scan of one asset.
- Fields: `id` (= `scan_session_id`), `tenant_id`, `asset_id`, `started_at`, `completed_at`, `method` (`agent` | `agentless` | `manual`), `integration_type`, `agent_id`, `connection_id`, `triggered_by`, `triggered_by_user_id`, `benchmark`, `rules_checked`, `passed`, `failed`, `error`, `na`, `manual_pending`, `score_after`, `newly_failed`, `newly_fixed`, `newly_errored`, `prev_session_id`, `is_partial`, `settled`.
- **Written** when the session settles: no pending or running rows remain, or 30 minutes have passed (the stuck-row watchdog already exists). It is computed in the same debounced job that recomputes `cis_asset_posture`.
- **Indexes:** (tenant_id, asset_id, started_at DESC); (tenant_id, started_at).
- **Size:** about 2,000 assets × 1 scan a week ≈ 100k rows a year.
- **Backfill:** runs with a NULL session id are grouped per asset by a **5-minute gap on `started_at`**, the same rule `CompliancePanel.tsx` uses on the client today (`GAP_MS`). A local check of this grouping gave clean sessions that each cover the full rule set (288 / 340 / 408 / 537 rules). The heuristic is used only for history. New scans get a real id.

### 4.2 New endpoints

All under `/compliance-plugins/cis-dashboard/`, tenant-scoped, all honouring the page filters. Target times are for 2,000 assets on the 2-vCPU host.

| Endpoint | Returns | Target |
|---|---|---|
| `GET summary` | D1, D2, D4, D6 | ≤ 300 ms (reads ≤ 2,000 posture rows) |
| `GET trend?days=90` | D3, D1 sparkline | ≤ 200 ms |
| `GET by-benchmark` | D5 rows + per-asset scores | ≤ 300 ms |
| `GET heatmap?benchmark=&by=` | D7 matrix | ≤ 800 ms (one benchmark ≈ 400k rows, indexed) |
| `GET top-rules?limit=&offset=` | D8 + Rules page | ≤ 600 ms |
| `GET drift?days=` | D10 | ≤ 300 ms (index on `status_changed_at`) |
| `GET errors` | D11 | ≤ 400 ms |
| `GET results?filters&skip&limit` | server-paged `cisResults` register | ≤ 500 ms |
| `GET /compliance-plugins/asset/{id}/posture` | P1–P5 | ≤ 300 ms |
| (v2) `GET assets?sort=&dir=&skip=&limit=` + filters | D14 rows: posture + scan count, latest / previous score, change, last 30 scores | ≤ 400 ms (one window query on `cis_scan_session`) |
| (v2) `GET movers?window=prev\|30d\|90d&limit=5` | D15 | ≤ 300 ms |
| (v2) `GET rule/{plugin_id}` + `rule/{plugin_id}/assets?skip&limit&sort` | Rule drawer: tiles, by-criticality, 90-day failing-host line, paged asset list | ≤ 400 ms (index on `cis_latest_result (tenant_id, plugin_id, status)`) |
| (v2) `GET /compliance-plugins/asset/{id}/scan-runs?limit=50` | Runs chart + table | ≤ 100 ms |
| (v2) `GET /compliance-plugins/asset/{id}/scan-runs/{session_id}/diff` | Run diff lists (paged) | ≤ 300 ms |
| (v2) `GET /compliance-plugins/asset/{id}/scan-runs/compare?a=&b=` | Compare totals, sections, differing rules | ≤ 400 ms |

- **One request per widget group, cached 60 s per tenant and filter set.** The dashboard opens with 4–5 requests instead of 1 + N. This keeps the single backend process and its DB pool (20 + 20) safe.
- `assets-overview` keeps its response shape but reads `grc_cis_asset_posture`. That removes the full-history fold, and the Performance lens and risk posture get faster without changes.
- `lib/interactive/entities/cis.tsx` switches from client fan-out to `results` (server filter, sort and page).

### 4.3 Small changes

- **Ticket link.** Send `key = "cis:{asset_id}:{plugin_id}"` (per host) or `"cis-rule:{plugin_id}"` (per rule) when a ticket is created from CIS. The queue joins on it. No new table is needed.
- **Error code.** Normalise `error_message` into a short `error_code` in `_finalize_run`. Several codes already exist (`not_checked`, `agent_cannot_run_shell`, `no_connection_for_runner`).
- **Delete dead code.** Remove `compliance-overview/_cis-overview.tsx`. Make `/compliance-plugins/asset/[id]` redirect to `/assets/[id]?tab=compliance`.
- **(v2) Agent version per run.** `grc_compliance_agents.agent_version` holds only the agent's *current* version, so a run cannot tell which version produced it. Write the version into the run's `evidence_snapshot` (or the session row) at upload. Until then, the runs table shows "Agent" with no version.
- **(v2) Index on runs:** `(tenant_id, asset_id, started_at)`. The backfill and the session builder need it. Today there is no index on `started_at`.

### 4.4 (v2) Where each scan-history number comes from

All sources below are **stored today** in `grc_compliance_plugin_runs`. Runs are immutable rows: one row per rule per scan. Rows with `is_leaked` set are excluded everywhere.

| Number | Exact source today | Notes |
|---|---|---|
| Scan count per asset | Number of sessions: today by the 5-minute gap on `started_at` per `asset_id`; after table 8, `COUNT(*)` on `cis_scan_session` | The client already does the gap grouping over up to 3,000 raw rows (`listRuns limit 3000`). It moves to the server. |
| Session start / end / duration | `MIN(started_at)`, `MAX(completed_at)` over the session's rows | `completed_at` is NULL on rows still pending or running (360 local rows, 340 of them pending/running). Those sessions show as "in progress". |
| Method | `executed_by_agent_id IS NOT NULL` → agent; else `connection_id` → agentless, with the integration type from the connection; plugin `runner_type = 'manual'` → attestation | A mixed session (agent + manual rows) is labelled by its majority and flagged |
| Triggered by | `triggered_by` ('scan_all', 'manual', 'agent', 'soc2_automation') + `triggered_by_user_id` → `grc_users` name | There is no "scheduled" value. Agent weekly scans arrive as 'agent'. |
| Rules checked | `COUNT(DISTINCT plugin_id)` in the session | `is_partial` = rules_checked < 50% of the applicable count |
| Pass / fail / error / N/A **in** the run | `COUNT(*) FILTER (WHERE status = …)` in the session (N/A = 'skipped') | What the run itself returned |
| Pass / fail / error / N/A **after** the run, and `score_after` | For each applicable `plugin_id`: its latest status at or before the session's end (carry forward), restricted to the asset's matched benchmark + manual rules; score = passed ÷ (passed + failed) | Carry forward makes partial runs (one-rule recheck, attestation) score correctly: unchanged rules keep their last result. Same rule set as `assets-overview` today. |
| Newly failed / newly fixed (run diff) | For each `plugin_id` in session N: its status in N vs its latest status **before** N started (`DISTINCT ON (plugin_id) … WHERE started_at < N.started_at ORDER BY started_at DESC`). passed→failed = newly failed; failed→passed = fixed | Uses the existing index `ix_plugin_run_plugin_asset`. The diff endpoint computes the lists on demand; only the counts are stored. |
| Compare two runs | Status per `plugin_id` after A vs after B (carry-forward as above), joined on `plugin_id` | Sections come from `grc_cis_benchmark_sections` (table 4) |
| Found value in a diff row | `result_summary` of the run row, e.g. "(current value: …; CIS expects: …)" | Already stored on every row |
| Rule drawer, per-asset list | `cis_latest_result WHERE plugin_id = …` (table 1) | Before table 1: `DISTINCT ON (asset_id)` over that rule's runs, using the same index |
| Rule drawer, 90-day failing-host line | `cis_posture_daily` cannot answer this (it is per asset, not per rule) → add a small **`grc_cis_rule_daily`** (tenant, day, plugin_id, failing, applicable), written by the same nightly job | Or compute on open from that rule's runs (one rule ≈ 2,000 assets × 90 days); fine for a drawer. Start with on-demand, add the table only if it is slow. |
| Movers | `score_after` of the last session in the window − `score_after` of the last session before the window | From table 8 |

---

## 5. Build phases

| Phase | Scope | Effort |
|---|---|---|
| 0 | Tables 1–2, upsert in `_finalize_run`, backfill script, a parity test (new numbers = `assets-overview` numbers on fixtures), indexes | 3–4 days |
| 1 | `summary`, `by-benchmark`, `top-rules`, `errors`, `results` endpoints; new Dashboard (D1, D2, D4, D5, D6, D8, D9, D11); server-paged drill register | 4–5 days |
| 2 | Table 3 + history backfill; `trend`, `drift`; D3, D10, sparklines | 3 days |
| 3 | Table 4 + oscap `cis_ref` backfill from SSG; `heatmap`; D7; section bars on the asset view | 3 days |
| 4 | Per-asset Compliance tab redesign (P1–P7); redirect of page D | 3–4 days |
| 4b (v2) | `scan_session_id` column + stamping in `scan-all` / rescan / agent pending rows / manual save; table 8 + backfill; `assets`, `movers`, `scan-runs`, `diff`, `compare` endpoints; D14, D15; Scan runs chart + table, run diff, compare; a parity test (session score = the asset's posture score after its latest session) | 5–6 days |
| 4c (v2) | Filters panel (`FilterDrawer` + chips, URL state, live match count) used on the dashboard and the asset rule table; rule drawer + `rule/{plugin_id}` endpoints; the four card states | 3 days |
| 5 | Ticket key + Remediation page + D12 | 2–3 days |
| 6 | Exceptions table, API, UI | 3 days |
| 7 | Framework mapping. **Blocked on data**, see §7. | 5+ days after the data exists |

Phases 0–4 deliver the v1 "rich dashboard": about 16–19 working days. With the v2 phases 4b and 4c it is about **24–28 working days**. 4b depends on Phase 0 (posture rules) and on table 4 for the compare section bars. 4c can run in parallel with Phase 2. Each phase follows the release flow: local proof → CAIVA live → universal → the bank kit.

---

## 6. Risks

1. **Number drift.** The new tables must give exactly the same pass % as today (asset card, Performance lens, risk-posture CIS weight). Mitigation: the Phase 0 parity test, and `assets-overview` kept as the reference until it is switched over.
2. **Superseded benchmarks.** Latest results from an old benchmark must stay out of the score. Mitigation: `cis_asset_posture` uses the same strict-matcher applicable set as today. The heatmap and rules read only rows whose `benchmark` = the asset's matched benchmark.
3. **Write cost.** One extra upsert per run inside `_finalize_run`, which already writes the run, the cascade and the audit log. This is small. Posture recompute is debounced per asset, not per run.
4. **Backfill time.** History replay for `cis_posture_daily` can take minutes on a large database. Run it as an offline script, batched by asset, never on request.
5. **Single backend process.** Every dashboard query must be one SQL statement with a 60 s cache. No per-asset loops.
6. **Empty business fields.** Department and environment are mostly empty, so those views hide until filled. Criticality is the default grouping.
7. **File size rule.** The new dashboard is split into widget files (< 400 lines each). The 1,674-line `CompliancePanel.tsx` is split as part of Phase 4.
8. **Public repo.** No customer or bank names in seed data, fixtures, docs or the mockup.
9. **(v2) Session grouping of old history.** The 5-minute gap can merge two scans started less than 5 minutes apart (one local asset had scans about 6 minutes apart, close to the limit), and a very slow scan could split. This affects only backfilled history. Mitigation: new scans carry a real `scan_session_id`, and backfilled sessions are marked `inferred` in the UI tooltip.
10. **(v2) Score-after cost.** Carry-forward per session is a window query over that asset's runs. It is computed once when a session settles and stored, never per page view.

---

## 7. What is NOT possible with today's data

| Wanted | Why not | What would unlock it |
|---|---|---|
| Framework impact (ISO 27001, NIST CSF, PCI DSS, local regulator frameworks) per failing rule | `grc_plugin_control_mappings` has **0 rows**. `cis_controls_json` is filled on **4 of 31,553** rules. The PDF parser's regex is not picking up the "CIS Controls" block. | Fix `extract_cis_controls` and re-parse the 169 PDFs (this gives CIS Controls v8 ids per rule). Then load the published CIS Controls v8 → ISO/NIST/PCI crosswalks. Regulator frameworks need their own control mapping through normalised controls. |
| Section names | Not stored. Library labels read "Section 18". | Table 4 (Phase 3) |
| Sections, rationale and remediation for Linux (oscap) rules | 5,121 oscap rules have no CIS number, no rationale and no remediation | SSG backfill (Phase 3) |
| L1 / L2 profile split | `level` is known for only 18% of rules (Windows mostly) | Re-parse PDFs. Until then, show level only where known; no estate split. |
| Trend before the first snapshot | — | Backfilled from run history (immutable), so it is possible; only the replay cost applies |
| Exceptions / accepted risk per rule × asset | No such table | Table 6 (Phase 6) |
| Remediation status per finding | Tickets are not linked | Ticket `key` (Phase 5) |
| Business-unit view | `department` is empty on most assets | Data entry or import, not code |
| MITRE ATT&CK view | Only 224 rules carry techniques | Same PDF re-parse |
