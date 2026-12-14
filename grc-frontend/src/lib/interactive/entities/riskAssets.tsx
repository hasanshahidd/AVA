/**
 * riskAssets — assets as scored by GET /risk-posture/dashboard (managed inventory; the backend already
 * leaves ad-hoc pentest targets and uncredentialed sweep hosts out).
 *
 * Two bases, explicit in the filters (the Risk Posture page counts with the same `applyRiskFilters`):
 *   (default)  every scored host
 *   rollup=1   one row per managed asset: an external registrable domain = ONE asset that takes the
 *              highest score and the worst band among its names (MIRRORS risk_posture/service.py
 *              compute_tenant_posture; each row carries the backend's own `unit` key). A rolled-up row
 *              that stands for several hosts drills into them (unit=<key>).
 * Filter keys: band · criticality (critical|high|medium|low|na) · side (external|internal) · scored ·
 * dim (a score dimension: only assets measured on it, ranked by the points it adds — shown per row) ·
 * has_vulns · no_controls · unit · id · rollup · department (the inventory record's department, joined by
 * asset id: `withDepartments`; the Risk Posture page joins its own rows with the same function).
 */
import apiClient from '@/lib/api';
import { loadAssets } from '../assetBasis';
import { dec, type Filters } from '../filters';
import { Mark, matches } from '../mark';
import { SEV, type Tone } from '../tokens';
import { registerUrl } from './describe';
import type { EntityDef, Facet, GroupCount } from './types';

export type RiskRow = {
  id: number; name: string; host_name?: string | null; asset_type?: string | null; criticality?: string | null;
  is_external?: boolean | null; unit?: string | null; owner_id?: number | null; department?: string | null;
  score: number | null; band: { label: string; description?: string }; data_quality: number;
  known_dimensions: string[]; contributions: Record<string, number>;
  /** points connector data / AI governance added (dim "added.connector" / "added.ai" filters on them) */
  added?: { connector: number; ai: number };
  cis_pass_rate?: number | null; active_vulns?: number | null; control_coverage_pct?: number | null; active_risks?: number | null;
  /** set by applyRiskFilters: hosts a rolled-up row stands for · points of the filtered dimension */
  _hosts?: number; _pts?: number;
};

export const RISK_BANDS = ['severe', 'elevated', 'watch', 'contained', 'unknown'] as const;
export const RISK_BAND_TONE: Record<string, Tone> = {
  severe: { ...SEV.critical, label: 'Severe' }, elevated: { ...SEV.high, label: 'Elevated' }, watch: { ...SEV.medium, label: 'Watch' },
  contained: { label: 'Contained', c: '#047857', ink: '#047857', bg: '#E7F5EE' }, unknown: { ...SEV.info, label: 'Unscored' },
};
export const RISK_DIM: Record<string, string> = {
  vuln: 'Vulnerabilities', cis: 'CIS hardening gap', cia: 'Business-impact value', ctrl: 'Control gap', risk: 'Linked risks',
  hygiene: 'Exposure hygiene', exploitability: 'Exploitability', exposure: 'Internet exposure', business: 'Business impact', subdomains: 'Subdomain exposure',
};
const RANK: Record<string, number> = { severe: 4, elevated: 3, watch: 2, contained: 1, unknown: 0 };
export const riskBand = (a: RiskRow) => (a.band?.label && a.band.label in RANK ? a.band.label : 'unknown');
export const riskCrit = (a: RiskRow) => { const c = (a.criticality || '').toLowerCase(); return !c || /not assessed/.test(c) ? 'na' : c; };
const side = (a: RiskRow) => (a.is_external ? 'external' : 'internal');
const unitOf = (a: RiskRow) => a.unit ?? `id:${a.id}`;
/** filter value of a row's department (lower case; `none` = no department on the inventory record) */
export const riskDept = (a: RiskRow) => (a.department || '').trim().toLowerCase() || 'none';
/** The scored rows with the department of their inventory record (risk rows do not carry one). */
export const withDepartments = <T extends RiskRow>(rows: T[], assets: { id: number; department?: string | null }[]): T[] => {
  const dept = new Map(assets.map((a) => [a.id, a.department ?? null]));
  return rows.map((r) => ({ ...r, department: dept.get(r.id) ?? null }));
};

