# Clickability: every number on a dashboard opens what it counts

The owner's rule: every dashboard, every card and every field inside a card is clickable. A number opens the
list it counts (the drawer total is the number), its heading says what it counts, and its filters live in the URL.

**The rule (owner, 30 Nov 2026): every field, scores, percentages and ratios included.** Every number opens what
it is made of:
- a count opens its records (the drawer total is the number; a 0 opens an honest empty drawer);
- a score opens its breakdown and the records driving it (Inventory Hygiene 25.0 opens the assets failing hygiene);
- a percentage opens its numerator records, with the denominator one click away;
- a dimension bar opens the hosts contributing to it, ranked by points;
- an average (first response, resolution) opens the records behind it, sorted by time;
- a list counter ("6 engagements") opens the same records in the drawer;
- a scan type with no run opens "never run" with its Launch action; a weight opens that weight's settings.

Only true identifiers (IP, CVE id, version strings, rule numbers), dates, and the pager position of the list directly
under it stay plain. Nothing else may be justified: `idash-tools/flows/click-rules.mjs` ignores every row below whose
kind is not `identifier`, `date` or `pager` (rows of other kinds are kept as history; they no longer excuse anything).

**Visible.** A clickable number shows it: a dotted underline at rest, the product accent and a solid underline on
hover; a row or cell shows a tint, a ring and a "→" on hover; every drill has a focus ring and a tooltip saying what
it opens ("Open the 9 critical + high findings"). This lives once in the kit (`styles.ts` DRILL_CSS, `Drill.tsx`).

**How this is proven.** `idash-tools/flows/ui-dead.mjs` with `STRICT=1` loads each page and lists every visible
numeric text in `<main>` that is not inside its own control (a drill, link, button, tab or input). A pointer cursor
inherited from a whole-card link does NOT count. Each such "dead" number is checked against the table below. A page
passes when **unjustified dead = 0**, at 1440×900 and 1366×768.

## Justified exceptions

`page` is the route name in `flows/ui2-routes.txt` (`*` = any page). `text` is a regular expression that must match
the whole number. `context` is a regular expression searched in the text around it or in the element path the harness records (`*` = anything).

