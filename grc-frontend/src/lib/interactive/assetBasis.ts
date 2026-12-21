/**
 * assetBasis — THE one definition of "which assets does this filter set mean". The `assets` entity
 * (Drill Drawer, peek, CSV), the Inventory register (/assets?tab=inventory&f.*) and every asset tile
 * count through `applyAssetFilters`, so a tile number, its drawer total and the register total are the
 * same computation over the same rows.
 *
 * Rows   = GET /assets (every inventory row) joined with GET /estate-overview/tags (the bucket each
 *          asset is counted under on every estate-overview dimension, from the same backend pass as
 *          the overview tiles) and the advisory matches.
 * Bases  — three, all explicit in the filters:
 *   (default)   managed hosts: every inventory row EXCEPT uncredentialed sweep hosts (owner rule: a
 *               sweep-only host is not managed inventory; it shows only when asked for)
 *   scope=all   every inventory row, sweep-only hosts included (the estate-overview basis)
 *   rollup=1    one row per logical asset: an external registrable domain = ONE asset, its
 *               subdomains folded in (the "N assets" headline basis). Roll-up happens BEFORE the
 *               other filters, on the domain's own row, exactly as the register counts its chips.
 * An explicit `id` filter or `scan_mode=uncredential` also lifts the default exclusion.
 *
 * shortcut: the whole inventory is loaded once (cached 30 s) and filtered in the browser, as the
 * register already does. Move the filters server-side past ~10k assets.
 */
import apiClient from '@/lib/api';
import { dnsName, isExternalAsset, rollupAssets } from '@/lib/domains';
import { startsFromAllRows } from './assetScope';
import { dec, type Filters } from './filters';
import { matches } from './mark';
import { rememberName } from './names';
import type { ITAsset } from '@/types';
import type { Facet, FacetOption } from './entities/types';

export type EstateTags = Partial<{
  side: string; cls: string; sub: string; os: string; os_line: string; hosting: string; verification: string; root: string;
  crit: string; owner: boolean; cis: boolean; seen30: boolean; seen: string; eol: string; life: string; life_set: boolean;
  env: string; dclass: string; origin: string; mgmt: string; team: string; in_scope: boolean; cde: boolean; ephi: boolean;
  regulated: string; probed: boolean; tls_expired: boolean; tls_expiring: boolean; hw: boolean; posture: boolean; cap: boolean; cap_cpu: boolean; cap_ram: boolean; cap_disk: boolean; val: boolean; sw: boolean; fa: boolean;
}>;
/** An inventory row as GET /assets returns it (+ the joined tags). Structural, so the register's ITAsset rows fit. */
export type AssetRec = Partial<Omit<ITAsset, 'id' | 'name'>> & {
  id: number; name: string; tags?: EstateTags; advisories?: number;
  is_internet_facing?: boolean | null; owning_team?: string | null; owning_team_name?: string | null; dns_aliases?: string[] | null;
  os_normalized?: string | null; os_family?: string | null; os_version?: string | null; manufacturer?: string | null; model?: string | null;
  /** connectors that report this asset (GET /assets) */
  reported_by?: { provider: string; label?: string | null; category?: string | null }[] | null;
  /** hosts: names of the software on it that is not an asset yet (GET /assets), so search finds a host by what it runs */
  software_names?: string[] | null;
  /** tracked software: the host it runs on (the register nests it there) */
  parent_asset_id?: number | null;
};

