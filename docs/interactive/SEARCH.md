# Global search and Explore

One search brain for the whole product:

- **Palette** — the field in the header, `Ctrl/⌘+K`, or `/` when no page search takes it. Every module in one
  request, grouped with totals; each hit shows its relations as counts you can click.
- **Explore** (`/search`) — questions that relate modules, built visually or typed, with relation counts,
  hops, "what they have in common", group-by, a relation lens, CSV export and saved views.

Code: `backend/grc/modules/global_search/` · `grc-frontend/src/components/search/` ·
`grc-frontend/src/app/(dashboard)/search/page.tsx` · `grc-frontend/src/lib/interactive/search-api.ts`.

## 1. Link to Explore from your module (the public URL format)

```
/search?q=<query text>[&sort=<key|-key>][&group=<facet field>][&lens=<row id>]
```

```ts
import { exploreHref } from '@/lib/interactive/search-api';
<Link href={exploreHref('type:asset pkg="OpenSSL"<3.0.8')}>Find all assets with this</Link>
<Link href={exploreHref(`type:finding has:assets(cpu:"${cpuModel}")`)}>Vulnerabilities for this</Link>
```

`q` is the query text below, URL-encoded. Quote any value that has a space or one of `( ) " < > =`
(`os:"Windows Server 2019"`, `pkg="Git"=2.52.0`); inside quotes escape `"` and `\` with a backslash.
An invalid query is not an error page: Explore shows the backend's message under the query bar.

Entry points for the asset detail cards (agent E):

| Card | "Find all assets with this" | "Vulnerabilities for this" |
|---|---|---|
| CPU | `type:asset cpu:"<model>"` | `type:finding has:assets(cpu:"<model>")` |
| Memory | `type:asset ram>=<GB>` / `ram:<GB>` | `type:finding has:assets(ram:<GB>)` |
| Firmware / BIOS | `type:asset bios:"<version>"` (`bios<1.25` compares) | `type:finding has:assets(bios<1.25)` |
| GPU | `type:asset gpu:"<model>"` | `type:finding has:assets(gpu:"<model>")` |
| Network adapter | `type:asset mac:<mac>` / `ip:10.0.4.` | `type:finding has:assets(mac:<mac>)` |
| OS | `type:asset os:"<name>" build:<build>` | `type:finding has:assets(os:"<name>")` |
| Installed package | `type:asset pkg="<name>"=<version>` | `type:finding has:assets(pkg="<name>"=<version>)` |
| Service | `type:asset service:"<name>"` | `type:finding has:assets(service:"<name>")` |
| Local user | `type:asset user:"<name>"` | `type:finding has:assets(user:"<name>")` |
| Open port | `type:asset port:<n>` | `type:finding has:assets(port:<n>)` |
| One asset | `type:asset id=<asset id>` | `type:finding has:assets(id=<asset id>)` |

## 2. Query text

```
type:asset                      what to find (also find:). Left out: the first module that owns the first qualifier.
in:vulnerabilities  in:assets   search inside one module (same as type:; in the palette it also selects the module chip,
                                so in:tickets / in:cis / in:users work there too)
key:value   key:"two words"     the field's default test (text: contains · enum, bool, number: equals)
key=value   key!=value  -key:v  exact / negated
key<v  key<=v  key>v  key>=v    numbers and versions (ram>=16, build<22631, bios<1.25)
pkg:openssl<3.0.8               package NAME contains "openssl" AND its version < 3.0.8   (pkg="Git"=2.52.0: exact name)
sev:critical,high               any of the listed values (enum fields)
ip:10.0.4.   ip:10.0.4.0/24     prefix or network
has:findings(sev:critical)      has related records that match;   no:agents = has none   (with: / without: also work)
plain words                     free text over the record's name and main fields (all words must appear)
```

- **Software by plain words.** Assets and installed packages are also found by the software installed: every word
  must be in the record's own text or in ONE package (name, publisher, or the start of its version). `chrome` finds
  the Chrome packages and the assets that have Chrome; `vlc 3.0` finds VLC 3.0.16 (not 13.0.1, not 3.01, never an IP
  holding "3.0"); `web-01 chrome` finds web-01 when it has Chrome. Code: `data.text_match`.

- A bare **CVE id**, **IPv4 / CIDR / dotted prefix** or **MAC** is read as `cve:` / `ip:` / `mac:` on its own.
- A qualifier that belongs to a related module attaches itself: `type:asset os:ubuntu sev:high kev:yes`
  becomes `type:asset os:ubuntu has:findings(sev:high kev:yes)`.
- Relations nest two levels deep (`has:assets(has:findings(...))`); 40 conditions and 600 characters at most.
- Findings are **open** unless the query says `is:closed` or `is:any`.
- A word before `:` that is not a qualifier is plain text (`http://host`).

