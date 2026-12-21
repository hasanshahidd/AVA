/**
 * CIS hardening — two entities behind the CIS drills (home dashboard, compliance plugins), which count
 * through the same `applyCisAssetFilters` / `applyCisResultFilters`, so a tile number IS its drawer total.
 *
 * cisAssets  — one row per inventory asset as GET /compliance-plugins/assets-overview lists it.
 *   Filter keys: coverage (scanned · awaiting = benchmark matched, never scanned · unmapped = no benchmark) ·
 *   band (strong ≥85% · moderate 55–84% · weak <55% · unscored; pass % = passed / (passed + failed)) ·
 *   family (OS family) · benchmark (matched benchmark) · has_failures · id.
 *
 * cisResults — one row per CHECK RESULT (asset × rule), the latest run of each approved rule, from
 *   GET /compliance-plugins/per-asset-coverage for every scanned asset.
 *   Filter keys: status (passed · failed · error · skipped · running) · severity · rule (plugin id) ·
 *   benchmark · asset (asset id) · family. Rules never run on an asset are not results and are left out.
 *
 * shortcut: one coverage request per scanned asset (cached 60 s), as the dashboard already does for its
 * failing assets. Add a server-side aggregate if scanned estates grow into the hundreds.
 */
import apiClient from '@/lib/api';
import { dec, type Filters } from '../filters';
import { Mark, matches } from '../mark';
import { rememberName } from '../names';
import { SEV, sevOf, utc } from '../tokens';
import { registerUrl } from './describe';
import type { EntityDef, Facet, GroupCount } from './types';

export type CisAssetRow = {
  id: number; name: string; host_name?: string | null; ip_address?: string | null; os_family?: string | null;
  matched_benchmark?: string | null; last_scan_at?: string | null; scanned_rules?: number; passed?: number; failed?: number;
  errored?: number; criticality?: string | null; _groupLabel?: string; _family?: string;
};
export type CisResultRow = {
  plugin_id: number; rule_id: string; title: string; severity: string | null; benchmark: string; status: string;
  started_at?: string | null; asset_id: number | null; asset_name: string; family: string;
};

/** Canonical CIS pass rate = passed / (passed + failed); errors and skips are left out. */
export const cisRate = (passed: number, failed: number): number | null => (passed + failed > 0 ? Math.round((passed / (passed + failed)) * 100) : null);
export const cisRateOf = (a: CisAssetRow) => cisRate(a.passed || 0, a.failed || 0);
// scanned = the asset has a CIS run (the backend's assets-overview totals.scanned: last_scan_at), even when its results
// are from a benchmark it no longer matches; such an asset has no pass rate (band 'unscored')
export const cisCoverage = (a: CisAssetRow) => ((a.scanned_rules || 0) > 0 || a.last_scan_at ? 'scanned' : a.matched_benchmark ? 'awaiting' : 'unmapped');
export const cisBand = (a: CisAssetRow) => { const r = cisRateOf(a); return r == null ? 'unscored' : r >= 85 ? 'strong' : r >= 55 ? 'moderate' : 'weak'; };
export const prettyBenchmark = (raw?: string | null) => (raw ? raw.replace(/^CIS_/, '').replace(/_Benchmark_/, ' ').replace(/_/g, ' ').trim() : 'No benchmark');
const familyOf = (a: CisAssetRow) => (a._family || a.os_family || 'unknown').toLowerCase();
const lower = (s?: string | null) => String(s ?? '').trim().toLowerCase() || 'none';
const pass = (v: string, f?: string) => {
  if (!f) return true;
  const inc = dec.include(f).map((x) => x.toLowerCase()), exc = dec.exclude(f).map((x) => x.toLowerCase());
  return (!inc.length || inc.includes(v)) && !exc.includes(v);
};