/* ---------- derivations (moved here from the register so both sides share them) ---------- */
export const critOf = (a: AssetRec) => String(a.criticality || '').toLowerCase();
export const hasCia = (a: AssetRec) => !!(a.confidentiality_rating && a.integrity_rating && a.availability_rating);
export const isStale = (a: AssetRec) => (a.last_seen_at ? (Date.now() - new Date(a.last_seen_at).getTime()) / 864e5 > 30 : false);
export const exposed = (a: AssetRec) => !!(a.internet_facing || a.is_internet_facing);
const REPO_RE = /(github\.com|gitlab\.com|bitbucket\.org)|\.git(\/|$)/i;
const IP_RE = /^\d{1,3}(\.\d{1,3}){3}$/;
const DOMAIN_RE = /^[a-z0-9-]+(\.[a-z0-9-]+)+$/i;
/** Software tracked on a host (nested under it in the register): not a host itself (backend it_assets/hosts.py). */
export const runsOnHost = (a: AssetRec) => a.parent_asset_id != null;
const DB_RE = /postgres|mysql|mariadb|sql server|mssql|oracle|mongo|redis|db2/i;
/** Scan lane — derived from real signals, because the stored asset_type is unreliable. */
export const laneOf = (a: AssetRec): string => {
  // software on a host is never a Host row: a database is its own lane, the rest reads as software
  if (runsOnHost(a)) return DB_RE.test(`${a.os_normalized || ''} ${a.name || ''}`) ? 'database' : 'software';
  const t = String(a.asset_type || '').toLowerCase();
  const name = a.name || ''; const host = a.host_name || '';
  const ports: number[] = a.open_ports || [];
  if (t === 'repository' || REPO_RE.test(name) || REPO_RE.test(host)) return 'repo';
  if (t === 'container' || t === 'kubernetes' || t === 'k8s') return 'container';
  if (t === 'cloud') return 'cloud';
  if (t === 'database' || ports.some((p) => [1433, 1521, 3306, 5432, 6379, 27017].includes(p))) return 'database';
  if (ports.some((p) => [88, 389, 636].includes(p))) return 'ad';
  if (t === 'web' || a.scan_mode === 'easm' || (!!a.internet_facing && DOMAIN_RE.test(name) && !IP_RE.test(name))) return 'web';
  return 'host';
};
export const LANE_LABEL: Record<string, string> = { web: 'External / Web', host: 'Host', database: 'Database', ad: 'Active Directory', cloud: 'Cloud', repo: 'Code / Repo', container: 'Container / K8s', software: 'Software on a host' };
/** 3-mode discovery bucket; a null scan_mode (manual / import) folds into Credential. */
export const modeOf = (a: AssetRec): 'easm' | 'credential' | 'uncredential' =>
  a.scan_mode === 'easm' ? 'easm' : a.scan_mode === 'uncredential' ? 'uncredential' : 'credential';
export const agentManaged = (a: AssetRec) => a.origin_source === 'agent';
export const sideOf = (a: AssetRec) => a.tags?.side ?? (isExternalAsset(a) ? 'external' : 'internal');
/** Owner assigned: the estate-overview rule (owner_id or primary owner) when tags are loaded, else the name. */
export const owned = (a: AssetRec) => (a.tags ? !!a.tags.owner : !!a.owner_name);
const seenOf = (a: AssetRec) => {
  if (a.tags?.seen) return a.tags.seen;
  if (!a.last_seen_at) return 'never';
  const d = Math.floor((Date.now() - new Date(a.last_seen_at).getTime()) / 864e5);
  return d <= 7 ? 'd7' : d <= 30 ? 'd30' : d <= 90 ? 'd90' : 'old';
};

/* ---------- dimensions: one table drives the facets, the matcher and the group-by ---------- */
type Dim = { key: string; label: string; type: 'enum' | 'bool' | 'text'; get: (a: AssetRec) => unknown; options?: FacetOption[]; trueLabel?: string; falseLabel?: string };
const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);
const opts = (...v: (string | [string, string])[]): FacetOption[] => v.map((x) => (typeof x === 'string' ? { value: x, label: cap(x.replace(/_/g, ' ')) } : { value: x[0], label: x[1] }));
const tag = (k: keyof EstateTags) => (a: AssetRec) => a.tags?.[k];
const CRIT_COLOR: Record<string, string> = { critical: '#991B1B', high: '#EA580C', medium: '#F59E0B', low: '#2563EB' };
export const CRIT_KEYS = ['critical', 'high', 'medium', 'low'];