### Entities, their fields and relations

`GET /search/schema` is the source of truth (the builder renders it); the declaration is
`backend/grc/modules/global_search/schema.py`.

| `type:` | Fields | Relations |
|---|---|---|
| `asset` | name ip mac port serial owner dept team kind crit exposed scan env location status · os build osver kernel pkg service user · vendor model cpu cores ram disk bios gpu | findings cves advisories packages services agents hosts pentest_findings pentest_runs |
| `finding` | title sev cve kev exploit epss cvss is status source age host component port vuln | assets cves advisories tickets packages |
| `cve` | cve sev kev epss | findings assets advisories tickets |
| `advisory` | title sev status cve product ref | cves assets findings |
| `host` (discovered) | name ip mac vendor os port kind inventory source | assets |
| `package` | pkg version publisher | assets findings |
| `service` | service state start account | assets |
| `agent` | name ip status os version | assets |
| `pentest` (run) | status phase mode by | assets pentest_findings |
| `pentestfinding` | title sev cve port exploitable status | assets pentest_runs |
| `ticket` (linked to a finding / CVE) | ref status | findings cves |

Every entity also takes `id=<row id>` (how a relation count is addressed).
Palette-only text sources (no qualifiers): CIS rules, reports, users, departments, teams, Help Desk tickets, product pages.

### The owner's examples

| Question | Query |
|---|---|
| assets with package openssl < 3.0 and a Critical finding | `type:asset pkg:openssl<3.0 has:findings(sev:critical)` |
| findings on internet-facing assets in department Z | `type:finding has:assets(exposed:yes dept:Z)` |
| assets without an agent that have KEV findings | `type:asset no:agents has:findings(kev:yes)` |
| advisories affecting assets owned by team T | `type:advisory has:assets(team:T)` |
| hosts discovered but not in inventory with port 3389 open | `type:host inventory:no port:3389` |
| spec → systems → vulnerabilities | `type:asset os:"Ubuntu 22.04" pkg:openssl<3.0.8`, then the **Findings** hop |
| vulnerability → systems → what they have in common | `type:asset has:findings(cve:CVE-2024-6232)`, read **What they have in common** |
| both ways in one query | `os:"Ubuntu 22.04" pkg:openssl<3.0.8 sev:high kev:yes` |

### Version comparison (real ordering, with stated limits)

`1.1.1k < 3.0.8` · `3.0 = 3.0.0` · `3.0.0-beta1 < 3.0.0` · `8.9p1 > 8.9` · `"T76 Ver. 01.25.00" = 1.25` · `3.0.10 > 3.0.8`.

Limits: a distro revision is ignored (`1.1.1f-1ubuntu2.19` compares as `1.1.1f`, so a back-ported fix is **not**
seen — the result can include a patched system); a string with no digits is never comparable (the condition is
false, not a guess); date-like versions compare as numbers. Code and self-check: `versions.py`.

## 3. Counts always agree

All numbers come from one function (`engine.match_rows`):

- a row's relation count = the total of the relation's own query (`relations[].q`);
- a hop ("These N assets relate to") = the total of the pivot query;
- a facet / group value = the total after adding that value's condition;
- a relation opens the **Drill Drawer** only when the backend proved the drawer shows the same total
  (`relations[].drill`); otherwise it opens the same set in Explore. Known case: findings of an
  *uncredentialed sweep host* — the dashboard basis does not treat that host as inventory (KIT.md §8.2), so
  those open in Explore, where the total matches.

Bases: assets = `GET /assets` (inventory, no ad-hoc pentest targets) · findings = the dashboard basis
(distinct by `dedup_key`, real findings only) · hosts = one row per discovered machine.
Check: `node C:/Users/HP/idash-tools/flows/d-counts.mjs`.

