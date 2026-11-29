# Navigation: Back returns you to exactly where you were

Rule: Back (the browser's, an in-app "‹ Back" link, or a breadcrumb) returns the user to the same page, tab and
sub-tab, filters and cross-filter chips, open drill drawer (path, group-by, search, page), selected row and scroll
position. Nothing hard-codes a parent page as the Back target when the user came from somewhere else.

Code: `src/lib/interactive/nav.tsx` (browser part, hooks), `src/lib/interactive/navPure.ts` (pure helpers),
`src/components/interactive/BackLink.tsx`. Self-check: `node src/lib/interactive/nav.selfcheck.mjs`.
Proof: `C:/Users/HP/idash-tools/flows/nav-matrix.mjs` (section 5).

---

## 1. The model

1. **All view state is in the URL.** Nothing that decides what the user sees lives only in component state.

   | State | Param | Written with |
   |---|---|---|
   | tab / pane / mode / sub-tab | `tab`, `pane`, `cis`, `view`, `scope`, `rtab`, `stage`, `h.mode`, `a.ov` | `useUrlState(key, default, valid)` or `useTabParam` (same thing) |
   | page cross-filter | `pf.<facet>` | `usePageFilters()` |
   | register filters | `f.<facet>`, `f.q`, `f.match` | `useUrlFilters('f')` |
   | a register's own controls, selected row, compare | `r.<key>`, `r.sel`, `r.compare`; pentest run finding `fsel` | `useUrlFilters('r')` |
   | open drill drawer: the whole path | `drill=<target>|<target>` | `useDrill()` (unchanged format) |
   | drawer search / match-on / sort / group-by / page | `d.q` `d.match` `d.sort` `d.group` `d.p` | the drawer |

2. **What makes a history entry.** A tab, pane or sub-tab switch, opening the drawer, drilling deeper, going up a
   level, closing the drawer, adding or removing a filter chip: **push** (Back undoes it). Typing in a search box,
   sorting, paging, picking the row shown in a side panel: **replace** (kept in the URL, no extra Back step).

3. **The view is always explicit.** A page with several views writes its view into the URL on arrival
   (`/assets` becomes `/assets?tab=overview`, `/vulnerabilities` becomes `?pane=cmd`), with `replace`. A filter
   never decides which view Back returns to. The old rule "no `tab`, but an `f.*` param, means the register" still
   resolves a legacy link once, and the result is written back.

4. **Every history entry knows where it came from.** `nav.tsx` wraps `history.pushState` / `replaceState` once
   (it covers Next's router and the kit's `updateUrl`) and adds four keys to the entry's state:

   | Key | Meaning |
   |---|---|
   | `__navIdx` | position in this tab's in-app history (0 = the entry the app was opened on) |
   | `__navKey` | id of the entry; scroll positions are stored under it |
   | `__navFrom` | full URL (path + query) of the page the user came from; set when a push changes the pathname |
   | `__navDepth` | same-page pushes (tabs, drawer, filters) since the user arrived on this page |
   | `__navPrev` | URL of the previous entry: the drawer's Up one level / breadcrumb is a real Back when it is that level |

   So a record page knows its real origin **without any link having to say it**: drawer rows, tile links,
   register rows, the Ctrl+K palette, relation chips and plain `router.push` all get it for free.

5. **One Back.** `useBackTarget(fallbackHref, fallbackLabel)` / `<BackLink fallback=… fallbackLabel=… />`:
   1. the user came from another in-app page in this tab: `history.go(-(depth + 1))`, i.e. straight to the exact
      entry they left, however many tabs they clicked on the record page. State, drawer and scroll come back;
   2. the page was opened directly with `from=` (a new tab): go to that URL. It reproduces the view, drawer included;
   3. otherwise: the logical parent passed as `fallback`. It never calls `history.back()` out of the app.

   The link text is the origin in words, e.g. `‹ Back to Inventory overview › Hosts · Side: External · Class:
   domain / subdomain`: the page name (`pageLabel`) followed by the titles of the drawer levels that were open.

6. **`from=` for new tabs.** A link opened in a new tab has no history. On a Ctrl / ⌘ / Shift / middle / right
   press on any in-app `<a href>` that leads to another page, the kit adds `from=<current URL>` to its `href`
   (sidebar links excluded). A same-origin `target="_blank"` link gets it on a plain click too, since it always opens a new tab. Rows that are not links (drawer rows, `EntityRegister` rows) open a new tab on
   Ctrl / middle click through `openHref(href, event)`, which adds the same param. `from` is only ever accepted
   when it is a same-origin path (`safeFrom`: no `//`, no scheme, no backslash), so it cannot redirect off-site.
   An origin never carries its own `from`, so links do not grow.

7. **Scroll per history entry.** Every scrolling region inside `<main>` (pages scroll in an inner one-window
   region, not the window) and the drawer body are recorded on scroll under the entry's `__navKey`
   (`sessionStorage`, last 60 entries). After Back / Forward / reload the positions are put back once the content
   is tall enough (polled for up to 6 s, then held for 0.7 s against a late re-render). Any wheel, touch, key or
   pointer press by the user stops it. A same-page push (drawer, tab) starts from the current positions.

8. **In-app navigation is never a full reload.** `navigate(href)` (works outside React) replaces
   `window.location.href = '/…'` and `window.location.assign('/…')`, which threw the history state away.

### API

```tsx
import { BackLink, useBackTarget, useUrlState, navigate } from '@/components/interactive';

const [tab, setTab] = useUrlState<'a' | 'b'>('tab', 'a', ['a', 'b']);     // push; setTab(v, 'replace') for typing
<BackLink fallback="/assets?tab=inventory" fallbackLabel="Inventory register" />
const back = useBackTarget('/pentest?tab=engagements', 'All engagements');   // back.go(), back.href, back.label, back.onClick
navigate(`/assets/${id}`);                                                  // from a menu item / helper
openHref(href, event);                                                      // a row that is not an <a>: honours Ctrl / middle click
```

Rules for page authors:
- no `useState` for a tab, pane, mode or "which record is open": use `useUrlState`;
- no `<Link href="/parent">Back</Link>`, no `router.push('/parent')` on a Back control: use `<BackLink>` / `useBackTarget`;
- no `window.location.href = '/…'` for an in-app page: use `navigate` or `router.push`;
- a programmatic tab change (a deep link choosing a tab in an effect) passes `'replace'`.

---

## 2. Routes: state, where it lives, what was lost on Back

"Before" is `idash/all` at 140bef8f. **LOST** = the state was gone after leaving the page and pressing Back.

| Route | State | Before | Now |
|---|---|---|---|
| `/dashboard` (Performance) | cross-filter `pf.*`, drawer `drill` + `d.*` | URL. Scroll **LOST** | URL; scroll restored |
| `/assets` | view (overview / register / CIS / changes) | `tab`, but overview had no param and any `f.*` / `r.*` selected the register: Back to a filtered overview showed the **register (LOST view)** | `tab` always explicit |
| `/assets` CIS view | Dashboard / Benchmark Hierarchy | component state, **LOST** | `cis` |
| `/assets` changes view | mode (dashboard / assets / activity), window | component state, **LOST** | `h.mode`, `h.days` |
| `/assets` register | filters, sort, compare | `f.*`, `r.*`, `r.compare` | same |
| `/assets/[id]` | tab | `tab`, but written with `replaceState` and read once on mount: Back never stepped through tabs | `tab`, pushed, follows the URL |
| `/assets/[id]` overview | telemetry page (Hardware / Software / …, or Domain & DNS / … on an external asset) | `a.ov`, replaced | `a.ov`, pushed |
| `/assets/[id]` | card search, jumped-to list | `a.q`, `a.card`, `c.<list>.*` (replace) | same |
| `/assets/[id]/history` | mode | `mode` (replace) | pushed |
| `/assets/criticality-assessments` | tab | component state, **LOST**; a deep link wiped the whole query | `tab`; a deep link removes only its own params |
| `/asset-discovery` | tab | `tab` via `useTabParam` (replace) | pushed |
| `/vulnerabilities` | tab | `tab` (replace) | pushed |
| `/vulnerabilities` workspace | pane (overview / register / …) | read from the URL once after mount, then component state; filters decided the pane; switch was `replace` | follows `pane`, always explicit, pushed |
| `/vulnerabilities/[id]` | tab (Analysis / Remediation / Exploit / History / Notes / Exception) | component state, **LOST** | `tab` |
| `/vulnerabilities/ctem-scopes` | open scope | component state, **LOST** (Back from a finding returned to the scope list) | `scope=<id>` |
| `/risk-posture` | cross-filter, drawer | URL | same; scroll restored |
| `/compliance-plugins` | tab | `tab` (replace) | pushed |
| `/compliance-plugins` | All team / Mine | component state, **LOST** | `scope` |
| `/pentest` | hub tab | `tab`, default tab had no param | always explicit |
| `/pentest/runs/[id]` | report tab | component state, **LOST** | `rtab` |
| `/advisories` | advisory open in the right panel | component state, **LOST** | `r.sel` |
| `/admin` | tab | read from `tab` once, then component state, **LOST** | follows `tab`, pushed |
| `/admin/usage` | overview / detail | component state, **LOST** | `view` |
| `/licenses`, `/reports` | view / tab | `view` / `tab` (replace) | pushed |
| `/search` (Explore) | query, relations | URL | same |
| every page | scroll of the data region and of the drawer | **LOST** | per history entry |

## 3. Places that navigate away, and what they do now

| From | How | Origin kept by |
|---|---|---|
| Drill drawer row (record page) | `router.push`; Ctrl / middle click → new tab | history state; `from=` in the new tab |
| Drill drawer row "↗", "Register ↗" | real `<a href>` | history state; `from=` on a modifier press |
| Drawer row menu "Open in new tab" | `openHref` | `from=` |
| `<Drill>` menu "Open in register" | `router.push` | history state |
| `EntityRegister` row | `router.push`; Ctrl / middle click → new tab | history state; `from=` |
| Tile "Open …" links, relation chips, register rows that are `<Link>` | Next link | history state; `from=` on a modifier press |
| Ctrl+K palette result | `router.push` | history state |
| Explore row menu "Open record", "Search everywhere" | was `window.location.href` (reload) | now `navigate` |
| CIS plugins tiles (Total / Critical / High / Pending), rule search form | was `window.location.assign` (reload) | now `navigate` |
| Advisory CVE "open findings" | was `window.location.assign` | now `navigate` |
| Attack-path map "Open asset in Inventory" | was `window.location.href` | now `navigate` |
| "Add this view to a report" | was `window.location.href` | now `navigate` |

## 4. Back affordances

| Where | Before | Now |
|---|---|---|
| Asset page "‹ Back to register" (`_AssetRecordShell.tsx`) | fixed `/assets?tab=inventory` (**the owner's case**) | `<BackLink>`; fallback the register |
| Asset page load error "Back to Assets" | fixed `/assets` | `<BackLink>` |
| Asset change history "←" | fixed `/assets/<id>` | `useBackTarget`; fallback the asset |
| Finding detail "Back to register" | fixed `/vulnerabilities?tab=vulnerabilities&pane=reg` | `<BackLink>`; fallback the register |
| Risk breakdown "Back" | `router.back()` when `history.length > 1` (could leave the app), else `/risk-posture` | `useBackTarget`; names the origin |
| CIS scans of an asset "← Back to CIS Benchmark" (2) | fixed `/compliance-plugins` | `<BackLink>` |
| CIS rule page "← Back to plugins" (2) | fixed `/compliance/plugins` (a route that does not exist) | `<BackLink>`; fallback `/compliance-plugins` |
| Pentest run "All engagements" | fixed `/pentest?tab=engagements` | `useBackTarget` |
| Advisory detail / match history "← Advisories" | fixed `/advisories` | `<BackLink>` / `useBackTarget` |
| NCA entry "Back to NCA Vulnerability Register" | fixed `/vulnerabilities?view=nca` | `useBackTarget` |
| Choke points "← Register" | fixed `/vulnerabilities` | `<BackLink>` |
| Scoped register "← Back to CTEM scopes" | fixed `/vulnerabilities/ctem-scopes` | `<BackLink>` |
| User usage "← User Management", criticality analytics, scan-flows connect | fixed parents | `<BackLink>` |
| Drawer "Up one level", breadcrumb, Close | history entries | unchanged |

Left as they are (they step inside one screen or wizard, they are not page navigation): the wizard "← Back"
buttons in `admin/integrations/connect`, `admin/agents/_setup-wizard`, `SqlDbForm`, the import wizard, the
discovery "Add connection" modal, `AssetChangesOverview` "All assets", CTEM "← All scopes" (now also reachable
with Back, since the scope is in the URL), the asset Vulnerabilities panel "Back to findings", `ScanWorkspace`
"Back to scan sessions", the advisory match report / history "Back" inside the right panel.

## 5. Proof

`node C:/Users/HP/idash-tools/flows/nav-matrix.mjs [--w 1366 --h 768] [--only <ids>]` walks each journey twice
(browser Back, then the in-app Back link). Before leaving it records URL, active tabs, chips, drawer title and
total, drawer breadcrumb, selected row and the scroll position of every scrolled region; after coming back every
field must be equal (scroll within 3 px). Results: `shots/3219/nav-matrix-<size>.json`.

## Drawer history rules (owner's acceptance test, `flows/nav-generic.mjs`)
- Opening the drawer from a card pushes; it never replaces the dashboard entry, so Back with the drawer open closes it.
- Drilling deeper pushes. Up one level / a breadcrumb: `history.back()` when the previous entry is exactly that level
  (its search, page, group-by and scroll come back), otherwise a push.
- Close (✕, Esc) pushes, so Back reopens the drawer; a no-op push is skipped, so there is never a dead Back.
- These live in `drill.tsx`, so every `<Drill>`, `FindingsNum`, `TileMenu` "View as table" and register drill gets them.
- A fresh document gets its own entry key at load, so a new page never inherits another page's scroll.
- "Where I was": opening a drawer from a card records that card's target per page (sessionStorage); while no drawer
  is open, a generated style rule outlines `main [data-drill-target="<it>"]`, also on cards that render late.
- A new tab opened from the keyboard carries `from=` too: Ctrl/Shift+Enter or Enter on a `_blank` link, the
  context-menu key, and Ctrl+Enter on a drawer / register row (through `openHref`).
- A plain in-app `<a href>` is followed client-side by the kit (a full reload would lose the origin); a link inside a
  clickable row uses `stopLink` as its onClick, and rows ignore clicks on inner links.
- A tile with nothing behind it (still counting, or an empty id list) is plain content, never a drill into nothing.
- Scroll restore: up to 15 s, and the clock stops while a drawer is still loading its rows (cap 60 s); any user input
  ends it. While it runs only the regions it puts back are not recorded. A clamp from shrinking content (region at its
  bottom, lower than saved) is not taken as the user's position. A same-page push (drawer, tab, filter) re-applies the
  page's saved scroll but never carries a drawer level's scroll to the next level. `<html data-nav-restoring>` is set
  while it runs (tests wait on it).
- Plain in-app links are followed client-side from a `window` click listener, after React's own listeners on
  `document`, so a Back link or a Next `<Link>` that called preventDefault is never navigated twice.