/**
 * Risk band of each asset, from the risk engine (GET /risk-posture/dashboard) — the same rows the Risk Posture
 * page scores, so `band=severe` selects the same hosts on both pages. Loaded only when a band filter is in play
 * (`fetchRiskBands`); until then every asset reads as `unknown` (Unscored). Deliberately not imported from
 * entities/riskAssets: that file reads departments from here.
 */
let riskBands: Map<number, string> | null = null;
let riskBandsAt = 0;
let riskBandsLoad: Promise<Map<number, string>> | null = null;
export function fetchRiskBands(): Promise<Map<number, string>> {
  if (!riskBandsLoad || Date.now() - riskBandsAt > 60_000) {
    riskBandsAt = Date.now();
    riskBandsLoad = apiClient.get('/risk-posture/dashboard').then((r) => {
      riskBands = new Map(((r.data?.assets ?? []) as { id: number; band?: { label?: string } }[]).map((a) => [a.id, (a.band?.label || 'unknown').toLowerCase()]));
      return riskBands;
    });
    riskBandsLoad.catch(() => { riskBandsLoad = null; });
  }
  return riskBandsLoad;
}
const BANDS: [string, string][] = [['severe', 'Severe'], ['elevated', 'Elevated'], ['watch', 'Watch'], ['contained', 'Contained'], ['unknown', 'Unscored']];

