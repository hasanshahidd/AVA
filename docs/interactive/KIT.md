# The interactive kit

Everything that shows data becomes a control: **click = drill**, **Ctrl/⌘/Shift+click = cross-filter the page**,
**right-click / Shift+F10 / "⋯" = context menu**, **hover = peek**, and all of it lives in the URL.

- Code: `grc-frontend/src/components/interactive/` (components) and `grc-frontend/src/lib/interactive/` (state, entities, API).
- Import everything from one place: `import { Drill, TileMenu, … } from '@/components/interactive'`.
- Working reference: Performance → "Vulnerability exposure" (`dashboard/_components/lenses.tsx`, `VulnExposure`)
  and the Vulnerability Register (`vulnerabilities/_workspace/VulnsWorkspace.tsx`).
- Already mounted for every page: `<InteractiveRoot>` in `app/(dashboard)/layout.tsx` (drill state, page
  cross-filter, the Drill Drawer, the floating menu and peek card, the CSS). **Never mount these yourself.**

Contents: [1 Recipe: make a tile interactive](#1-recipe-make-a-tile-interactive) ·
[2 Add an entity](#2-add-an-entity) · [3 URL filters on a register](#3-add-url-filters-to-a-register-page) ·
[4 SmartSearch](#4-add-smartsearch-to-a-card-or-table) · [5 Reference](#5-reference) ·
[6 URL parameters](#6-url-parameters-and-data-attributes) · [7 Backend](#7-backend) · [8 Pitfalls](#8-pitfalls) ·
[9 Verify](#9-verify-your-work) · [10 Download, print, customize](#10-download-print-customize)

---

## 1. Recipe: make a tile interactive

A **datum** is one mark on a tile (a row, a bar segment, a cell). Give each datum the `filters` it stands for;
the kit does the rest.

Real before / after — the "Findings by severity" tile:

```tsx
// BEFORE (static)
const parts = sevParts(f.by_severity);                       // { key, label, n, c }
<Card title="Findings by severity" sub={plural(f.open, 'open finding')} href="/vulnerabilities" ctaIcon>
  <StackBar parts={parts} label="Open findings by severity" />
  <PartLegend parts={parts} total={f.open} fill />
</Card>
```

```tsx
// AFTER (every segment and every row drills, cross-filters, peeks, has a menu)
import { StackBar, LegendRows, TileMenu, type Datum } from '@/components/interactive';

const sev: Datum[] = SEV_ORDER.map((s) => ({
  key: s, label: SEV[s].label, n: f.by_severity[s] ?? 0, c: SEV[s].c,
  filters: { severity: s },                                   // <- the only new information
}));
<Card title="Findings by severity" sub={plural(f.open, 'open finding')} href={registerHref} ctaIcon
      menu={<TileMenu entity="findings" title="Findings by severity" />}>
  <StackBar entity="findings" parts={sev} label="Open findings by severity" />
  <LegendRows entity="findings" parts={sev} total={sevTotal} fill />
</Card>
```

Anything the ready-made charts do not cover — wrap it in `<Drill>`:

```tsx
<Drill entity="findings" filters={{ severity: 'critical', age: '8..30' }} count={n} label="Critical, 8–30 days" variant="cell">
  {n}
</Drill>
```

### Make the tile react to the page cross-filter

```tsx
const pf = usePageFilters();
const filtered = useQuery({
  queryKey: ['idash', 'findings-summary', pf.filters],
  queryFn: () => findingsSummary(pf.filters),                 // your entity's "counts under filters" call
  enabled: pf.active, placeholderData: keepPreviousData,
});
const f = pf.active ? filtered.data?.findings : q.data?.findings;   // unfiltered: keep your existing query
// once per page (or per filtered block), in a plain block wrapper right before the tiles:
<div><FilterChips entity="findings" label="Page filtered by" floating /> …tiles… </div>
```

### The count rule (read this before wiring any number)

> The number on an element **must equal** the drawer total for *(page filters, overridden by that element's
> `filters`)* — and the register total behind "Open in register".

- `<Drill>` builds its target as `merge(pageFilters, datum)`: the datum's keys win.
- So a number must be counted **with the filter on its own dimension lifted**. Example: page filtered to
  `severity=critical`; the "High" row still shows 36 (not 0) and drills to 36. That is why tiles keep showing
  every value of their own dimension, with the selected one highlighted and the rest dimmed — and why
  Ctrl+click can add a second value. `GET /vuln-management/vulnerabilities/summary` returns exactly these
  *faceted* numbers. Do the same for your entity (see §7).
- Pass `count` to every `<Drill>`; then check it with the script in §9.

---

## 2. Add an entity

An entity is "a kind of record a number can drill into". All 14 are **already registered** in
`src/lib/interactive/entities/index.ts`; `findings` and `assets` are implemented, the rest are stubs:
`hosts`, `riskAssets`, `pentestRuns`, `pentestFindings`, `advisories`, `agents`, `connectors`, `reports`,
`packages`, `services`, `cisRules`, `users`.

**Edit only your own file** (`entities/<key>.tsx`): replace `export default stubEntity(...)` with a real
`EntityDef`. Do not touch `index.ts`. Need a key that is not there? Add it to `EntityKey` in `types.ts` and to
`index.ts` — a two-line change; say so in your report.

1. Copy `findings.tsx` (server-side filters + total) or `assets.tsx` (small list filtered in the browser).
2. Fill the contract (`entities/types.ts`):

| Field | Meaning |
|---|---|
| `key`, `label`, `plural` | `'hosts'`, `'discovered host'`, `'discovered hosts'` (lower case) |
| `implemented: true` | stubs are `false`: `<Drill>` then renders plain content |
| `registerPath`, `toRegisterUrl(filters, {q, sort})` | use `registerUrl(path, filters, opts, extra)` → `/x?f.key=value` |
| `fetch(filters, {skip, limit, sort, q, matchOn})` → `{ rows, total }` | `total` on the **same basis as the tiles** |
| `groups(filters, groupBy, {q, matchOn})` → `[{ key, label, count }]` | optional; powers drawer "Group by" and the peek mini-chart. `key` must be the filter value that selects the group |
| `columns` | `{ key, label, width?, align?, sort?, render(row, {q}), text(row) }` — `text` feeds CSV; use `<Mark text q>` in `render` |
| `rowKey`, `rowHref`, `rowDrill` | row click → `rowDrill(row)` (one level deeper) if it returns a target, else `rowHref` |
| `facets` | `{ key, label, type: 'enum'|'bool'|'range'|'text'|'date', options?, unit?, trueLabel?, falseLabel? }` |
| `groupBys`, `searchFields`, `defaultSort`, `title(filters)` | pivot keys, "Match on" list, default sort, drawer title wording |

3. Put the API call in **your own file** under `src/lib/interactive/` (never `src/lib/api.ts`). Careful:
   `vulnManagementApi.vulnerabilities.getAll` and friends in `api.ts` have a **param allow-list** — unknown
   params are silently dropped. Call `apiClient.get(...)` directly, as `lib/interactive/api.ts` does.
4. Filter values are URL-shaped strings (`lib/interactive/filters.ts`):

| Kind | Looks like | Helpers |
|---|---|---|
| list (OR) | `critical,high` | `enc.list([...])`, `dec.list(s)`, `dec.include(s)` |
| excluded | `!info,!low` | `dec.exclude(s)` |
| range (inclusive, open ends allowed) | `8..30`, `..7`, `91..` | `enc.range(min, max)`, `dec.range(s)` → `{min?, max?}` |
| bool | `1` / `0` | `enc.bool(b)`, `dec.bool(s)` |
| text | anything else | — |

Only `enum` facets multi-select on Ctrl+click and support "Exclude this"; `bool` excludes to the opposite value.

---

## 3. Add URL filters to a register page

Two namespaces, so "Open in register" works from any drawer and the register keeps its own controls:

- `?f.<facet>=` — the entity's facet filters (what `toRegisterUrl` writes). Send them to the **server**.
- `?r.<key>=` — the register's own local controls (column funnels, sort). Apply them in the browser.

```tsx
import { useUrlFilters } from '@/lib/interactive/useUrlFilters';
import { FilterChips, SavedViews } from '@/components/interactive';

const f = useUrlFilters('f');                                   // drill filters
const list = useQuery({ queryKey: ['hosts', f.filters], queryFn: () => listHosts(f.filters, { skip: 0, limit: 10000 }) });

const r = useUrlFilters('r');                                   // replaces useState for local filters
const sev = r.text('sev');
const setSev = (v: string) => r.set('sev', v || null, 'replace');   // 'replace' = no history entry

{f.active && (
  <FilterChips entity="hosts" filters={f.filters} onRemove={(k) => f.set(k, null)} onClear={() => f.clear()}>
    <b data-register-total={rows.length}>{rows.length}</b> hosts
  </FilterChips>
)}
<SavedViews scope="hosts.register" current={{ f: f.filters, r: r.filters }}
            onApply={(p) => updateUrl((u) => { writeNs(u, 'f', p.f ?? {}); writeNs(u, 'r', p.r ?? {}); })} />
```

- Clicks: `set(k, v)` (push → browser Back undoes). Typing: `set(k, v, 'replace')`.
- Print the total in an element with `data-register-total` — the verification script reads it.
- If the page opens on another pane/tab by default, switch to the list when the URL carries `f.`/`r.` keys
  (see `VulnsWorkspace`), and have `toRegisterUrl` add the fixed param (`{ pane: 'reg' }`).

---

## 4. Add SmartSearch to a card or table

One controlled component over `{ q, matchOn, filters }`.

**URL-bound** (registers) — state in `?f.q`, `?f.match`, `?f.<facet>`:

```tsx
const [s, setS] = useUrlSmartSearch('f');
<SmartSearch entity="findings" value={s} onChange={setS} />
// s.q -> server search, s.matchOn -> fields, s.filters -> facet filters
```

**Local** (cards, small tables, sub-tables inside an asset such as hardware / installed packages):

```tsx
const FACETS: Facet[] = [{ key: 'arch', label: 'Architecture', type: 'enum', options: [{ value: 'x64', label: 'x64' }] }];
const FIELDS = [{ key: 'name', label: 'Name' }, { key: 'version', label: 'Version' }, { key: 'vendor', label: 'Vendor' }];
const [s, setS] = useState(EMPTY_SEARCH);
const shown = useMemo(() => applySmartSearch(rows, s, FACETS, {
  fields: FIELDS.map((f) => f.key),
  text: (row, field) => row[field],                 // feeds the text search
  value: (row, key) => row[key],                    // feeds the facet filters
}), [rows, s]);
<SmartSearch facets={FACETS} searchFields={FIELDS} value={s} onChange={setS} placeholder="Search packages…" />
{shown.map((p) => <td><Mark text={p.name} q={s.q} /></td>)}
```

`/` focuses the most recently mounted box (the drawer's box wins while it is open; pass `slash={false}` on
secondary boxes). Typing is debounced 200 ms before `onChange`.

---

## 5. Reference

### Components (`@/components/interactive`)

| Export | Props (★ = required) | Notes |
|---|---|---|
| `<Drill>` | ★`entity`, `filters` (the datum), `count`, `label`, `title`, `variant` `'row'|'cell'|'mark'|'text'|'none'`, `as` (default `'button'`; any tag incl. `li`, `span`, SVG `path`), `scope` `'page'|'none'`, `actions: MenuItem[]`, `more`, `peek`, `disabled`, `className`, `style`, `data-*` | The whole interaction language. Inside the drawer a click pushes one level. `count={0}` still drills (honest empty state). `more` shows a hover "⋯". `actions` = your module actions (Create ticket, Assign…) appended to the menu. |
| `<TileMenu>` | `entity`, `filters`, `title`, `actions` | The tile's "⋯": View as table · Focus · Copy link · Download (image, CSV, Excel, PDF) · Copy image · Print · Customize · Hide (§10). Without `entity` (a tile with no record list) it still offers image, data as shown, PDF, print, customize. Focus expands the nearest `[data-tile]` ancestor (the dashboard `<Card>` has it; add `data-tile` to your own card). Dashboard `<Card>` takes it as `menu={…}`. |
| `<FilterChips>` | `entity`, `filters`, `onRemove`, `onClear`, `label`, `floating`, `children` | No `filters` → the page cross-filter. `floating` = sticky pill with no layout height. |
| `<SmartSearch>` | ★`value`, ★`onChange`, `entity` *or* `facets` + `searchFields`, `placeholder`, `slash`, `chips`, `children` | `children` = extra controls on the right of the bar. |
| `<Mark>` | `text`, `q` | Highlights matches. `matches(q, ...strings)` is the same test as a function. |
| `<SavedViews>` | ★`scope`, ★`current`, ★`onApply`, `align` | `current` = any JSON ≤ 8 KB. Lists own + shared views; owner can share / delete. |
| `<StackBar>` | ★`entity`, ★`parts: Datum[]`, ★`label`, `height` | 100 % stacked bar. |
| `<LegendRows>` | ★`entity`, ★`parts`, ★`total`, `fill` | key · label · count · share. |
| `<StatRows>` | ★`entity`, ★`rows: Datum[]`, `fill` | label · value · share (`Datum.of` = denominator). |
| `<BarList>` | ★`entity`, ★`rows`, `max`, `color`, `labelWidth`, `stacked`, `fill` | labelled bars. |
| `<HeatGrid>` | ★`entity`, ★`rows: GridRow[]`, ★`cols: GridCol[]`, ★`value(row, col)`, ★`caption`, `corner`, `totalLabel`, `cellTitle` | every cell, row header, row total and column header drills. `GridRow.total` / `GridCol.total` override the sums (needed under a cross-filter). |
| `<Donut>` | ★`entity`, ★`parts`, ★`label`, `size`, `thickness`, `center` | SVG at 1:1; each slice a `<Drill as="path">`. |
| `<FindingsNum>` (`@/components/interactive/FindingsNum`) | ★`n`, ★`filters`, ★`label` | A findings number counted by some other query (a stamped report count, a legacy dashboard field). It asks the summary for the total behind `filters` and becomes a `<Drill>` only when that total equals `n`; otherwise it stays plain and its tooltip says by how much. |
| `<Breadcrumbs>` | ★`items: { label, onClick? }[]` | The drawer uses it; reusable. |
| `<ContextMenu>` | ★`x`, ★`y`, ★`items: MenuItem[]`, ★`onClose` | Usually opened via `useOverlays().showMenu(x, y, items)`. `MenuItem = { label, onSelect, icon?, hint?, disabled?, danger?, checked? } | { separator: true }`. |
| `<PeekCard>` | ★`x`, ★`y`, ★`target`, `count`, `hint` | Usually via `useOverlays().showPeek(...)`. |
| `<DrillDrawer>`, `<InteractiveRoot>` | — | Mounted once in the layout. |

`Datum = { key, label, n, filters, c?, node?, hint?, of?, value?, title? }`.

### Hooks and helpers

| Export | What it gives |
|---|---|
| `useDrill()` | `stack`, `top`, `open(target)`, `push(target)`, `back()`, `close()`, `goTo(i)`, `replaceTop(target)`, `linkFor(target)`. Target = `{ entity, filters, title? }`. |
| `usePageFilters()` | `filters`, `active`, `toggle(datum, multiKeys?)`, `exclude(key, value, isBool?)`, `remove(key)`, `clear()`, `selection(datum, multiKeys?)` → `'selected'|'dimmed'|null`. |
| `useUrlFilters(ns)` | `filters`, `active`, `set(k, v|null, mode?)`, `patch({...}, mode?)`, `replaceAll(f, mode?)`, `clear(mode?)`, `list(k)`, `range(k)`, `bool(k)`, `text(k)`. `mode` = `'push'` (default) | `'replace'`. `updateUrl(edit, mode)` for several namespaces at once. |
| `useUrlSmartSearch(ns)` | `[state, setState]` for `<SmartSearch>` bound to the URL. `applySmartSearch(rows, state, facets, get)` filters locally. |
| `useOverlays()` | `showMenu(x, y, items, label?)`, `showPeek(x, y, target, count?, hint?)`, `hidePeek()`. Viewport pixels. |
| `useDrillMenu()` / `useDrillTarget(entity, filters, scope?)` | The default menu items / the target a `<Drill>` would build — for controls you cannot wrap. |
| `useRechartsDrill(entity, datum => filters)` | `{ bar, pie, cell, dot, act }` click props for recharts marks (non-zoomed pages only, see §8). |
| `exportEntityCsv(entity, filters, {q, matchOn, sort, name})` | Fetches **every** matching row (500 a request, cap 10,000) and downloads a CSV (formula-injection safe). `toCsv`, `downloadText` for custom exports. |
| `getEntity(key)`, `ENTITIES`, `titleFor(entity, filters)`, `chipsFor(entity, filters)`, `valueLabel(facet, value)`, `registerUrl(...)`, `stubEntity(...)` | Registry and wording. |
| `enc`, `dec`, `clean`, `merge`, `without`, `encodeTarget`, `parseTarget` | Filter and target codecs (pure; `filters.selfcheck.mjs` covers them). |
| `findingsSummary(filters, groupBy?)`, `listFindings(filters, opts, extra?)`, `findingsParams(filters)`, `savedViewsApi` | `@/lib/interactive/api`. |
| `T`, `SEV`, `SEV_ORDER`, `sevOf`, `nfmt`, `alpha`, `inkOn(hex)`, `utc`, `focusRing` | `@/lib/interactive/tokens`. `inkOn` picks a readable text colour for a solid tile. |

### Keyboard

`Tab` reaches every `<Drill>` · `Enter`/`Space` drill · `Ctrl+Enter` cross-filter · `Shift+F10` context menu ·
`Esc` close (menu → popover → drawer → focus mode) · `Backspace` / `Alt+←` up one drill level ·
`/` focus search · `Ctrl/⌘+K` dispatches the window event `idash:global-search` (`GLOBAL_SEARCH_EVENT`);
the global search palette should listen for it and call `event.preventDefault()`.

---

## 6. URL parameters and data attributes

| Param | Owner | Example |
|---|---|---|
| `drill` | drill stack, items joined by `|` | `drill=findings:age=8..30;severity=critical` · two levels: `…|findings:asset=304` · optional title after `~` |
| `d.q` `d.match` `d.sort` `d.group` `d.p` | the open drawer (search, match-on, sort, group-by, page) | `d.sort=-cvss&d.group=asset` — reset when the stack changes |
| `pf.<facet>` | page cross-filter | `pf.severity=critical,high&pf.assessment=!vulnerability_scan` |
| `f.<facet>`, `f.q`, `f.match` | register filters ("Open in register") | `/vulnerabilities?pane=reg&f.severity=critical&f.age=8..30` |
| `r.<key>` | a register's own local controls | `r.sev=high&r.sort=cvss&r.dir=asc` |

Target string = `<entity>:<key>=<value>;<key>=<value>` with **keys sorted**; inside a target only
`%` `~` `;` `|` `=` are escaped. The same string is the `data-drill` attribute.

| Attribute | On | Value |
|---|---|---|
| `data-drill` | every `<Drill>` | the datum: `findings:age=8..30;severity=critical` |
| `data-drill-target` | every `<Drill>` | the full target (page filters merged in) |
| `data-drill-count` | every `<Drill>` with `count` | the number shown |
| `data-selected` / `data-dimmed` | `<Drill>` | cross-filter state |
| `data-drill-drawer`, `data-drill-total` (+ `data-loading` while fetching), `data-drill-row`, `data-drill-group`, `data-drill-state`, `data-open-register` | the drawer | |
| `data-filter-chips`, `data-chip="<key>"`, `data-chips-clear` | `<FilterChips>` | |
| `data-tile` / `data-tile-menu` / `data-tile-focus` | tile card / its "⋯" / while focused | |
| `data-register-total` | a register's row count | you add it |
| `data-smart-search`, `data-match-on`, `data-saved-views` | search / views | |

---

## 7. Backend

**Findings** — `GET /vuln-management/vulnerabilities` (permission `vulnerabilities:vulnerability_register:view`):

| Param | Meaning |
|---|---|
| `distinct=true` | **dashboard basis**: one row per distinct finding (`dedup_key`), real findings only, inventory only. Required for totals that match Performance tiles. |
| `severity` | csv, `!` excludes: `critical,high` · `!info` |
| `age_min`, `age_max` | whole days since `discovered_at`, inclusive |
| `kev`, `has_cve`, `has_exploit`, `internet_facing` | booleans |
| `epss_min` | 0–1 |
| `assessment` | csv of `vulnerability_scan`, `web_application_scan`, `penetration_test` |
| `source` | csv of raw sources; `manual` = none |
| `asset` | csv of asset ids; `none` = no linked inventory asset |
| `department_id` | findings routed to a department |
| `first_from` `first_to` `resolved_from` `resolved_to` | first detected / resolved window (ISO date or datetime) |
| `department`, `cve` | csv of department ids / exact CVE ids; `none` = unrouted / no CVE |
| `overdue`, `exception`, `ai_pentest` | booleans |
| `family` | `;`-separated plugin families (finding type); `uncategorized` = none |
| `priority` | csv of contextual-priority tiers `critical,high,medium,low,unscored` (composite_priority >= 9 / 7 / 4) |
| `scope`, `ids`, `analysable` | CTEM scope id (its assets' findings) · csv of vulnerability ids · carries a CVE / CWE / CVSS vector |
| `first_scan`, `last_scan` | scan job id: findings on that run's asset FIRST detected / LAST seen inside the run's window (`run_filters.py`); another tenant's job → 404 |
| `report` | uploaded vulnerability report id: findings imported from it; another tenant's report → 404 |
| `reach` | csv of `reachable,undeterminable,severed,not_calculated` (attack-path buckets; inside `scope` = that scope's Prioritise counters); unknown bucket → 400 |
| `assignee`, `mitigated`, `epss_band` | csv of user ids / `none` · bool · csv of `very_high,high,moderate,low,negligible,unscored` (also `group_by` keys) |
| `search`, `search_in` | text; fields csv of `title,cve_id,vuln_id,affected_host,asset` |
| `sort` | whitelist: `created_at discovered_at severity cvss epss priority title status due_date cve id`, `-` prefix = descending; anything else → 400 |
| `skip`, `limit` | paging |

The matching total comes back in the **`X-Total-Count`** response header (all modes).
`GET /vuln-management/vulnerabilities/summary` takes the same facets plus `group_by`
(`severity age assessment source status asset department cve family priority`) and returns `{ total, findings, groups? }` — `findings` has the
shape of `/exec-dashboard/summary`'s `findings` plus `by_age`, **faceted** (§1 count rule); `groups` is strict.

One basis for everything: `backend/grc/modules/vuln_management/finding_basis.py` (`load_basis`,
`match_findings`, `faceted_summary`, `group_counts`). `/exec-dashboard/summary` reads it too, so the tile
numbers and the list totals cannot drift. `tests/test_finding_basis.py` checks every tile cell against the matcher.

**For your module** follow the same shape: one function that returns the rows being counted, one pure matcher
for the facets, and both the tile numbers and the list total computed from them. Whitelist every sort and
group key; never build SQL from input; keep tenant scoping and the neighbouring permission dependency.

**Saved views** — `/ui/saved-views` (any signed-in tenant user; table `grc_ui_saved_views`, created by `create_all`):
`GET ?scope=` (own + shared in the tenant) · `POST {scope, name, payload, is_shared}` · `PUT /{id}` · `DELETE /{id}`
(owner only; others get 404). Scope pattern `[A-Za-z0-9_.:/-]{1,120}`; payload ≤ 8 KB; 50 views per user per scope.

---

## 8. Pitfalls

1. **CSS `zoom: 0.8` wrappers** (Performance, the vulnerability workspace): recharts text blurs there — use
   the kit's HTML charts. The drawer, menu and peek are portalled to `<body>` and positioned in viewport pixels,
   so they are never scaled or clipped; do the same for anything floating (`useOverlays`). Never counter-zoom.
2. **Count basis.** Read how the tile's number is computed *before* wiring its drill. Findings on the dashboard
   are distinct by `dedup_key` and include every template; the plain list is raw rows and the standard register
   hides non-general templates — locally that is 1,124 vs 1,296 vs 206. Always drill with `distinct=true`.
   Per-asset counts are a third basis: an asset row's `open_findings` is a per-asset distinct fold, while the
   findings filter `asset=<id>` counts inventory links on the dashboard basis — equal for managed / EASM assets,
   but an **uncredentialed sweep host is not inventory there** (locally asset 296: 104 vs 0). The `assets` entity
   therefore only row-drills where the two agree; give per-asset drills their own basis before wiring them.
3. **Finding age** is days since `discovered_at` (the tile says "first detected"), buckets `≤7 · 8–30 · 31–90 · ≥91`.
   The first bucket is open-ended (`..7`) because future-dated rows count there; "90+" is `91..`.
4. **Own-dimension rule** (§1): a number that applies the filter on its own key will disagree with its drawer.
5. **`api.ts` allow-lists** silently drop params it does not know — call `apiClient` from your own file.
6. **First compile** of a route in `next dev` takes 1–2 minutes; the **backend takes 2–3 minutes to restart**
   and does not reload. Batch backend edits, and wait for `/health` before testing.
7. **A local `from sqlalchemy import func` inside a branch** of a long endpoint makes `func` a local for the
   whole function (UnboundLocalError elsewhere). It bit `list_vulnerabilities` once.
8. **keepPreviousData**: while a filtered query refetches, the old number is still on screen. The kit marks it
   (`data-loading`, `aria-busy`, dimming); scripts must wait for those to clear before comparing counts.
9. **`<Drill>` renders a `<button>` by default.** Do not nest it inside another button/link. In tables put it
   *inside* the `<td>` (keeps table semantics) rather than `as="td"`.
10. **`<FilterChips floating>`** must sit in a plain block wrapper before the content it filters; as a direct
    grid/flex child it costs one gap and the page jumps under the cursor.
11. **Zero is still a control.** `count={0}` drills to the empty state ("No findings match" + "Clear filters").
12. `useSearchParams` follows `history.pushState/replaceState` (Next ≥ 14.1). Always write through
    `useUrlFilters` / `updateUrl`; a hand-rolled `router.push` re-runs the route and loses scroll.

---

## 9. Verify your work

```bash
# pure helpers
node grc-frontend/src/lib/interactive/filters.selfcheck.mjs
# backend basis + saved views
cd backend && SESSION_SECRET=x python -m pytest tests/test_finding_basis.py -q
# every data-drill element: number shown == drawer total (== register total with --register)
node C:/Users/HP/idash-tools/flows/base-counts.mjs [--pf "pf.severity=critical"] [--register]
```

`base-counts.mjs` is the template for your own check: collect `[data-drill]` in your section, click each, wait
for `[data-drill-total]` without `data-loading`, compare with `data-drill-count`.

---

## 10. Download, print, customize

Built once in the kit; a page gets all of it by using `<TileMenu>`, the kit charts and `data-tile` on its
cards. **Do not build export or print buttons on a page.** Showcase with one tile of every chart kind: `/kit-demo`.

### What is automatic (nothing to write)

| Where | What the viewer gets |
|---|---|
| Top bar of every page (`<PageTools>`, slotted into the header) | **Download ▾**: Exactly what I see (PNG / copy) · Whole page as image · Whole page as PDF (an open drill-down is added) · …+ every tile's rows · All tiles' data as one Excel workbook (one sheet per tile) · Print page (exact · with rows · ink-saving). **Customize**: layout edit mode. **Views**: saved customisation. |
| Every tile's "⋯" (`<TileMenu>`) | Download image (PNG, 2x) · Copy image · Download CSV · Download Excel · Download PDF · Print · Customize… · Reset this tile · Hide tile |
| Every tile, whatever its size: right-click, and the small tiles' hidden “⋯” (`<AutoTiles>`) | The tile's own menu at the pointer on **right-click anywhere on a `data-tile`** (the page's `<TileMenu>` or the one the kit added). A tile under 220 x 96 px (a KPI tile, a one-line strip) carries no resting “⋯”: it appears **on hover and on keyboard focus** (top-right corner, bottom-right when the top one is in use; keyboard focus only when both are). A small tile's menu takes its record list from its **headline number** (the drill drawn in the largest type), so View as table and CSV / Excel with all rows are there too. Inside a tile, a drill element (`data-drill`, chart marks included) keeps its own right-click menu, a link / field / selected text keeps the browser's, and Shift + right-click always gives the browser's. |
| Drill Drawer toolbar (`<DrawerTools>`) | Image of the panel · Copy image · CSV · CSV of the groups (when grouped) · Excel · PDF · Print · Drill path as Excel pack · Drill path as PDF pack |
| Ctrl+P / File → Print on a page with tiles | The exact page (and an open drill-down), not a clipped app shell |
| Bottom-right toasts | Progress with a row counter, **Cancel**, the reason of a failure + **Retry**, the saved file name |

### How a page opts in

```tsx
<section data-tile aria-label="Findings by severity">      {/* the card: data-tile + a title (aria-label, or data-tile-title) */}
  <h2>Findings by severity</h2>                             {/* first h2/h3/h4 (or [data-tile-title]) is what "rename" edits */}
  <TileMenu entity="findings" title="Findings by severity" />   {/* the "⋯"; omit `entity` when there is no record list */}
  <StackBar entity="findings" parts={sev} label="…" />      {/* kit charts: form / sort / top-N / legend / values apply by themselves */}
  <LegendRows entity="findings" parts={sev} total={n} />
</section>
```

- `data-tile` alone (no `<TileMenu>`) is enough for: page image / PDF / print, layout edit (move, resize, hide) and a
  sheet in the page workbook (the values shown on the tile). KPI links use `data-tile data-tile-title="…"`.
- Tiles that are direct children of the same grid / flex container form one **row group**; a tile moves inside its
  group (CSS `order`), so keep tiles that should be re-orderable together as siblings.
- A node that must never appear in an export: `data-no-export`. A block that must not be cut by a page break: `data-print-keep`.

### Exact means exact

`lib/interactive/export/freeze.ts` clones the node and writes every element's **computed style** inline (plus
`::before` / `::after`), carrying scroll positions, form values, canvases and stuck table headers. That one
frozen copy feeds everything:

- **PNG / clipboard / PDF file** — drawn through an SVG `<foreignObject>` onto a canvas at 2x, web fonts and images
  embedded (`raster.ts`); PDF sheets are cut only between tiles / rows, each with the header (title · filters ·
  date) and footer (tenant · page x of y), and a table that continues repeats its column header (`paginate.ts`,
  `files.ts → imagesToPdf`). No library.
- **Print / vector PDF** — the copy is mounted in a shadow root inside `#idash-print` and scaled to the paper width
  with CSS `zoom`, so paper media queries cannot reflow it; tiles carry `break-inside: avoid`; data tables are real
  tables with **every row** and a repeating header; `@page` margin boxes repeat title · filters · date and
  "Page x of y" on each sheet (`ExportStage.tsx`). A4 landscape for pages and tiles, portrait for a drill-down.

So a customised tile, a customised layout, an active cross-filter and an open drill-down export exactly as shown.

### Data files

- Rows come from `entity.fetch` on the **same filters as the tile / drawer** (page cross-filter merged in), paged
  500 at a time until the total — never only the loaded page (cap 100,000, stated in the file when hit).
- Header block on every CSV and sheet: title · Page · Drill path · Filters · Search · Grouped by · Total · Generated
  (date, tenant). Excel: typed columns (numbers, dates), frozen header row, auto width, auto-filter; a second sheet
  "… — as shown" with the tile's own values; the group pivot as its own sheet when the drawer is grouped.
- No rows → the file says "No records for these filters".
- File names: `caiva-<page>-<tile>-<yyyy-mm-dd-hhmm>.<ext>`.

### Customize

- **Per tile** ("⋯" → Customize…): title, chart form among those that fit (stacked bar ↔ donut ↔ bars ↔ table ↔
  number; a bar list ↔ donut ↔ table; stat rows ↔ bars ↔ table), sort (default / value / name), top 5 / 10 / 20 / all,
  legend, values, width. A customised tile shows a dot on its "⋯" and gets "Reset this tile". Every form still drills.
- **Per page** (Customize in the top bar): drag a tile onto another of its row group, or use ◀ ▶ (keyboard);
  width S ¼ · M ⅓ · L ½ · XL ⅔ · Full; hide; the "Tiles" list shows / hides; Reset layout.
- **Where it is kept**: the working copy in `localStorage` (`idash.custom.v1:<tenant>:<user>:<page kind>`, so
  `/assets/60` and `/assets/61` share one). Named views, "my default" (a private view named `__default`) and links
  (`?view=<id>`, the view is shared with the tenant when its link is copied) go through `/ui/saved-views` with
  scope `custom:<page kind>`; payload `{ v, custom, pf }` = layout + tile settings + page filters.
- The layout is applied as generated CSS keyed by `data-tile-id` (`<style data-idash-layout>`), never by touching
  React-owned styles.

### API (for the rare custom control)

| Export | Use |
|---|---|
| `picture('png' \| 'copy', source)` · `dataFile('csv' \| 'xlsx', source)` · `pdfFile(source, orientation)` · `printOut(source, orientation)` | one tile or drill level; `Source = { title, entity?, filters, query?, group?, path?, el? }` |
| `pagePicture`, `pagePdf`, `pagePrint`, `pageWorkbook`, `pathWorkbook` | the whole page / a drill path |
| `runJob(label, async (ctl) => …)` | your own long action with the same toast: `ctl.progress(done, total, note)`, `ctl.check()` (throws on Cancel) |
| `useCustom()` | `{ path, custom, update }` — the page customisation |

### Verify

```bash
node grc-frontend/src/lib/interactive/export/files.selfcheck.mjs     # file names, CSV, typed columns, workbook (frozen pane), PDF structure
node C:/Users/HP/idash-tools/flows/f-01-tile.mjs      # tile menu, PNG, CSV/Excel rows == tile number == drawer total
node C:/Users/HP/idash-tools/flows/f-03-drawer.mjs    # drill-down: PNG, CSV, Excel, PDF, print, path packs
node C:/Users/HP/idash-tools/flows/f-04-page.mjs dashboard            # page image / PDF / workbook / print / Ctrl+P
```

Known limits: a tile moves only inside its own row group; a scrolled region is exported as seen (its full data
goes in the rows / workbook); the PDF **file** is made of pictures (exact, not selectable text) — Print → "Save as
PDF" gives the vector one.