### A click opens what the heading says (owner rule, 00-COMMON §9 / §9a)

| Where | Element | Opens |
|---|---|---|
| palette group heading + count | "See all N" | Explore on the same entity with the same query: N records |
| palette hit | the row | the record it names: asset / finding / advisory / CIS rule / ticket / pentest run pages; a CVE, discovered host, package, service or agent opens Explore on exactly that one record (`type:package id="git@2.52.0"`) |
| any result | a relation chip "N open findings" | those N records of the entity the chip names (drawer when the bases agree, Explore otherwise); the drawer title names entity and record ("Open findings · web-01") |
| Explore | "Open in register" | the module register with the query's filters as `?f.*` (chips there). Conditions the register cannot apply are counted and named on the button ("2 not applied there"), never dropped silently. Mapping: `components/search/registerLink.ts` |

Findings are counted **open** by default, so headings, chips, hops and drawer titles say "open findings"; with an
explicit `is:` the wording is plain "findings". Check: `node C:/Users/HP/idash-tools/flows/d-open.mjs`.

### Vulnerabilities IN a piece of software (`has:packages(...)`)

`type:finding has:packages(pkg:python)` = the open findings **in** that software, not every finding on the hosts
that have it. A finding is in an installed package when (1) it is on an asset that has the package installed AND
(2) it names the product: its title holds the product name as whole words (`Python DoS Vulnerability` -> Python
3.11.9; the product is the package name without version, edition, locale and `(x64)`-style noise, at least 3
characters), or one of its CPEs is an application CPE whose product is in the package name
(`cpe:/a:google:chrome` -> Google Chrome). Nothing else links them. `type:finding pkg:chrome` keeps its old
meaning (findings on assets with Chrome). Code: `data._packages_findings`; the package row's findings chip opens
the findings drawer by id (`ids=`), so the drawer total is the chip.

## 4. API

| Endpoint | Purpose |
|---|---|
| `GET /search/global?q=&scope=&limit=` | palette: `{ groups: [{ key, label, total, q, hits: [{ type, id, title, subtitle, href, sev, relations }] }], detected, skipped, took_ms }` |
| `POST /search/explore` `{ q \| query, sort, group_by, skip, limit, extras }` | `{ query, text, entity, total, rows, facets, pivots, groups, took_ms }` — `query` is the validated tree, `text` its canonical text |
| `GET /search/schema` | entities, fields, operators, relations the caller may use |
| `GET /search/software[?fresh=true]` | Inventory -> Software register: one row per title with its versions, asset ids, open finding ids in it (null without the vulnerability view permission), hosts with `software_key` / tracked child asset, and `vuln_basis` (the rule above in words). `fresh` drops the caller's 30 s row store (sent after "Track as asset") |

Security: signed-in tenant user (`require_auth`, like `/search/power`); a module is searched only when the caller
holds its view permission (the same names the sidebar uses: `assets:asset_inventory:*`,
`vulnerabilities:vulnerability_register:*`, `pentest:workspace:view`, `helpdesk:tickets:view`, `admin:users:view`);
naming a module you may not view is a 403. Every loader filters on the caller's tenants. A query can only name
what `schema.py` declares — anything else is a 400. No SQL is built from input (conditions are evaluated in
Python; the few `ILIKE` lookups bind an escaped pattern).

Performance: each referenced module is loaded once and kept for 30 s per (database, tenants, grants)
(`router.STORE_TTL`), then filtered in memory. Counts can therefore be up to 30 s behind a write.
Opening the palette sends `GET /search/global?warm=true`, so the load happens before the first keystroke.
Measured locally (245 assets, 1,124 open findings, ~22k CIS rules, a busy PC): 22–310 ms per keystroke warm,
~0.5 s for the first keystroke after the warm-up, 2–5 s for a request that finds the store cold.
Past roughly 10k assets / 100k findings the spec facts should move to a table and conditions into SQL
(`data.py` header).

## 5. Search bars at every level, and cross-search from them