const DIMS: Dim[] = [
  { key: 'criticality', label: 'Criticality', type: 'enum', get: (a) => (CRIT_KEYS.includes(critOf(a)) ? critOf(a) : 'none'), options: [...CRIT_KEYS.map((c) => ({ value: c, label: cap(c), color: CRIT_COLOR[c] })), { value: 'none', label: 'Not rated' }] },
  { key: 'lane', label: 'Type', type: 'enum', get: laneOf, options: Object.entries(LANE_LABEL).map(([value, label]) => ({ value, label })) },
  { key: 'scan_mode', label: 'Discovery', type: 'enum', get: modeOf, options: opts(['easm', 'External (EASM)'], ['credential', 'Credentialed'], ['uncredential', 'Uncredentialed']) },
  { key: 'side', label: 'Side', type: 'enum', get: sideOf, options: opts(['external', 'External'], ['internal', 'Internal']) },
  { key: 'band', label: 'Risk band', type: 'enum', get: (a) => riskBands?.get(a.id) ?? 'unknown', options: BANDS.map(([value, label]) => ({ value, label })) },
  { key: 'status', label: 'Status', type: 'enum', get: (a) => a.status, options: opts('active', 'inactive', 'decommissioned') },
  { key: 'agent', label: 'Agent', type: 'bool', get: agentManaged, trueLabel: 'Agent-managed', falseLabel: 'No agent' },
  { key: 'on_host', label: 'Software on a host', type: 'bool', get: runsOnHost, trueLabel: 'Software on a host', falseLabel: 'Host / device' },
  { key: 'internet_facing', label: 'Internet-facing', type: 'bool', get: exposed, trueLabel: 'Internet-facing', falseLabel: 'Not internet-facing' },
  { key: 'pci', label: 'PCI scope', type: 'bool', get: (a) => !!a.cde_environment, trueLabel: 'In PCI scope', falseLabel: 'Not in PCI scope' },
  { key: 'hipaa', label: 'HIPAA scope', type: 'bool', get: (a) => !!a.ephi_environment, trueLabel: 'In HIPAA scope', falseLabel: 'Not in HIPAA scope' },
  { key: 'owned', label: 'Owner', type: 'bool', get: owned, trueLabel: 'Owner assigned', falseLabel: 'Without an owner' },
  { key: 'assessed', label: 'CIA assessed', type: 'bool', get: hasCia, trueLabel: 'CIA assessed', falseLabel: 'CIA not assessed' },
  { key: 'formally_assessed', label: 'Criticality assessment', type: 'bool', get: tag('fa'), trueLabel: 'Approved criticality assessment', falseLabel: 'No approved criticality assessment' },
  { key: 'has_findings', label: 'Open findings', type: 'bool', get: (a) => (a.open_findings ?? 0) > 0, trueLabel: 'Has open findings', falseLabel: 'No open findings' },
  { key: 'advisory', label: 'Advisory', type: 'bool', get: (a) => (a.advisories ?? 0) > 0, trueLabel: 'Advisory-affected', falseLabel: 'Not advisory-affected' },
  { key: 'stale', label: 'Stale', type: 'bool', get: isStale, trueLabel: 'Not seen for 30+ days', falseLabel: 'Seen in 30 days / never seen' },
  { key: 'seen', label: 'Last seen', type: 'enum', get: seenOf, options: opts(['d7', 'Seen ≤7 days'], ['d30', '8–30 days'], ['d90', '31–90 days'], ['old', 'Over 90 days'], ['never', 'Never seen']) },
  { key: 'seen30', label: 'Seen in 30 days', type: 'bool', get: tag('seen30'), trueLabel: 'Seen in the last 30 days', falseLabel: 'Not seen in 30 days' },
  { key: 'cls', label: 'Class', type: 'enum', get: tag('cls') },
  { key: 'sub', label: 'Kind', type: 'enum', get: tag('sub') },
  { key: 'os', label: 'OS family', type: 'enum', get: tag('os') },
  { key: 'os_line', label: 'OS version', type: 'enum', get: tag('os_line') },
  { key: 'verification', label: 'Outside-in check', type: 'enum', get: tag('verification') },
  { key: 'hosting', label: 'Hosting', type: 'enum', get: tag('hosting') },
  { key: 'root', label: 'Domain', type: 'enum', get: tag('root') },
  { key: 'probed', label: 'Probed', type: 'bool', get: tag('probed'), trueLabel: 'Probed outside-in', falseLabel: 'Not yet probed' },
  { key: 'tls_expired', label: 'TLS expired', type: 'bool', get: tag('tls_expired'), trueLabel: 'TLS certificate expired', falseLabel: 'TLS not expired' },
  { key: 'tls_expiring', label: 'TLS expiring', type: 'bool', get: tag('tls_expiring'), trueLabel: 'TLS expiring ≤30 days', falseLabel: 'TLS not expiring soon' },
  { key: 'tls', label: 'TLS certificate', type: 'enum', get: (a) => (a.tags?.tls_expired ? 'expired' : a.tags?.tls_expiring ? 'expiring' : 'none'), options: opts(['expired', 'Expired'], ['expiring', 'Expiring ≤30 days'], ['none', 'Valid / not observed']) },
  { key: 'capacity', label: 'Capacity', type: 'bool', get: tag('cap'), trueLabel: 'CPU / memory / disk recorded', falseLabel: 'No capacity recorded' },
  // the hosts behind each SUM on the Estate scale card
  { key: 'has_cpu', label: 'CPU cores', type: 'bool', get: tag('cap_cpu'), trueLabel: 'CPU cores recorded', falseLabel: 'No CPU cores recorded' },
  { key: 'has_ram', label: 'Memory', type: 'bool', get: tag('cap_ram'), trueLabel: 'Memory recorded', falseLabel: 'No memory recorded' },
  { key: 'has_disk', label: 'Storage', type: 'bool', get: tag('cap_disk'), trueLabel: 'Storage recorded', falseLabel: 'No storage recorded' },
  { key: 'has_value', label: 'Value', type: 'bool', get: tag('val'), trueLabel: 'Value recorded', falseLabel: 'No value recorded' },
  { key: 'software', label: 'Software', type: 'bool', get: tag('sw'), trueLabel: 'Software inventoried', falseLabel: 'Software not inventoried' },
  { key: 'cis', label: 'CIS', type: 'bool', get: tag('cis'), trueLabel: 'CIS benchmarked', falseLabel: 'No CIS benchmark run' },
  { key: 'eol', label: 'End-of-life', type: 'enum', get: tag('eol'), options: opts(['past', 'Past end-of-life'], ['soon', 'Due ≤90 days'], ['known', 'Dated, later'], ['none', 'No EOL date']) },
  { key: 'lifecycle', label: 'Lifecycle', type: 'enum', get: (a) => a.tags?.life ?? a.lifecycle_state ?? a.status },
  { key: 'life_set', label: 'Lifecycle set', type: 'bool', get: tag('life_set'), trueLabel: 'Lifecycle set', falseLabel: 'Lifecycle not set' },
  { key: 'environment', label: 'Environment', type: 'enum', get: (a) => a.tags?.env ?? a.environment ?? 'unset', options: opts('production', 'staging', 'development', 'test', ['dr', 'DR'], 'other', ['unset', 'Not set']) },
  { key: 'data_class', label: 'Data class', type: 'enum', get: (a) => a.tags?.dclass ?? a.data_classification ?? 'unset', options: opts('restricted', 'confidential', 'internal', 'public', ['unset', 'Not set']) },
  { key: 'origin', label: 'Origin', type: 'enum', get: (a) => a.tags?.origin ?? a.origin_source ?? 'unknown', options: opts(['easm', 'External discovery'], ['network_sweep', 'Network discovery'], ['connect', 'Credentialed connect'], ['agent', 'Endpoint agent'], ['import', 'Imported register'], ['manual', 'Manual entry'], 'unknown') },
  { key: 'mgmt', label: 'Management', type: 'enum', get: tag('mgmt'), options: opts(['managed', 'Managed (agent or login)'], ['discovered', 'Auto-discovered'], ['baseline', 'Pre-existing / manual']) },
  { key: 'in_scope', label: 'Regulatory scope', type: 'bool', get: tag('in_scope'), trueLabel: 'In a regulatory scope', falseLabel: 'In no regulatory scope' },
  { key: 'regulated', label: 'Regulated data', type: 'enum', get: tag('regulated') },
  { key: 'hw', label: 'Hardware', type: 'bool', get: tag('hw'), trueLabel: 'Hardware profiled', falseLabel: 'Hardware not profiled' },
  { key: 'posture', label: 'Endpoint posture', type: 'bool', get: tag('posture'), trueLabel: 'Endpoint posture read', falseLabel: 'Endpoint posture not read' },
  { key: 'team', label: 'Team', type: 'enum', get: (a) => a.tags?.team ?? a.owning_team ?? a.department },
  { key: 'owner', label: 'Owner name', type: 'enum', get: (a) => a.owner_name },
  { key: 'department', label: 'Department', type: 'enum', get: (a) => a.department },
  { key: 'location', label: 'Location', type: 'enum', get: (a) => a.location },
  { key: 'os_family', label: 'Operating system', type: 'enum', get: (a) => a.os_family },
  { key: 'asset_type', label: 'Stored type', type: 'enum', get: (a) => a.asset_type },
  { key: 'subnet', label: 'Subnet', type: 'enum', get: (a) => a.network_segment },
];
const DIM = new Map(DIMS.map((d) => [d.key, d]));

