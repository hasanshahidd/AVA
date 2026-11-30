# Search at every level

Global (the palette, Ctrl+K) → module → sub-module → sub-sub-module. Every page of the product navigation has one bar that states its scope, has Filters, shows "N of M" and keeps its text in the URL; "Search everywhere for '…'" hands the text and the filters that apply to the palette, and a palette group's "Search inside <module>" opens that module's bar pre-filled.

Registry: `grc-frontend/src/lib/interactive/searchLevels.ts` (bar host: `components/search/LevelSearch.tsx`, mounted in `(dashboard)/layout.tsx`). Checked by `idash-tools/flows/s-search.mjs` at 1440×900 and 1366×768.

| Module | Sub-module | Sub-sub-module | Bar present | Scope (placeholder) | Filters | Count before → typed / rows | Text restored on reload | 1440×900 | 1366×768 |
|---|---|---|---|---|---|---|---|---|---|
| Performance | Dashboard |  | yes: module bar (searches the records) | Search Performance: a tile or metric, or the assets and vulnerabilities behind it | yes | 1328 → 61 / 18 | yes | pass | pass |
| Vulnerabilities | Overview |  | yes: module bar (searches the records) | Search vulnerabilities, CVEs and advisories behind this overview | yes | 1349 → 95 / 24 | yes | pass | pass |
| Vulnerabilities | Register |  | yes: page box, scope stated | Search vulnerabilities in this register: title, CVE ID | yes | 206 → 206 / 206 | yes | pass | pass |
| Vulnerabilities | CTEM |  | yes: module bar (searches the records) | Search the vulnerabilities CTEM works on | yes | 167 → 51 / 50 | yes | pass | pass |
| Vulnerabilities | Scan |  | yes: page box, scope stated | Search scanned assets or CVEs | yes | 58 → 58 / 58 | yes | pass | pass |
| Vulnerabilities | SLA |  | yes: module bar (filters the rows) | Search the SLA list on this page | yes | 5 → 0 / 0 | yes | pass | pass |
| Vulnerabilities | Exceptions |  | yes: module bar (searches the records) | Search the exceptions on this page | yes | 167 → 51 / 50 | yes | pass | pass |
| Vulnerabilities | Departments |  | yes: page box, scope stated | Search departments in this list | yes | 0 → 0 / 0 | yes | pass | pass |
| Vulnerabilities | Choke points |  | yes: module bar (searches the records) | Search choke points: the assets and vulnerabilities behind them | yes | 412 → 53 / 10 | yes | pass | pass |
| Vulnerabilities | CTEM scopes |  | yes: module bar (searches the records) | Search CTEM scopes on this page | yes | 167 → 51 / 50 | yes | pass | pass |
| Vulnerabilities | Reports |  | yes: module bar (searches the records) | Search vulnerability reports on this page | yes | 167 → 51 / 50 | yes | pass | pass |
| Risk Posture | Assets |  | yes: own bar (kit) | Search assets…  ( / ) | yes | 243 → 41 / 6 | yes | pass | pass |
| Risk Posture | Asset detail |  | yes: module bar (searches the records) | Search this asset's open vulnerabilities | yes | 104 → 51 / 50 | yes | pass | pass |
| Inventory | Overview |  | yes: module bar (searches the records) | Search the inventory: assets, their software, services and agents | yes | 618 → 54 / 18 | yes | pass | pass |
| Inventory | Register |  | yes: own bar (kit) | Search assets…  ( / ) | yes | 243 → 41 / 41 | yes | pass | pass |
| Inventory | CIS |  | yes: module bar (searches the records) | Search CIS results listed here | yes | 31553 → 31553 / 0 | yes | pass | pass |
| Inventory | History |  | yes: module bar (searches the records) | Search asset changes listed here | yes | 245 → 2 / 2 | yes | pass | pass |
| Inventory | Agents |  | yes: module bar (filters the rows) | Search agents listed here | yes | 5 → 0 / 0 | yes | pass | pass |
| Inventory | Asset detail |  | yes: own bar (kit) | Search this asset: package, service, IP, MAC, CPU, account, CVE, change | yes | 2 → 2 / 3 | yes | pass | pass |
| Inventory | Asset detail | hardware | yes: own bar (kit) | Search this asset: package, service, IP, MAC, CPU, account, CVE, change | yes | 2 → 2 / 3 | yes | pass | pass |
| Inventory | Asset detail | software | yes: own bar (kit) | Search this asset: package, service, IP, MAC, CPU, account, CVE, change | yes | 31 → 31 / 31 | yes | pass | pass |
| Inventory | Asset detail | vulnerabilities | yes: own bar (kit) | Search this asset: package, service, IP, MAC, CPU, account, CVE, change | yes | 104 → 104 / 10 | yes | pass | pass |
| Inventory | Asset history |  | yes: page box, scope stated | Search the change history of this asset: field or value | yes | 0 → 0 / 0 | yes | pass | pass |
| Inventory | Criticality assessments |  | yes: module bar (filters the rows) | Search criticality assessments listed here | yes | 4 → 1 / 1 | yes | pass | pass |
| Inventory | Licenses |  | yes: page box, scope stated | Search entitlements: publisher, product, PO | yes | 0 → 0 / 0 | yes | pass | pass |
| Discovery | Overview |  | yes: module bar (searches the records) | Search discovery: hosts found on your networks and the assets they became | yes | 964 → 2 / 2 | yes | pass | pass |
| Discovery | Discover |  | yes: module bar (searches the records) | Search the discovery list on this tab | yes | 719 → 0 / 0 | yes | pass | pass |
| Discovery | Connections |  | yes: own bar (kit) | Search hosts: IP, name, MAC, vendor, port, OS…  ( / ) | yes | 60 → 1 / 1 | yes | pass | pass |
| Discovery | Inbox |  | yes: page box, scope stated | Search hostname, IP or evidence | yes | 100 → 100 / 100 | yes | pass | pass |
| Discovery | Runs |  | yes: page box, scope stated | Search run or campaign | yes | 14 → 14 / 14 | yes | pass | pass |
| CIS | Dashboard · plugins |  | yes: page box, scope stated | Search all CIS rules: rule id, title, section, benchmark | yes | 500 → 500 / 500 | yes | pass | pass |
| CIS | Library |  | yes: own bar (kit) | Search CIS rules in the library: rule id, title, section, benchmark | yes | – → 0 / 0 | yes | pass | pass |
| CIS | Asset results |  | yes: own bar (kit) | Search CIS rule results of this asset | yes | 537 → 159 / 50 | yes | pass | pass |
| CIS | My runs |  | yes: own bar (kit) | Search runs: rule, benchmark, asset, who triggered it | yes | 3 → 0 / 0 | yes | pass | pass |
| AI Pentest | Hub |  | yes: module bar (searches the records) | Search AI Pentest: runs and what they found | yes | 6 → 0 / 0 | yes | pass | pass |
| AI Pentest | Engagements |  | yes: own bar (kit) | Search engagements: target, run ID, CVE, tool | yes | 6 → 0 / 0 | yes | pass | pass |
| AI Pentest | Findings |  | yes: own bar (kit) | Search pentest findings: title, CVE, host, tool, run | yes | 205 → 39 / 39 | yes | pass | pass |
| AI Pentest | Attack paths |  | yes: module bar (searches the records) | Search AI Pentest: runs and what they found | yes | 6 → 6 / 0 | yes | pass | pass |
| AI Pentest | Runs |  | yes: module bar (searches the records) | Search AI Pentest: runs and what they found | yes | 6 → 0 / 0 | yes | pass | pass |
| AI Pentest | Run detail |  | yes: module bar (filters the rows) | Search findings of this pentest run | yes | 0 → 0 / 0 | yes | pass | pass |
| Advisories | Advisories |  | yes: own bar (kit) | Search advisories: title, CVE, source, product | yes | 197 → 121 / 146 | yes | pass | pass |
| Agents | Agents |  | yes: own bar (kit) | Search agents: name, host name, IP, OS, version | yes | 0 → 0 / 0 | yes | pass | pass |
| Connectors | Connectors |  | yes: own bar (kit) | Search providers and connections: name, provider, category, console URL | yes | 2 → 1 / 0 | yes | pass | pass |
| Integrations | Integrations |  | yes: own bar (kit) | Search scanner findings: title, CVE, host, finding ID | yes | 13 → 4 / 4 | yes | pass | pass |
| Integrations | Connections |  | yes: own bar (kit) | Search scanner connections: name, scanner, console URL | yes | 1 → 0 / 0 | yes | pass | pass |
| Reports | Reports |  | yes: module bar (searches the records) | Search reports on this page | yes | 1 → 0 / 0 | yes | pass | pass |
| Admin | Users |  | yes: own bar (kit) | Search user accounts | yes | 14 → 3 / 3 | yes | pass | pass |
| Admin | Teams |  | yes: own bar (kit) | Search teams | yes | 3 → 0 / 0 | yes | pass | pass |
| Admin | Roles |  | yes: own bar (kit) | Search roles | yes | 5 → 3 / 3 | yes | pass | pass |
| Admin | Departments |  | yes: own bar (kit) | Search departments | yes | 16 → 5 / 5 | yes | pass | pass |
| Admin | Audit log |  | yes: own bar (kit) | Search audit log entries: person, action, module, record id, IP address | yes | 50 → 50 / 50 | yes | pass | pass |
| Explore | Explore |  | yes: own box | Search assets by name, IP address, CVE, software | yes | 245 → – | – | pass | pass |
| Vulnerabilities | Vulnerability detail |  | yes: module bar (searches the records) | Search the assets this vulnerability is on | yes | 1 → 1 / 0 | yes | pass | pass |
| Vulnerabilities | Dashboard (classic) |  | yes: module bar (searches the records) | Search vulnerabilities behind this dashboard | yes | 1349 → 1349 / 0 | yes | pass | pass |
| CIS | Ingest |  | yes: module bar (searches the records) | Search CIS rules (the jobs and review lists get their own search once they have rows) | yes | 31553 → 9394 / 8 | yes | pass | pass |
| CIS | OS registry |  | yes: own bar (kit) | Search operating systems in the registry | yes | 0 → 0 / 0 | yes | pass | pass |
| Advisories | Match history |  | yes: own bar (kit) | Search match runs: label, who ran it | yes | 0 → 0 / 0 | yes | pass | pass |
| Connectors | Cloud connectors |  | yes: own bar (kit) | Search cloud connectors: name, provider, account, status | yes | 0 → 0 / 0 | yes | pass | pass |
| Integrations | Exceptions |  | yes: module bar (searches the records) | Search scanner findings and their exceptions | yes | 167 → 51 / 50 | yes | pass | pass |
| Integrations | Scan flows |  | yes: module bar (filters the rows) | Search the list on this page | yes | 0 → 0 / 0 | yes | pass | pass |
| Integrations | Scan flows | hosted | yes: module bar (filters the rows) | Search the list on this page | yes | 1 → 0 / 0 | yes | pass | pass |
| Admin | Usage |  | yes: module bar (filters the rows) | Search the list on this page | yes | 0 → 0 / 0 | yes | pass | pass |
| Admin | AI usage |  | yes: page box, scope stated | Search usage by module or feature | yes | 0 → 0 / 0 | yes | pass | pass |