/** The assets a filter set means. Pure. */
export function applyCisAssetFilters<T extends CisAssetRow>(all: T[], f: Filters, q?: string, matchOn?: string[]): T[] {
  const fails = dec.bool(f.has_failures);
  const fields = matchOn?.length ? matchOn : ['name', 'host_name', 'ip_address', 'matched_benchmark'];
  const text = (q ?? f.q ?? '').trim();
  return all.filter((a) =>
    pass(cisCoverage(a), f.coverage) && pass(cisBand(a), f.band) && pass(familyOf(a), f.family) && pass(lower(a.matched_benchmark), f.benchmark) &&
    pass(String(a.id), f.id) && (fails == null || ((a.failed || 0) > 0) === fails) &&
    matches(text, ...fields.map((k) => (a as Record<string, unknown>)[k] as string)));
}
/** The check results a filter set means. Pure. */
export function applyCisResultFilters<T extends CisResultRow>(all: T[], f: Filters, q?: string, matchOn?: string[]): T[] {
  const fields = matchOn?.length ? matchOn : ['rule_id', 'title', 'asset_name', 'benchmark'];
  const text = (q ?? f.q ?? '').trim();
  return all.filter((r) =>
    pass(r.status, f.status) && pass(sevOf(r.severity), f.severity) && pass(String(r.plugin_id), f.rule) && pass(lower(r.benchmark), f.benchmark) &&
    pass(String(r.asset_id), f.asset) && pass(r.family, f.family) &&
    matches(text, ...fields.map((k) => (r as Record<string, unknown>)[k] as string)));
}

/* ---------- loading (shared with the dashboard) ---------- */
type Overview = { groups?: { os_family: string; label: string; count: number; assets: CisAssetRow[] }[] };
type Cached<T> = { at: number; data: Promise<T> };
const TTL = 60_000;
let assetCache: Cached<CisAssetRow[]> | null = null;
let lastAssets: CisAssetRow[] = [];
export const flattenCisAssets = (o?: Overview | null): CisAssetRow[] =>
  (o?.groups ?? []).flatMap((g) => (g.assets ?? []).map((a) => ({ ...a, _groupLabel: g.label, _family: g.os_family })));
export function loadCisAssets(): Promise<CisAssetRow[]> {
  if (!assetCache || Date.now() - assetCache.at > TTL) {
    const data = apiClient.get('/compliance-plugins/assets-overview').then((r) => {
      lastAssets = flattenCisAssets(r.data as Overview);
      for (const a of lastAssets) rememberName('asset', a.id, a.name);   // "Asset: <name>" chips on CIS drills
      return lastAssets;
    });
    data.catch(() => { assetCache = null; });
    assetCache = { at: Date.now(), data };
  }
  return assetCache.data;
}
const covCache = new Map<number, Cached<CisResultRow[]>>();
/** Drop what is cached (the fixture harness page swaps the data source). */
export const resetCisCache = () => { assetCache = null; covCache.clear(); };
/** One asset's results: the latest run of every approved rule that HAS run on it. */
export function loadCisResultsFor(a: CisAssetRow): Promise<CisResultRow[]> {
  const hit = covCache.get(a.id);
  if (hit && Date.now() - hit.at < TTL) return hit.data;
  const data = apiClient.get('/compliance-plugins/per-asset-coverage', { params: { asset_id: a.id } }).then((r) =>
    ((r.data?.rules ?? []) as CisResultRow[]).filter((x) => x.status !== 'never_run').map((x) => ({ ...x, asset_id: a.id, asset_name: a.name, family: familyOf(a) })));
  data.catch(() => covCache.delete(a.id));
  covCache.set(a.id, { at: Date.now(), data });
  return data;
}
/** One teammate's results: their latest run of each rule (GET /compliance-plugins/per-user-results), the rows
 *  behind their pass rate on the CIS Plugins page. Keyed by the id the runs are recorded under. */
const userCache = new Map<string, Cached<CisResultRow[]>>();
function loadCisUserResults(user: string): Promise<CisResultRow[]> {
  const hit = userCache.get(user);
  if (hit && Date.now() - hit.at < TTL) return hit.data;
  const data = apiClient.get('/compliance-plugins/per-user-results', { params: { user_id: user } }).then((r) => (r.data?.rules ?? []) as CisResultRow[]);
  data.catch(() => userCache.delete(user));
  userCache.set(user, { at: Date.now(), data });
  return data;
}
/** Every result on the scanned assets a filter set can touch (asset / family / benchmark narrow the fan-out);
 *  with `user`: that user's own latest runs instead of the fleet's. */
export async function loadCisResults(f: Filters = {}): Promise<CisResultRow[]> {
  if (f.user) return loadCisUserResults(f.user);
  const assets = (await loadCisAssets()).filter((a) => (a.scanned_rules || 0) > 0 && pass(String(a.id), f.asset) && pass(familyOf(a), f.family));
  return (await Promise.all(assets.map(loadCisResultsFor))).flat();
}