| page | text | context | kind | reason |
|---|---|---|---|---|
| * | `\d{1,3}(\.\d{1,3}){3}(/\d{1,2})?` | `*` | identifier | an IP address or CIDR range names a host or network; it is not a count |
| * | `[\d,]+` | `(Search.*|Showing |^)[\d,]+ of [\d,]+` | pager | "N of N" counts the rows of the list directly under it, which is already on screen |
| * | `[\d,]+` | `of [\d,]+ (results|rows|entitlements)|Page \d+ of \d+|page \d+ of [\d,]+|^\d+–\d+ of` | pager | pager position and page size of the list on screen |
| * | `\d+(\.\d+)+` | `Ensure |CIS_` | identifier | a CIS rule number (1.1.1.1) names a rule; the row opens the rule |
| * | `\d+(\.\d+)+` | `Installed software|License status by installed product|Version` | identifier | a software version string names a release; the row opens the package |
| * | `\d+(\.\d+){2,}` | `*` | identifier | a dotted version string (1.46388.1) names a release, never a count |
| vuln-choke-points | `\d+` | `Ranked list: \d+ stored finding records` | pager | the size of the ranked list directly under it (every row of it opens its chain) |
| asset-sbp | `\d+` | `auto-filled|blank` | pager | how many fields of the form directly under it are filled / blank |
| reports | `\d+` | `breakdowns|columns` | pager | how many breakdowns / columns are listed in the builder directly under it |
| asset-trajectory | `[\d.]+` | `*` | attribute | a node's own score drawn on the trajectory map (the node opens its record) |
| * | `[≥≤<>]\s?\d+|\d+–\d+` | `Excellent|Good|Fair|Poor|Strong|Moderate|Weak|Severe|Elevated|Watch|Contained` | identifier | the boundaries of a score band name that band; the band's count beside them opens its records |
| * | `\d+` | `DNS records|^[A-Z]+[a-z0-9.-]+\d` | identifier | a DNS record's TTL in seconds, a property of that record (not a count) |
| * | `\d{2,5}` | `https?://[^ ]*:\d{2,5}` | identifier | a port number inside a console URL |
| * | `\d+` | `run #\d+|#\d+$` | identifier | a run or engagement number names that run; the row opens it |
| dashboard | `[\d.]+` | `External .*avg|Internal .*avg` | score | the average risk score of the external / internal assets (traced: `p.m-0.mt-2` under the gauge, not the gauge itself, which drills); the asset counts in that line drill |
| dashboard | `0` | `■` | ratio | the change between two period counts, each of which drills |
| risk-posture | `77` | `Mean asset risk` | score | mean risk score in the summary sentence; every count in the sentence drills |
| disc-discover | `.*` | `Manual only` | identifier | the CIDR target of a discovery scope |
| admin-discover | `10\.0\.0\.0/24` | `e\.g\.` | identifier | an example range in help text |
| admin-discover | `[123]` | `Discover hosts|Import as assets|Done` | identifier | wizard step numbers |
| vuln-detail | `\d+` | `^VULN-|VULN-\d+ ·` | identifier | the finding's own id |
| vuln-detail | `[\d.]+( / 10)?` | `CVSS|EPSS|/ ?100|/20|/15|/10|Severity \d|Total|Before|After|est\.` | attribute | scoring inputs and points of this one finding (CVSS, EPSS, weighted parts, before/after totals; "0.0 / 10 est." = no vector stored, base estimated from the severity band) |
| vuln-sla | `7|30|90|180|365` | `days` | target | SLA policy targets per severity (remediation windows), not counts |
| vuln-ctem-scopes,vuln-ctem | `\d+` | `Cycle \d+ live` | identifier | the cycle number of a CTEM scope |
| vuln-ctem-scopes | `[\d.]+%?` | `of real vulns|Coverage` | ratio | coverage percentage |
| risk-asset | `[\d.]+%?` | `signals|of live weight|% · muted|pts` | attribute | risk-score weights and points of one asset (each dimension row opens its breakdown). The last two (75, 4) were traced to the card footnote "Data quality 75% · 4 of 5 signals known": a completeness ratio, not a count |
| inv-register | `55` | `Inventory score` | score | the inventory data-quality score (0-100) |
| inv-history | `\d+` | `fields|Ownership|Business|Platform|Lifecycle|Identity|Network|Security|Software|Hardware` | ratio | field-change tallies inside changes (one change carries many fields); the change count beside them drills to the changes |
| asset-detail,asset-hardware,asset-software,asset-security | `.+` | `GB|DDR|Cores|Sockets|VRAM|modules installed|Version|Uptime|Signature|Engine|Signatures|Days since patch|Hotfixes installed|Encrypted` | attribute | a hardware or software attribute of this one device as reported by its agent, not a count of records |
| asset-compliance | `\d+%?` | `^\d+%$|this asset host|% of \d+ assessed|of \d+ rules assessed` | score | the CIS score ring, its pass rate, the coverage ratio ("2 of 562 rules assessed") and each co-located asset's own score; pass, fail, error and assessed counts drill |
| asset-compliance | `20\d\d` | `EOL|Benchmark v|support ends|end of life` | date | the benchmark OS's end-of-life year |
| asset-compliance | `\d+` | `IP Group|co-located|software benchmark` | pager | counts of the co-located rows listed directly under the IP-group heading |
| cis-dashboard | `[\d.]+%?` | `Pass Rate|of \d+ assessed` | ratio | pass rate and its denominator |
| cis-dashboard | `[\d,]+` | `Showing [\d,]+ of` | pager | rows shown of the rule list on screen |
| cis-asset | `[\d.]+%?` | `Pass Rate|rules assessed` | ratio | pass rate and its denominator; the status tiles beside it filter the list |
| pentest-hub | `\d+` | `\(\d+\) is paused` | identifier | the engagement id in the gate banner (the banner opens the engagement) |
| pentest-hub | `\d+%?` | `of \d+ assets scanned` | ratio | coverage percentage |
| pentest-run | `\d+(/\d+)?` | `#\d+|Coverage` | identifier | the engagement number and its scan coverage ratio |
| reports | `\d+` | `breakdowns|columns|Last \d+ months` | target | report settings (number of breakdowns, columns, months in the trend) |
| reports | `[\d,]+` | `in period|vs last month` | ratio | the sum and the month-on-month change of the trend bars, each of which drills |
| audit-log | `[\d,]+` | `entries|rows · page|Track every action` | pager | total and pager of the audit log on screen (the log is the list) |
| explore | `\d+` | `ms$| ms` | target | search time in milliseconds (Explore is agent S's page) |
| explore | `\d+` | `assets ·` | pager | the result count of the search results on screen |
| vuln-olddash | `\d+` | `open findings \(\d+%\)` | ratio | enrichment percentage; both counts beside it drill |
| software | `v?\d+(\.[\w-]+)+[\w.+-]*` | `Track as asset|Can.t track` | identifier | a software title's version (its own release name, not a count; the asset and vulnerability counts beside it open their lists) |
| software | `\d+` | `versions, below` | pager | the number of version rows listed directly under the title |

## Latest proof run (30 Nov 2026, build idash/ui)

- 1440×900, 47 routes: **unjustified dead = 0 on every page**, one window on every page, no sideways scroll
  (`idash-tools/logs/ui-dead-ui3b-1440.jsonl`; the old dashboard and three pages fixed during the run re-checked in `ui-dead-ui3c-1440.jsonl`).
- 1366×768, 47 routes: **unjustified dead = 0 on every page**, one window on every page; the two sideways scrolls found
  (discovery connections table, CTEM KPI strip) were fixed and re-checked in `ui-dead-ui3c-1366.jsonl`.
- Seen on screen: CIS library Linux 7,862 and Windows 6,982 open drawers of exactly 7,862 and 6,982 rules;
  the asset report's Total assets 245 opens 245 assets and PCI scope 0 opens an honest empty list.