/** One row per managed asset (see header). The representative is the highest-scoring name; band = the worst. */
export function rollUnits(all: RiskRow[]): RiskRow[] {
  const units = new Map<string, RiskRow>();
  for (const a of all) {
    const k = unitOf(a), u = units.get(k);
    if (!u) { units.set(k, { ...a, unit: k, _hosts: 1 }); continue; }
    const band = RANK[riskBand(a)] > RANK[riskBand(u)] ? a.band : u.band;
    const rep = (a.score ?? -1) > (u.score ?? -1) ? a : u;
    units.set(k, { ...rep, unit: k, band, _hosts: (u._hosts ?? 1) + 1 });
  }
  return Array.from(units.values());
}
const passList = (v: string, f?: string) => {
  if (!f) return true;
  const inc = dec.include(f).map((x) => x.toLowerCase()), exc = dec.exclude(f).map((x) => x.toLowerCase());
  return (!inc.length || inc.includes(v)) && !exc.includes(v);
};
const addedKey = (dim: string) => (dim === 'added.connector' ? 'connector' : dim === 'added.ai' ? 'ai' : null);
/** The rows a filter set means. Pure; the page's tile numbers and this entity's totals both come from it. */
export function applyRiskFilters(all: RiskRow[], f: Filters, q?: string, matchOn?: string[]): RiskRow[] {
  const scored = dec.bool(f.scored), vulns = dec.bool(f.has_vulns), noCtrl = dec.bool(f.no_controls);
  const fields = matchOn?.length ? matchOn : ['name', 'host_name', 'asset_type'];
  const text = (q ?? f.q ?? '').trim();
  return (dec.bool(f.rollup) ? rollUnits(all) : all).filter((a) =>
    passList(String(a.id), f.id) && passList(unitOf(a).toLowerCase(), f.unit) && passList(riskBand(a), f.band) &&
    passList(riskCrit(a), f.criticality) && passList(side(a), f.side) && passList(riskDept(a), f.department) &&
    (scored == null || (a.score != null) === scored) &&
    (vulns == null || ((a.active_vulns ?? 0) > 0) === vulns) &&
    (noCtrl == null || (!a.is_external && (a.control_coverage_pct ?? 0) === 0) === noCtrl) &&
    (!f.dim || (addedKey(f.dim) ? (a.added?.[addedKey(f.dim)!] ?? 0) > 0 : (a.known_dimensions ?? []).includes(f.dim))) &&
    matches(text, ...fields.map((k) => (a as Record<string, unknown>)[k] as string)),
  ).map((a) => (f.dim ? { ...a, _pts: (addedKey(f.dim) ? a.added?.[addedKey(f.dim)!] : a.contributions?.[f.dim]) ?? 0 } : a));
}

type Dash = { assets: RiskRow[]; sweep_hosts?: RiskRow[] };
let cache: { at: number; data: Promise<Dash> } | null = null;
/** `withSweep`: also the uncredentialed sweep hosts, scored outside the roll-up (Compare shows their own score). */
export function loadRisk(withSweep = false): Promise<RiskRow[]> {
  if (!cache || Date.now() - cache.at > 30_000) {
    const data = apiClient.get('/risk-posture/dashboard').then((r) => r.data as Dash);
    data.catch(() => { cache = null; });
    cache = { at: Date.now(), data };
  }
  // a department is context, not the score: if the inventory list cannot be read the rows still load (department = not set)
  return Promise.all([cache.data, loadAssets().catch(() => [])]).then(([d, inv]) => withDepartments([...(d.assets ?? []), ...(withSweep ? d.sweep_hosts ?? [] : [])], inv));
}