export const ASSET_FACETS: Facet[] = [
  ...DIMS.map(({ key, label, type, options, trueLabel, falseLabel }) => ({ key, label, type, options, trueLabel, falseLabel })),
  { key: 'rollup', label: 'Roll-up', type: 'bool', trueLabel: 'One row per domain', falseLabel: 'Every host' },
  { key: 'scope', label: 'Scope', type: 'enum', options: [{ value: 'all', label: 'All hosts, sweep-only included' }] },
  { key: 'id', label: 'Asset', type: 'text', pick: false },
  { key: 'reported_by', label: 'Reported by', type: 'enum', pick: false },   // its own dropdown in the register's Filters panel
];

/** A row's value on a dimension as the filter string that selects it ('none' = no value; bool = '1' / '0'). */
export function assetValue(a: AssetRec, key: string): string {
  const d = DIM.get(key);
  if (!d) return 'none';
  const v = d.get(a);
  return d.type === 'bool' ? (v ? '1' : '0') : String(v ?? '').trim().toLowerCase() || 'none';
}
/** Display label of a dimension value (keeps the server's own casing, e.g. "Web application"). */
export function assetValueLabel(a: AssetRec, key: string): string {
  const d = DIM.get(key);
  const v = assetValue(a, key);
  if (!d) return v;
  if (d.type === 'bool') return (v === '1' ? d.trueLabel : d.falseLabel) ?? v;
  return d.options?.find((o) => o.value === v)?.label ?? (v === 'none' ? 'Not set' : String(d.get(a) ?? v));
}
const passList = (v: string, f: string) => {
  const inc = dec.include(f).map((x) => x.toLowerCase()), exc = dec.exclude(f).map((x) => x.toLowerCase());
  return (!inc.length || inc.includes(v)) && !exc.includes(v);
};