const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);
const COVERAGE = [{ value: 'scanned', label: 'Scanned' }, { value: 'awaiting', label: 'Awaiting scan' }, { value: 'unmapped', label: 'No benchmark mapped' }];
const BANDS = [{ value: 'strong', label: 'Strong · ≥85%' }, { value: 'moderate', label: 'Moderate · 55–84%' }, { value: 'weak', label: 'Weak · <55%' }, { value: 'unscored', label: 'Not scored' }];
const STATUSES = [{ value: 'passed', label: 'Passed' }, { value: 'failed', label: 'Failed' }, { value: 'error', label: 'Errored' }, { value: 'skipped', label: 'Not applicable' }, { value: 'running', label: 'Running' }];
const SEVS = ['critical', 'high', 'medium', 'low', 'info'].map((s) => ({ value: s, label: SEV[sevOf(s)].label, color: SEV[sevOf(s)].c }));
const optLabel = (opts: { value: string; label: string }[], v: string) => opts.find((o) => o.value === v)?.label ?? (v === 'none' ? 'None' : v);
const count = <T,>(rows: T[], key: (r: T) => string, lab: (k: string, r: T) => string): GroupCount[] => {
  const out = new Map<string, GroupCount>();
  for (const r of rows) { const k = key(r); out.set(k, { key: k, label: lab(k, r), count: (out.get(k)?.count ?? 0) + 1 }); }
  return Array.from(out.values()).sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
};
const sorter = <T,>(sorts: Record<string, (a: T, b: T) => number>, sort: string | undefined, fallback: string) => {
  const s = sort ?? fallback, key = s.replace(/^-/, ''), dir = s.startsWith('-') ? -1 : 1;
  return (rows: T[]) => (sorts[key] ? [...rows].sort((a, b) => sorts[key](a, b) * dir) : rows);
};

/* ---------- cisAssets ---------- */
const ASSET_FACETS: Facet[] = [
  { key: 'coverage', label: 'Scan coverage', type: 'enum', options: COVERAGE },
  { key: 'band', label: 'Hardening', type: 'enum', options: BANDS },
  { key: 'family', label: 'OS family', type: 'enum' },
  { key: 'benchmark', label: 'Benchmark', type: 'enum' },
  { key: 'has_failures', label: 'Failing checks', type: 'bool', trueLabel: 'Has failing checks', falseLabel: 'No failing checks' },
  { key: 'id', label: 'Asset', type: 'text', pick: false },
];
const ASSET_SORTS: Record<string, (a: CisAssetRow, b: CisAssetRow) => number> = {
  rate: (a, b) => (cisRateOf(a) ?? 101) - (cisRateOf(b) ?? 101),
  failed: (a, b) => (a.failed || 0) - (b.failed || 0),
  name: (a, b) => a.name.localeCompare(b.name),
  last_scan: (a, b) => (utc(a.last_scan_at)?.getTime() ?? 0) - (utc(b.last_scan_at)?.getTime() ?? 0),
};
const assetGroup = (a: CisAssetRow, by: string) => (by === 'coverage' ? cisCoverage(a) : by === 'band' ? cisBand(a) : by === 'family' ? familyOf(a) : lower(a.matched_benchmark));
const assetGroupLabel = (k: string, a: CisAssetRow, by: string) =>
  (by === 'coverage' ? optLabel(COVERAGE, k) : by === 'band' ? optLabel(BANDS, k) : by === 'family' ? a._groupLabel || cap(k) : prettyBenchmark(a.matched_benchmark));