const top = (a: RiskRow): [string, number] => Object.entries(a.contributions || {}).reduce((m, e) => (e[1] > m[1] ? e : m), ['', 0] as [string, number]);
const SORTS: Record<string, (a: RiskRow, b: RiskRow) => number> = {
  score: (a, b) => (a.score ?? -1) - (b.score ?? -1),
  pts: (a, b) => (a._pts ?? top(a)[1]) - (b._pts ?? top(b)[1]),
  name: (a, b) => a.name.localeCompare(b.name),
  criticality: (a, b) => ['na', 'low', 'medium', 'high', 'critical'].indexOf(riskCrit(a)) - ['na', 'low', 'medium', 'high', 'critical'].indexOf(riskCrit(b)),
  band: (a, b) => RANK[riskBand(a)] - RANK[riskBand(b)],
};
const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);
export const RISK_FACETS: Facet[] = [
  { key: 'band', label: 'Risk band', type: 'enum', options: RISK_BANDS.map((b) => ({ value: b, label: RISK_BAND_TONE[b].label, color: RISK_BAND_TONE[b].c })) },
  { key: 'criticality', label: 'Criticality', type: 'enum', options: [...['critical', 'high', 'medium', 'low'].map((c) => ({ value: c, label: cap(c) })), { value: 'na', label: 'Not assessed' }] },
  { key: 'side', label: 'Side', type: 'enum', options: [{ value: 'external', label: 'External' }, { value: 'internal', label: 'Internal' }] },
  { key: 'dim', label: 'Measured on', type: 'enum', options: Object.entries(RISK_DIM).map(([value, label]) => ({ value, label })) },
  { key: 'scored', label: 'Scored', type: 'bool', trueLabel: 'Scored', falseLabel: 'Not yet scored' },
  { key: 'has_vulns', label: 'Active vulnerabilities', type: 'bool', trueLabel: 'Has active vulnerabilities', falseLabel: 'No active vulnerabilities' },
  { key: 'no_controls', label: 'Controls', type: 'bool', trueLabel: 'No controls mapped', falseLabel: 'Controls mapped' },
  { key: 'rollup', label: 'Roll-up', type: 'bool', trueLabel: 'One row per domain', falseLabel: 'Every host' },
  { key: 'unit', label: 'Domain', type: 'text' },
  { key: 'id', label: 'Asset', type: 'text', pick: false },
  { key: 'department', label: 'Department', type: 'enum' },
];
const groupKey = (a: RiskRow, by: string) => (by === 'band' ? riskBand(a) : by === 'criticality' ? riskCrit(a) : by === 'side' ? side(a) : by === 'department' ? riskDept(a) : unitOf(a));
const groupLabel = (key: string, by: string) => RISK_FACETS.find((x) => x.key === by)?.options?.find((o) => o.value === key)?.label ?? (by === 'department' ? (key === 'none' ? 'No department' : key.replace(/^./, (c) => c.toUpperCase())) : key);

