/**
 * The search bar of every module page and sub-module pane — one registry (docs/interactive/SEARCH-LEVELS.md).
 *
 * A page that already has its own bar (the kit's SmartSearch / ListBar / EntityRegister) is listed with
 * `own: true`: nothing is added there. Every other page gets <LevelSearch> at the top of its content
 * (components/search/LevelSearch.tsx, mounted once in the dashboard layout):
 *
 *   records  the bar searches the module's records through the search engine (types + optional pinned
 *            query), with the plain-language Filters; the count is "N of M <noun>"
 *   rows     the bar filters the rows listed on the page (text + one filter per column that holds a few
 *            distinct values); the count is the number of rows left on screen
 *   (unset)  decided when the page has rendered: its own bar wins, else rows when it shows a list, else records
 *
 * First match wins. `when` compares query params; '' means "absent".
 */
export type Level = {
  id: string; module: string; sub: string;
  path: RegExp; when?: Record<string, string[]>;
  own?: boolean; mode?: 'records' | 'rows';
  scope: string;                           // completes "Search …" (the placeholder states the scope)
  noun?: string;                           // what the count counts in records mode (default: records)
  types?: string[];                        // search-engine record types of this level
  base?: (m: RegExpMatchArray) => string;  // a pinned query (records of ONE asset, ONE run)
  rows?: string;                           // CSS selector of the listed rows (default: the largest table)
  pf?: string;                             // a dashboard whose cards follow the page cross-filter (?pf.*) of this entity: Enter and Filters write it
  chips?: boolean;                         // the bar shows the page filter's chips (the page has no floating chips of its own)
  pfBase?: Record<string, string>;         // the basis the cards count on (merged into the bar's count and drawer), e.g. every inventory row
  textOnly?: boolean;                      // the page applies the search text only (no record filters reach its numbers): no Filters, no count
  noCount?: boolean;                       // the bar shows no count (the page's own header carries the bar in one row)
};

// V3 F3: each bar states what it counts; `scope` must name the record type of `types` (no "on this page" for another type)
const L = (id: string, module: string, sub: string, path: RegExp, rest: Partial<Level> & { scope: string }): Level => ({ id, module, sub, path, ...rest });
const own = (id: string, module: string, sub: string, path: RegExp, scope: string, when?: Level['when']): Level => ({ id, module, sub, path, scope, when, own: true });
const VULN = ['findings', 'cves', 'advisories'];