| Level | Bar | How it reaches this engine |
|---|---|---|
| global | header field, `Ctrl/⌘+K` | `GET /search/global` — every module; `in:<module>` or the chips / `Tab` scope it |
| module | e.g. all of Vulnerabilities | `globalSearch(q, 'findings')` for hits, or `explore({ q: 'in:vulnerabilities ' + q })` for rows + facets |
| sub-module | one tab or list | the kit's `<SmartSearch>` for the rows on screen, plus `<CrossSearch>` for the other modules |
| sub-sub-module | inside an asset: Hardware → Storage, Software → Installed packages | `<SmartSearch>` (local mode) over the card's rows, plus `<CrossSearch queries={specQueries(...)} />` on a row |

**The scoped call** (what an in-page bar sends):

```ts
import { globalSearch, explore, exploreHref } from '@/lib/interactive/search-api';

// module scope: hits of one module, each with its relation counts
const r = await globalSearch(text, 'findings');            // scope = an entity key or cis_rules / reports / users / departments / teams

// sub-module / sub-sub-module scope: pin the context with a relation, then add what the user typed
const inAsset = await explore({ q: `type:package has:assets(id=${assetId}) ${text}` });      // packages of ONE asset
const vulnsOfSpec = await explore({ q: `type:finding has:assets(id=${assetId}) ${text}` });   // its open findings
// r.total, r.rows[].relations (counts that drill), r.facets, r.words ("Packages, installed on assets where id is "296"")
```

**Cross-search** — from where the user is, the related records in the other modules, in words, with counts:

```tsx
import { CrossSearch, specQueries, recordQueries } from '@/components/search/CrossSearch';

// on the "openssl 3.0.2" row of Installed packages (any asset condition works: cpu:"…", bios<1.25, port:445, os:"…")
<CrossSearch queries={specQueries('pkg="openssl"=3.0.2')} />
//   12  Assets where installed package is "openssl" version is 3.0.2
//   34  Open findings, on assets where installed package is "openssl" version is 3.0.2
//    9  CVEs, affecting assets where …
//    3  Advisories, affecting assets where …

// from one record (the Explore relation lens uses this): package → assets → open findings / CVEs / advisories
<CrossSearch queries={recordQueries('packages', 'openssl@3.0.2')} />
// advisories that NAME the product (not "affect an asset that has it"):  type:advisory product:openssl
```

Each line is one Explore query; its number is that query's total and a click opens exactly those records. The
sentence comes from the backend (`words` on every `/search/explore` and `/search/global` group — `qparse.to_words`),
so the wording is the same in the palette tooltip, the Explore "Showing:" line and a cross-search line.
Both directions are the same engine: `type:asset has:findings(cve:CVE-2024-6232)` (vulnerability → systems, then read
"What they have in common") and `type:finding has:assets(pkg:openssl<3.0.8)` (spec → systems → vulnerabilities).

## 6. Add your module

**As a searchable source with qualifiers and relations** (three edits in `backend/grc/modules/global_search/`):

1. `schema.py` — add an `Entity(...)` to `ENTITIES`: key, label, plural, aliases (`type:` names), view permission,
   module page, `kit` (your entity key in the Drill Drawer registry, if implemented), fields, relations, columns.
   Add the key to `PALETTE_ORDER` to show it in the palette.
2. `data.py` — add a loader to `LOADERS` returning rows `{ id, title, subtitle, href, cells, <field>: value | [values] }`,
   **filtered on `ctx.tids`**. A field that is not a plain row key gets an accessor in `ACCESSORS`.
3. `data.py` — declare each relation **once** in `EDGES[(a, b)]` as `{ a_id: {b_ids} }`; the reverse is derived.
   List the relation key in both entities' `relations`.

**As a text-only palette group** (like CIS rules, reports): add `(key, label, permission, lookup)` to `SIMPLE` in
`data.py`; `lookup(ctx, words, limit)` returns `(total, hits)` and must be tenant-scoped.

**Relation drawer targets:** for an implemented kit entity the backend sends `{ entity, filters: { id: "1,2,3" } }`
(at most 40 ids). Support an `id` list filter in your `entities/<key>.tsx` and the relation chips open your drawer;
until then they open in Explore.

Tests: `backend/tests/test_global_search.py` (parser, whitelist rejections, version ordering, scoping,
count = total). Add a case for every new field type or relation.