/** An asset reported by several connectors matches if any of them is picked, and drops if any is excluded. */
const passAny = (vs: string[], f: string) => {
  const inc = dec.include(f).map((x) => x.toLowerCase()), exc = dec.exclude(f).map((x) => x.toLowerCase());
  return (!inc.length || vs.some((v) => inc.includes(v))) && !vs.some((v) => exc.includes(v));
};
export const reporters = (a: AssetRec) => (a.reported_by ?? []).map((r) => String(r.provider).toLowerCase());

export const SEARCH_FIELDS: { key: string; label: string; get: (a: AssetRec) => (string | null | undefined)[] }[] = [
  { key: 'name', label: 'Name', get: (a) => [a.name] },
  { key: 'host_name', label: 'Host name', get: (a) => [a.host_name, ...(a.dns_aliases ?? [])] },
  { key: 'ip_address', label: 'IP address', get: (a) => [a.ip_address] },
  { key: 'owner', label: 'Owner / team', get: (a) => [a.owner_name, a.department, a.owning_team_name, a.owning_team] },
  { key: 'os', label: 'Operating system', get: (a) => [a.os_normalized, a.os_family, a.os_version, a.tags?.os_line] },
  { key: 'vendor', label: 'Vendor / model', get: (a) => [a.vendor, a.manufacturer, a.model] },
  { key: 'location', label: 'Location / subnet', get: (a) => [a.location, a.network_segment] },
  { key: 'kind', label: 'Class / kind', get: (a) => [a.tags?.cls, a.tags?.sub, a.device_type] },
  { key: 'software', label: 'Installed software', get: (a) => a.software_names ?? [] },
];

/** The rows a filter set means (see the bases in the header). Pure. */
export function applyAssetFilters<T extends AssetRec>(all: T[], f: Filters, q?: string, matchOn?: string[]): T[] {
  const everything = startsFromAllRows(f);   // rule + self-check: assetScope.ts
  let rows = everything ? all : all.filter((a) => modeOf(a) !== 'uncredential');
  if (dec.bool(f.rollup)) rows = rollupAssets(rows, isExternalAsset, dnsName) as T[];
  const tests: ((a: AssetRec) => boolean)[] = [];
  for (const [key, raw] of Object.entries(f)) {
    const d = DIM.get(key);
    if (key === 'id') tests.push((a) => passList(String(a.id), raw));
    else if (key === 'reported_by') tests.push((a) => passAny(reporters(a), raw));
    else if (!d) continue;                                  // scope / rollup / q / match / unknown keys
    else if (d.type === 'bool') { const want = dec.bool(raw); tests.push((a) => !!d.get(a) === want); }
    else tests.push((a) => passList(assetValue(a, key), raw));
  }
  const text = (q ?? f.q ?? '').trim();
  if (text) {
    const on = matchOn?.length ? matchOn : dec.list(f.match);
    const fields = SEARCH_FIELDS.filter((s) => !on.length || on.includes(s.key));
    tests.push((a) => fields.some((s) => matches(text, ...s.get(a))));
  }
  return tests.length ? rows.filter((a) => tests.every((t) => t(a))) : rows;
}