const riskAssets: EntityDef<RiskRow> = {
  key: 'riskAssets', label: 'scored asset', plural: 'scored assets', implemented: true,
  registerPath: '/risk-posture',
  toRegisterUrl: (f, o) => registerUrl('/risk-posture', f, o),
  fetch: async (f, o) => {
    let rows = applyRiskFilters(await loadRisk(), f, o.q, o.matchOn);
    const sort = o.sort ?? (f.dim ? '-pts' : '-score'), key = sort.replace(/^-/, ''), desc = sort.startsWith('-');
    if (SORTS[key]) rows = [...rows].sort((a, b) => SORTS[key](a, b) * (desc ? -1 : 1) || a.id - b.id);
    return { rows: rows.slice(o.skip, o.skip + o.limit), total: rows.length };
  },
  groups: async (f, by, o) => {
    const out = new Map<string, GroupCount>();
    for (const a of applyRiskFilters(await loadRisk(), f, o?.q, o?.matchOn)) {
      // dim is multi-valued (every dimension the host is measured on): count the host under each, as the filter matches
      for (const key of by === 'dim' ? (a.known_dimensions ?? []) : [groupKey(a, by)]) {
        out.set(key, { key, label: by === 'dim' ? (RISK_DIM[key] ?? key) : groupLabel(key, by), count: (out.get(key)?.count ?? 0) + 1 });
      }
    }
    return Array.from(out.values()).sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
  },
  rowKey: (a) => a.id,
  rowHref: (a) => `/risk-posture/asset/${a.id}`,
  rowDrill: (a) => ((a._hosts ?? 1) > 1 ? { entity: 'riskAssets', filters: { unit: a.unit ?? '' }, title: `Hosts under ${a.unit}` } : null),
  defaultSort: '-score',
  facets: RISK_FACETS,
  groupBys: [{ key: 'band', label: 'Risk band' }, { key: 'criticality', label: 'Criticality' }, { key: 'side', label: 'External / internal' }, { key: 'department', label: 'Department' }, { key: 'unit', label: 'Domain' }],
  searchFields: [{ key: 'name', label: 'Name' }, { key: 'host_name', label: 'Host name' }, { key: 'asset_type', label: 'Type' }],
  columns: [
    {
      key: 'name', label: 'Asset', sort: 'name', text: (a) => ((a._hosts ?? 1) > 1 ? String(a.unit) : a.name),
      render: (a, { q }) => (
        <span className="block min-w-0">
          <span className="block truncate font-medium text-[#0F172A]" title={a.name}><Mark text={(a._hosts ?? 1) > 1 ? String(a.unit) : a.name} q={q} /></span>
          <span className="block truncate text-[10.5px] text-[#94A3B8]">{(a._hosts ?? 1) > 1 ? `${a._hosts} hosts · worst: ${a.name}` : a.is_external ? 'External' : 'Internal'}</span>
        </span>
      ),
    },
    { key: 'criticality', label: 'Criticality', width: 92, sort: 'criticality', text: riskCrit, render: (a) => <span className="capitalize text-[#334155]">{riskCrit(a) === 'na' ? 'Not assessed' : riskCrit(a)}</span> },
    { key: 'score', label: 'Score', width: 58, align: 'right', sort: 'score', text: (a) => (a.score == null ? '' : String(a.score)), render: (a) => (a.score == null ? <span className="text-[#94A3B8]">—</span> : <b className="font-semibold tabular-nums" style={{ color: RISK_BAND_TONE[riskBand(a)].ink }}>{a.score}</b>) },
    { key: 'band', label: 'Band', width: 92, sort: 'band', text: (a) => RISK_BAND_TONE[riskBand(a)].label, render: (a) => { const t = RISK_BAND_TONE[riskBand(a)]; return <span className="inline-flex items-center gap-1.5 whitespace-nowrap rounded-full px-2 py-[1px] text-[11px] font-semibold" style={{ background: t.bg, color: t.ink }}><i aria-hidden className="inline-block h-[6px] w-[6px] rounded-full" style={{ background: t.c }} />{t.label}</span>; } },
    {
      key: 'pts', label: 'Driver · points', width: 178, align: 'right', sort: 'pts',
      text: (a) => (a._pts != null ? String(a._pts) : `${RISK_DIM[top(a)[0]] ?? top(a)[0]} ${top(a)[1]}`),
      render: (a) => (a._pts != null
        ? <b className="font-semibold tabular-nums text-[#0F172A]">{a._pts.toFixed(1)} pts</b>
        : top(a)[1] > 0 ? <span className="block truncate text-[#334155]">{RISK_DIM[top(a)[0]] ?? top(a)[0]} <b className="tabular-nums text-[#0F172A]">{top(a)[1].toFixed(1)}</b></span> : <span className="text-[#94A3B8]">—</span>),
    },
  ],
};
export default riskAssets;