export const LEVELS: Level[] = [
  L('performance', 'Performance', 'Dashboard', /^\/dashboard$/, { mode: 'records', pf: 'findings', scope: 'Performance: a tile or metric, or the assets and vulnerabilities behind it', types: ['assets', 'findings', 'advisories', 'hosts', 'agents', 'pentest_findings'] }),

  // the register and scan panes keep their own plain box; the level strip adopts it (scope, column filters, N of M, Search everywhere)
  L('vuln-register', 'Vulnerabilities', 'Register', /^\/vulnerabilities$/, { when: { pane: ['reg'] }, scope: 'vulnerabilities in this register', noun: 'vulnerabilities', types: ['findings'] }),
  L('vuln-scan', 'Vulnerabilities', 'Scan', /^\/vulnerabilities$/, { when: { pane: ['scan'] }, scope: 'scan results by asset or CVE', noun: 'vulnerabilities', types: ['findings', 'assets', 'cves'] }),
  L('vuln-ctem', 'Vulnerabilities', 'CTEM', /^\/vulnerabilities$/, { when: { pane: ['ctem'] }, mode: 'records', pf: 'findings', textOnly: true, chips: true, scope: 'CTEM scopes by name, owner or host', noun: 'vulnerabilities', types: ['findings'] }),
  L('vuln-overview', 'Vulnerabilities', 'Overview', /^\/vulnerabilities$/, { mode: 'records', pf: 'findings', scope: 'vulnerabilities, CVEs and advisories behind this overview', types: VULN }),
  L('vuln-sla', 'Vulnerabilities', 'SLA', /^\/vulnerabilities\/sla$/, { mode: 'records', pf: 'findings', chips: true, scope: 'the SLA list on this page', noun: 'vulnerabilities', types: ['findings'] }),
  L('vuln-exceptions', 'Vulnerabilities', 'Exceptions', /^\/vulnerabilities\/exceptions$/, { scope: 'all vulnerabilities (open one to raise or review its exception)', noun: 'vulnerabilities', types: ['findings'] }),
  L('vuln-departments', 'Vulnerabilities', 'Departments', /^\/vulnerabilities\/departments$/, { scope: 'departments and their vulnerabilities', noun: 'vulnerabilities', types: ['findings'], rows: '[data-dept-card]' }),   // cards, not a table,
  L('vuln-choke', 'Vulnerabilities', 'Choke points', /^\/vulnerabilities\/choke-points$/, { scope: 'choke points: the assets and vulnerabilities behind them', types: ['findings', 'assets'] }),
  L('vuln-ctem-scopes', 'Vulnerabilities', 'CTEM scopes', /^\/vulnerabilities\/ctem-scopes$/, { scope: 'all vulnerabilities (the records CTEM scopes are built from)', noun: 'vulnerabilities', types: ['findings'] }),
  L('vuln-reports', 'Vulnerabilities', 'Reports', /^\/vulnerabilities\/reports$/, { scope: 'all vulnerabilities (the records the reports cover)', noun: 'vulnerabilities', types: ['findings'] }),
  L('vuln-detail', 'Vulnerabilities', 'Vulnerability detail', /^\/vulnerabilities\/(\d+)$/, { mode: 'records', scope: 'the assets this vulnerability is on', noun: 'assets with this vulnerability', types: ['assets'], base: (m) => `has:findings(id=${m[1]})` }),
  L('vuln-dashboard', 'Vulnerabilities', 'Dashboard (classic)', /^\/vulnerabilities\/dashboard$/, { mode: 'records', pf: 'findings', chips: true, scope: 'vulnerabilities behind this dashboard', types: VULN }),

  // the page bar filters every card (?pf.*); the ranked list keeps its own box inside its card
  L('risk', 'Risk Posture', 'Assets', /^\/risk-posture$/, { mode: 'records', pf: 'riskAssets', scope: 'Risk Posture: the assets behind every card', noun: 'assets', types: ['assets'] }),
  L('risk-asset', 'Risk Posture', 'Asset detail', /^\/risk-posture\/asset\/(\d+)$/, { mode: 'records', scope: "this asset's open vulnerabilities", noun: 'vulnerabilities on this asset', types: ['findings'], base: (m) => `has:assets(id=${m[1]})` }),

  own('inv-register', 'Inventory', 'Register', /^\/assets$/, 'assets in the inventory register', { tab: ['inventory'] }),
  L('inv-cis-dash', 'Inventory', 'CIS dashboard', /^\/assets$/, { when: { tab: ['cis'], cis: ['', 'dashboard'] }, mode: 'records', pf: 'cisAssets', chips: true, scope: 'the assets behind the CIS dashboard', types: ['cis_rules'] }),
  L('inv-cis', 'Inventory', 'CIS', /^\/assets$/, { when: { tab: ['cis'] }, scope: 'the CIS rule library', noun: 'CIS rules', types: ['cis_rules'] }),
  L('inv-history', 'Inventory', 'History', /^\/assets$/, { when: { tab: ['history'] }, scope: 'assets (open one for its change history)', noun: 'assets', types: ['assets'] }),
  own('inv-software', 'Inventory', 'Software', /^\/assets$/, 'software installed on your assets', { tab: ['software'] }),
  own('inv-ai-overview', 'Inventory', 'AI & LLM Overview', /^\/assets\/ai-overview$/, 'AI and LLMs across your assets'),
  L('inv-agents', 'Inventory', 'Agents', /^\/assets$/, { when: { tab: ['agents'] }, scope: 'agents listed here', noun: 'agents', types: ['agents'] }),
  L('inv-overview', 'Inventory', 'Overview', /^\/assets$/, { mode: 'records', pf: 'assets', pfBase: { scope: 'all' }, chips: true, noCount: true, scope: 'the inventory: assets, their software, services and agents', types: ['assets', 'packages', 'services', 'agents'] }),
  own('asset-detail', 'Inventory', 'Asset detail (tabs and cards)', /^\/assets\/\d+$/, 'this asset, each tab and each card'),
  L('asset-history', 'Inventory', 'Asset history', /^\/assets\/\d+\/history$/, { scope: "this asset's change history" }),
  L('crit-assessments', 'Inventory', 'Criticality assessments', /^\/assets\/criticality-assessments$/, { scope: 'criticality assessments listed here', noun: 'assets', types: ['assets'] }),
  L('licenses', 'Inventory', 'Licenses', /^\/licenses$/, { scope: 'installed software packages (licence positions)', noun: 'installed packages', types: ['packages'] }),

  L('disc-overview', 'Discovery', 'Overview', /^\/asset-discovery$/, { when: { tab: ['', 'overview'] }, mode: 'records', pf: 'hosts', chips: true, scope: 'discovery: hosts found on your networks and the assets they became', types: ['hosts', 'assets'] }),
  L('disc-tabs', 'Discovery', 'Discover · Connections · Inbox · Runs', /^\/asset-discovery$/, { scope: 'the discovery list on this tab', noun: 'hosts', types: ['hosts'] }),

  L('cis-dashboard', 'CIS', 'Dashboard · plugins', /^\/compliance-plugins$/, { mode: 'records', pf: 'cisRules', chips: true, scope: 'all CIS rules', noun: 'CIS rules', types: ['cis_rules'] }),
  own('cis-library', 'CIS', 'Library', /^\/compliance-plugins\/library$/, 'CIS rules in the library'),
  own('cis-asset', 'CIS', 'Asset results', /^\/compliance-plugins\/asset\/\d+$/, 'CIS rule results of this asset'),
  own('cis-os', 'CIS', 'OS registry', /^\/compliance-plugins\/os-registry$/, 'operating systems in the registry'),
  own('cis-rule', 'CIS', 'Rule detail', /^\/compliance-plugins\/\d+$/, 'runs and controls of this rule'),
  L('cis-other', 'CIS', 'Ingest · classify', /^\/compliance-plugins\/(ingest|classify)$/, { scope: 'CIS rules (the jobs and review lists get their own search once they have rows)', noun: 'CIS rules', types: ['cis_rules'] }),
  own('my-runs', 'CIS', 'My runs', /^\/my-runs$/, 'runs: rule, benchmark, asset, who triggered it'),

  L('pentest-dash', 'AI Pentest', 'Hub dashboard', /^\/pentest$/, { when: { tab: ['', 'dashboard'] }, mode: 'records', pf: 'pentestRuns', scope: 'AI Pentest: the runs and findings behind every card', types: ['pentest_runs', 'pentest_findings'] }),
  L('pentest-hub', 'AI Pentest', 'Hub · engagements · findings · attack paths', /^\/pentest$/, { scope: 'AI Pentest: runs and what they found', types: ['pentest_runs', 'pentest_findings'] }),
  L('pentest-runs', 'AI Pentest', 'Runs', /^\/pentest\/runs$/, { scope: 'pentest runs listed here', noun: 'pentest runs', types: ['pentest_runs'] }),
  // the run's findings live on the page (the search engine does not index every scanner's run findings): the bar filters the rows
  // the page lists; `rows` is fixed because the run's stages mount and unmount boxes of their own
  L('pentest-run', 'AI Pentest', 'Run detail', /^\/pentest\/runs?\/(\d+)(\/.*)?$/, { mode: 'rows', scope: 'findings of this pentest run' }),

  own('advisories', 'Advisories', 'Advisories', /^\/advisories$/, 'advisories: title, CVE, source, product'),
  own('advisories-history', 'Advisories', 'Match history', /^\/advisories\/history$/, 'match runs'),

  own('ai-observability', 'AI Observability', 'Sessions and insights', /^\/ai\/observability(\/.*)?$/, 'AI sessions, sources and turns'),

  own('agents', 'Agents', 'Agents', /^\/admin\/agents$/, 'agents'),
  own('connectors', 'Connectors', 'Connectors', /^\/admin\/connectors$/, 'connections'),
  own('cloud-connectors', 'Connectors', 'Cloud connectors', /^\/admin\/cloud-connectors$/, 'cloud connectors'),
  own('integrations-connections', 'Integrations', 'Connections', /^\/integrations\/connections$/, 'connections'),
  L('integrations-exceptions', 'Integrations', 'Exceptions', /^\/integrations\/exceptions$/, { scope: 'scanner findings and their exceptions', noun: 'vulnerabilities', types: ['findings'] }),
  L('integrations', 'Integrations', 'Integrations · scan flows', /^\/(integrations|scan-flows(\/hosted)?)$/, { scope: 'the list on this page' }),

  L('reports', 'Reports', 'Builder · saved · scheduled', /^\/reports$/, { scope: 'reports on this page', noun: 'reports', types: ['reports'] }),

  own('admin-users', 'Admin', 'Users', /^\/admin\/users$/, 'users'),
  L('admin-teams', 'Admin', 'Teams', /^\/admin\/teams$/, { scope: 'teams', noun: 'teams', types: ['teams'] }),
  own('admin-roles', 'Admin', 'Roles', /^\/admin\/roles$/, 'roles'),
  own('admin-departments', 'Admin', 'Departments', /^\/admin\/departments$/, 'departments'),
  own('audit-log', 'Admin', 'Audit log', /^\/admin\/audit-logs$/, 'audit log entries'),
  L('admin-other', 'Admin', 'Other admin lists', /^\/(admin(\/usage|\/ai-usage|\/organization)?|users)$/, { scope: 'the list on this page' }),

  own('explore', 'Search results', 'Search results', /^\/search$/, 'any record type, related to the others'),
];

export function findLevel(pathname: string, params: URLSearchParams | null | undefined): { level: Level; m: RegExpMatchArray } | null {
  for (const level of LEVELS) {
    const m = pathname.match(level.path);
    if (m && Object.entries(level.when ?? {}).every(([k, vs]) => vs.includes(params?.get(k) ?? ''))) return { level, m };
  }
  return null;
}