export const cisAssets: EntityDef<CisAssetRow> = {
  key: 'cisAssets', label: 'asset (CIS)', plural: 'assets (CIS)', implemented: true,
  registerPath: '/assets',
  // The inventory register has no CIS filters, so hand it the exact assets (once the drawer has loaded them).
  toRegisterUrl: (f, o) => {
    const ids = applyCisAssetFilters(lastAssets, f).map((a) => a.id);
    return ids.length && ids.length <= 150 ? registerUrl('/assets', { scope: 'all', id: ids.join(',') }, o, { tab: 'inventory' }) : '/assets?tab=cis';
  },
  fetch: async (f, o) => {
    const rows = sorter(ASSET_SORTS, o.sort, 'rate')(applyCisAssetFilters(await loadCisAssets(), f, o.q, o.matchOn));
    return { rows: rows.slice(o.skip, o.skip + o.limit), total: rows.length };
  },
  groups: async (f, by, o) => count(applyCisAssetFilters(await loadCisAssets(), f, o?.q, o?.matchOn), (a) => assetGroup(a, by), (k, a) => assetGroupLabel(k, a, by)),
  rowKey: (a) => a.id,
  rowHref: (a) => `/assets/${a.id}`,
  // one level deeper: this asset's failing checks
  rowDrill: (a) => ((a.failed || 0) > 0 ? { entity: 'cisResults', filters: { asset: String(a.id), status: 'failed' }, title: `Failing CIS checks on ${a.name}` } : null),
  defaultSort: 'rate',
  title: (f) => {
    const bits = [f.coverage && `Coverage: ${dec.include(f.coverage).map((v) => optLabel(COVERAGE, v)).join(' or ')}`, f.band && `Hardening: ${dec.include(f.band).map((v) => optLabel(BANDS, v)).join(' or ')}`,
      f.family && `OS family: ${f.family}`, f.benchmark && `Benchmark: ${prettyBenchmark(f.benchmark)}`, f.has_failures && (dec.bool(f.has_failures) ? 'Has failing checks' : 'No failing checks'), f.id && `Asset: ${f.id}`].filter(Boolean);
    return bits.length ? `Assets by CIS hardening · ${bits.join(' · ')}` : 'All assets by CIS hardening';
  },
  facets: ASSET_FACETS,
  groupBys: [{ key: 'coverage', label: 'Scan coverage' }, { key: 'band', label: 'Hardening' }, { key: 'family', label: 'OS family' }, { key: 'benchmark', label: 'Benchmark' }],
  searchFields: [{ key: 'name', label: 'Name' }, { key: 'host_name', label: 'Host name' }, { key: 'ip_address', label: 'IP address' }, { key: 'matched_benchmark', label: 'Benchmark' }],
  columns: [
    {
      key: 'name', label: 'Asset', sort: 'name', text: (a) => a.name,
      render: (a, { q }) => (
        <span className="block min-w-0">
          <span className="block truncate font-medium text-[#0F172A]" title={a.name}><Mark text={a.name} q={q} /></span>
          <span className="block truncate text-[10.5px] text-[#94A3B8]">{a._groupLabel || a.os_family || '—'}{a.ip_address ? ` · ${a.ip_address}` : ''}</span>
        </span>
      ),
    },
    { key: 'benchmark', label: 'Benchmark', width: 190, text: (a) => prettyBenchmark(a.matched_benchmark), render: (a, { q }) => <span className="block truncate text-[#334155]" title={a.matched_benchmark ?? ''}><Mark text={prettyBenchmark(a.matched_benchmark)} q={q} /></span> },
    { key: 'coverage', label: 'Coverage', width: 96, text: (a) => optLabel(COVERAGE, cisCoverage(a)), render: (a) => <span className="text-[#334155]">{optLabel(COVERAGE, cisCoverage(a))}</span> },
    { key: 'failed', label: 'Failing', width: 60, align: 'right', sort: 'failed', text: (a) => String(a.failed || 0), render: (a) => <b className="font-semibold tabular-nums" style={{ color: (a.failed || 0) > 0 ? SEV.critical.ink : '#64748B' }}>{(a.failed || 0).toLocaleString()}</b> },
    { key: 'rate', label: 'Pass %', width: 60, align: 'right', sort: 'rate', text: (a) => (cisRateOf(a) == null ? '' : `${cisRateOf(a)}%`), render: (a) => (cisRateOf(a) == null ? <span className="text-[#94A3B8]">N/S</span> : <b className="font-semibold tabular-nums text-[#0F172A]">{cisRateOf(a)}%</b>) },
  ],
};

/* ---------- cisResults ---------- */
const RESULT_FACETS: Facet[] = [
  { key: 'status', label: 'Result', type: 'enum', options: STATUSES },
  { key: 'severity', label: 'Severity', type: 'enum', options: SEVS },
  { key: 'rule', label: 'Rule', type: 'text' },
  { key: 'benchmark', label: 'Benchmark', type: 'enum' },
  { key: 'asset', label: 'Asset', type: 'text' },
  { key: 'family', label: 'OS family', type: 'enum' },
  { key: 'user', label: 'Run by (user id)', type: 'text', pick: false },   // a teammate's own latest runs (CIS Plugins panel)
];
const SEV_RANK = ['info', 'low', 'medium', 'high', 'critical'];
const RESULT_SORTS: Record<string, (a: CisResultRow, b: CisResultRow) => number> = {
  severity: (a, b) => SEV_RANK.indexOf(sevOf(a.severity)) - SEV_RANK.indexOf(sevOf(b.severity)),
  rule: (a, b) => a.rule_id.localeCompare(b.rule_id, undefined, { numeric: true }),
  asset: (a, b) => a.asset_name.localeCompare(b.asset_name),
  status: (a, b) => a.status.localeCompare(b.status),
};
const resultGroup = (r: CisResultRow, by: string) => (by === 'status' ? r.status : by === 'severity' ? sevOf(r.severity) : by === 'asset' ? String(r.asset_id) : by === 'rule' ? String(r.plugin_id) : lower(r.benchmark));
const resultGroupLabel = (k: string, r: CisResultRow, by: string) =>
  (by === 'status' ? optLabel(STATUSES, k) : by === 'severity' ? SEV[sevOf(k)].label : by === 'asset' ? r.asset_name : by === 'rule' ? `${r.rule_id} ${r.title}` : prettyBenchmark(r.benchmark));