**63 of 63 pages have a bar. Checks: 126 pass, 0 fail (both sizes).**

## Cross-level

| From | Text | Opened | Groups in the palette |
|---|---|---|---|
| Risk Posture — Search everywhere | win | palette "win" | assets 2, findings 51, cves 36, advisories 8, packages 10, services 42, cis_rules 9394, tickets 54 |
| Inventory register — Search everywhere | superior | palette "superior", filters: Criticality: high | assets 235, hosts 235 |
| Vulnerabilities overview — Search everywhere | ssl | palette "ssl" | findings 25, cves 2, advisories 1, cis_rules 160, tickets 27 |
| Vulnerabilities SLA — Search everywhere | ssl | palette "ssl" | findings 25, cves 2, advisories 1, cis_rules 160, tickets 27 |
| Advisories — Search everywhere | windows | palette "windows" | assets 2, findings 50, cves 32, advisories 4, packages 6, services 40, cis_rules 9324, tickets 51 |
| Asset software — Search everywhere | ssl | palette "ssl" | findings 25, cves 2, advisories 1, cis_rules 160, tickets 27 |
| palette "win" — Search inside (findings) | win | /vulnerabilities?pane=reg&f.q=win&ls.q=win | bar: "win" (Search vulnerabilities in this register: title, CV) |
| palette "win" — Search inside (assets) | win | /assets?tab=inventory&f.q=win&ls.q=win | bar: "win" (Search assets…  ( / )) |
| palette "win" — Search inside (advisories) | win | /advisories?f.q=win&ls.q=win | bar: "win" (Search advisories: title, CVE, source, product…) |
| palette "win" — Search inside (hosts) | win | no such group for this text | bar: ""  |