/* ---------- loading ---------- */
const SHARE_MS = 10_000;
const shared = new Map<string, { at: number; done: boolean; p: Promise<any> }>();
/** GET `url` once for the callers that ask while it is in flight or up to 10 s after it answered (loadAssets reads
 *  these lists first, then the overview's cards mount and ask again). `fresh` (after an edit) always refetches;
 *  a failed answer is never reused. */
export function sharedGet<T = any>(url: string, fresh = false): Promise<T> {
  const hit = shared.get(url);
  if (!fresh && hit && (!hit.done || Date.now() - hit.at < SHARE_MS)) return hit.p;
  const entry = { at: Date.now(), done: false, p: apiClient.get(url).then((r) => r.data) };
  entry.p.then(() => { entry.done = true; entry.at = Date.now(); }, () => { if (shared.get(url) === entry) shared.delete(url); });
  shared.set(url, entry);
  return entry.p;
}
// `fresh === true` only: react-query passes its context object as the first argument when these are a queryFn
export const fetchEstateTags = async (fresh?: unknown): Promise<Record<string, EstateTags>> => {
  try { return ((await sharedGet('/estate-overview/tags', fresh === true))?.tags ?? {}) as Record<string, EstateTags>; } catch { return {}; }
};
export const fetchAdvisoryCounts = async (fresh?: unknown): Promise<Map<number, number>> => {
  const m = new Map<number, number>();
  try { for (const g of (await sharedGet('/advisories/affected-assets', fresh === true))?.assets ?? []) m.set(g.asset_id, (g.items ?? []).length); } catch { /* advisories module off: nobody is affected */ }
  return m;
};
let rowsCache: { at: number; rows: Promise<AssetRec[]> } | null = null;
/** GET /assets (every inventory row). The register's own query always fetches it fresh; loadAssets reuses that answer
 *  for 30 s (its own cache window), so the Inventory page downloads the list once, not twice. */
export function fetchAssetRows(fresh = false, timeout?: number): Promise<AssetRec[]> {
  if (fresh || !rowsCache || Date.now() - rowsCache.at > 30_000) {
    const rows = apiClient.get('/assets', { params: { limit: 100000 }, ...(timeout ? { timeout } : {}) }).then((r) => r.data as AssetRec[]);
    rows.catch(() => { if (rowsCache?.rows === rows) rowsCache = null; });
    rowsCache = { at: Date.now(), rows };
  }
  return rowsCache.rows;
}
export const withTags = <T extends { id: number }>(rows: T[], tags?: Record<string, EstateTags> | null, adv?: Map<number, number> | null): (T & { tags?: EstateTags; advisories?: number })[] =>
  rows.map((a) => ({ ...a, tags: tags?.[String(a.id)], advisories: adv?.get(a.id) ?? 0 }));

let cache: { at: number; rows: Promise<AssetRec[]> } | null = null;
/** Every inventory row with its tags. Cached 30 s; `fresh` forces a reload (after an edit). */
export function loadAssets(fresh = false): Promise<AssetRec[]> {
  if (fresh || !cache || Date.now() - cache.at > 30_000) {
    const rows = Promise.all([
      fetchAssetRows(fresh).then((a) => a ?? []),
      fetchEstateTags(fresh), fetchAdvisoryCounts(fresh),
    ]).then(([a, t, adv]) => {
      for (const x of a) rememberName('asset', x.id, x.name);   // any "Asset: <id>" chip then reads the name
      return withTags(a, t, adv);
    });
    rows.catch(() => { cache = null; });
    cache = { at: Date.now(), rows };
  }
  return cache.rows;
}