export const cisResults: EntityDef<CisResultRow> = {
  key: 'cisResults', label: 'CIS check result', plural: 'CIS check results', implemented: true,
  registerPath: '/assets',
  toRegisterUrl: (f) => (f.asset && !f.asset.includes(',') ? `/compliance-plugins/asset/${encodeURIComponent(f.asset)}` : '/assets?tab=cis'),
  fetch: async (f, o) => {
    const rows = sorter(RESULT_SORTS, o.sort, '-severity')(applyCisResultFilters(await loadCisResults(f), f, o.q, o.matchOn));
    return { rows: rows.slice(o.skip, o.skip + o.limit), total: rows.length };
  },
  groups: async (f, by, o) => count(applyCisResultFilters(await loadCisResults(f), f, o?.q, o?.matchOn), (r) => resultGroup(r, by), (k, r) => resultGroupLabel(k, r, by)),
  rowKey: (r) => `${r.asset_id}:${r.plugin_id}`,
  rowHref: (r) => (r.asset_id ? `/compliance-plugins/asset/${r.asset_id}` : null),   // a teammate's run with no asset has no page
  defaultSort: '-severity',
  title: (f) => {
    const st = f.status ? dec.include(f.status).map((v) => optLabel(STATUSES, v)).join(' or ') : 'All';
    const bits = [f.severity && `Severity: ${dec.include(f.severity).map((v) => SEV[sevOf(v)].label).join(' or ')}`, f.rule && `Rule #${f.rule}`, f.benchmark && `Benchmark: ${prettyBenchmark(f.benchmark)}`,
      f.asset && `Asset: ${f.asset}`, f.family && `OS family: ${f.family}`, f.user && 'run by one teammate (their latest run of each rule)'].filter(Boolean);
    return [`CIS check results · ${st}`, ...bits].join(' · ');
  },
  facets: RESULT_FACETS,
  groupBys: [{ key: 'status', label: 'Result' }, { key: 'severity', label: 'Severity' }, { key: 'asset', label: 'Asset' }, { key: 'rule', label: 'Rule' }, { key: 'benchmark', label: 'Benchmark' }],
  searchFields: [{ key: 'rule_id', label: 'Rule id' }, { key: 'title', label: 'Rule title' }, { key: 'asset_name', label: 'Asset' }, { key: 'benchmark', label: 'Benchmark' }],
  columns: [
    {
      key: 'rule', label: 'Check', sort: 'rule', text: (r) => `${r.rule_id} ${r.title}`,
      render: (r, { q }) => (
        <span className="block min-w-0">
          <span className="block truncate font-medium text-[#0F172A]" title={r.title}><Mark text={r.title} q={q} /></span>
          <span className="block truncate text-[10.5px] text-[#94A3B8]"><Mark text={r.rule_id} q={q} /> · {prettyBenchmark(r.benchmark)}</span>
        </span>
      ),
    },
    { key: 'asset', label: 'Asset', width: 150, sort: 'asset', text: (r) => r.asset_name, render: (r, { q }) => <span className="block truncate text-[#334155]" title={r.asset_name}><Mark text={r.asset_name} q={q} /></span> },
    { key: 'severity', label: 'Severity', width: 78, sort: 'severity', text: (r) => SEV[sevOf(r.severity)].label, render: (r) => <span className="font-semibold" style={{ color: SEV[sevOf(r.severity)].ink }}>{SEV[sevOf(r.severity)].label}</span> },
    { key: 'status', label: 'Result', width: 70, sort: 'status', text: (r) => optLabel(STATUSES, r.status), render: (r) => <span style={{ color: r.status === 'failed' ? SEV.critical.ink : r.status === 'passed' ? '#047857' : '#64748B' }}>{optLabel(STATUSES, r.status)}</span> },
  ],
};