## Spec ↔ vulnerability

- Asset 296 › Software › spec menu on "Python Launcher 3.13.7150.0" › "Open findings where it is installed" → 104 findings (`/search?q=type:finding has:assets(pkg="Python Launcher"=3.13.7150.0)`)
- python < 3.12 → 1 asset(s) → 104 findings → 25 CVEs

## The bar's count is a control

- One record type (e.g. Risk Posture asset detail, Vulnerabilities CTEM): the count opens the drill drawer with the same Explore query (entity `searchResults`); drawer total = the number (51 = 51, 20 = 20 at both sizes, `flows/s-count.mjs`).
- Several record types: the count opens the grouped matches under the bar.
- A page-local list with no record type (rows bars, adopted boxes): the count scrolls to the rows it counts and outlines them; its tooltip says so.

## Filters per record type (palette, Explore, module bars)

Values and counts come from `GET /search/filters` (the tenant's own records). A filter that cannot reach the chosen record types is hidden, with "applies to …".

| Record type | Filters ("via X": the filter rides on the related X) |
|---|---|
| Assets | Severity (via findings), Vulnerability status (via findings), Asset type, Criticality, Department, Owner, Operating system, Internal / External, Known exploited (CISA KEV) (via findings), Exploitable (public exploit) (via findings), First seen (via findings), Last seen |
| Vulnerabilities | Severity, Vulnerability status, Asset type (via assets), Criticality (via assets), Department (via assets), Owner (via assets), Operating system (via assets), Internal / External (via assets), Known exploited (CISA KEV), Exploitable (public exploit), First seen, Last seen (via assets) |
| CVEs | Severity, Vulnerability status (via findings), Asset type (via assets), Criticality (via assets), Department (via assets), Owner (via assets), Operating system (via assets), Internal / External (via assets), Known exploited (CISA KEV), Exploitable (public exploit) (via findings), First seen (via findings), Last seen (via assets) |
| Advisories | Severity, Vulnerability status (via findings), Asset type (via assets), Criticality (via assets), Department (via assets), Owner (via assets), Operating system (via assets), Internal / External (via assets), Known exploited (CISA KEV) (via cves), Exploitable (public exploit) (via findings), First seen (via findings), Last seen (via assets) |
| Hosts found by discovery | Asset type (via assets), Criticality (via assets), Department (via assets), Owner (via assets), Operating system, Internal / External (via assets), Last seen (via assets) |
| Software | Asset type (via assets), Criticality (via assets), Department (via assets), Owner (via assets), Operating system (via assets), Internal / External (via assets), Last seen (via assets) |
| Services | Asset type (via assets), Criticality (via assets), Department (via assets), Owner (via assets), Operating system (via assets), Internal / External (via assets), Last seen (via assets) |
| Agents | Asset type (via assets), Criticality (via assets), Department (via assets), Owner (via assets), Operating system, Internal / External (via assets), Last seen (via assets) |
| Pentest runs | Severity (via pentest findings), Asset type (via assets), Criticality (via assets), Department (via assets), Owner (via assets), Operating system (via assets), Internal / External (via assets), Last seen (via assets) |
| Pentest findings | Severity, Asset type (via assets), Criticality (via assets), Department (via assets), Owner (via assets), Operating system (via assets), Internal / External (via assets), Last seen (via assets) |
| CIS rules, Reports, Users, Departments, Teams, Help Desk tickets | none: found by name only; a picked filter leaves them out and the palette says so |

