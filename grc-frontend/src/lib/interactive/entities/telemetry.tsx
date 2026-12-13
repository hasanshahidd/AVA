/**
 * Connector-telemetry entities (docs/interactive/RISK-TELEMETRY.md). Both read ONE payload
 * (GET /risk-posture/telemetry/summary), the same rows the Telemetry card counts, so number = drawer total.
 *
 *  telemetryAssets   one row per scored host, with its telemetry state.
 *    state            measured | stale | not_measured (of `source` when given, else of the asset overall)
 *    source           a connector category (edr, siem, identity, pentest, cmdb, easm_source)
 *    factor           "<category>.<connector>.<factor>": hosts where that check / field adds telemetry points
 *    + every riskAssets facet (band, criticality, side, ...), so the Risk Posture page cross-filter applies.
 *  telemetryRecords  one row per stored connector record (a detection, alert, sign-in, confirmed exploit).
 *    asset · source · factor · fresh · matched · scored (on a host Risk Posture scores) · severity
 */
import { dec, type Filters } from '../filters';
import { Mark, matches } from '../mark';
import { SEV, sevOf, utc } from '../tokens';
import { loadTelemetry, TEL_STATE, TEL_STATES, type TelAssetRow, type TelRecord, type TelState } from '../telemetry';
import { registerUrl } from './describe';
import { applyRiskFilters, loadRisk, RISK_FACETS, type RiskRow } from './riskAssets';
import type { EntityDef, Facet, GroupCount } from './types';

export const TEL_SOURCES: { value: string; label: string }[] = [
  { value: 'edr', label: 'Endpoint / EDR' }, { value: 'siem', label: 'SIEM' }, { value: 'identity', label: 'Identity' },
  { value: 'pentest', label: 'Penetration test' }, { value: 'cmdb', label: 'CMDB' }, { value: 'easm_source', label: 'EASM' },
];
const srcLabel = (k: string) => TEL_SOURCES.find((s) => s.value === k)?.label ?? k.replace(/_/g, ' ');
const OWN = ['state', 'source', 'factor', 'id'];
const pass = (v: string, f?: string) => {
  if (!f) return true;
  const inc = dec.include(f), exc = dec.exclude(f);
  return (!inc.length || inc.includes(v)) && !exc.includes(v);
};
const ago = (s?: string | null) => {
  const d = utc(s);
  if (!d) return '—';
  const days = Math.floor((Date.now() - d.getTime()) / 86_400_000);
  return days <= 0 ? 'today' : days === 1 ? '1 day ago' : `${days} days ago`;
};
const StatePill = ({ s }: { s: TelState }) => {
  const t = TEL_STATE[s];
  return <span className="inline-flex items-center gap-1.5 whitespace-nowrap rounded-full px-2 py-[1px] text-[11px] font-semibold" style={{ background: t.bg, color: t.ink }}><i aria-hidden className="inline-block h-[6px] w-[6px] rounded-full" style={{ background: t.c }} />{t.label}</span>;
};

/** The hosts a filter set means. Pure: the Telemetry card's numbers and the drawer totals both come from it.
    `risk` = the Risk Posture rows, needed only when a riskAssets facet (page cross-filter) is present. */
export function applyTelemetryFilters(rows: TelAssetRow[], f: Filters, risk: RiskRow[] = [], q?: string, matchOn?: string[]): TelAssetRow[] {
  const rest = Object.fromEntries(Object.entries(f).filter(([k]) => !OWN.includes(k) && k !== 'rollup' && k !== 'q'));
  const ids = Object.keys(rest).length ? new Set(applyRiskFilters(risk, rest).map((a) => a.id)) : null;
  const sources = f.source ? dec.include(f.source) : [];
  const fields = matchOn?.length ? matchOn : ['name', 'host_name', 'asset_type'];
  return rows.filter((a) =>
    pass(String(a.id), f.id) && (!ids || ids.has(a.id)) &&
    (sources.length
      ? sources.some((s) => (f.state ? pass(a.by_category[s] ?? 'not_measured', f.state) : (a.by_category[s] ?? 'not_measured') !== 'not_measured'))
      : pass(a.state, f.state)) &&
    (!f.factor || a.factors.some((x) => x.key === f.factor && x.telemetry_points > 0)) &&
    matches((q ?? '').trim(), ...fields.map((k) => (a as Record<string, unknown>)[k] as string)),
  );
}
const needsRisk = (f: Filters) => Object.keys(f).some((k) => !OWN.includes(k) && k !== 'rollup' && k !== 'q');
const assetRows = async (f: Filters, q?: string, matchOn?: string[]) =>
  applyTelemetryFilters((await loadTelemetry()).assets, f, needsRisk(f) ? await loadRisk() : [], q ?? f.q, matchOn);   // a page search (?pf.q) narrows the hosts too

const ASSET_FACETS: Facet[] = [
  { key: 'state', label: 'Telemetry', type: 'enum', options: TEL_STATES.map((s) => ({ value: s, label: TEL_STATE[s].label, color: TEL_STATE[s].c })) },
  { key: 'source', label: 'Source', type: 'enum', options: TEL_SOURCES },
  { key: 'factor', label: 'Driver', type: 'text' },
  ...RISK_FACETS.filter((x) => x.key !== 'rollup'),
];
const A_SORT: Record<string, (a: TelAssetRow, b: TelAssetRow) => number> = {
  score: (a, b) => (a.score ?? -1) - (b.score ?? -1),
  name: (a, b) => a.name.localeCompare(b.name),
  state: (a, b) => TEL_STATES.indexOf(b.state) - TEL_STATES.indexOf(a.state),
  seen: (a, b) => (a.last_seen ?? '').localeCompare(b.last_seen ?? ''),
};

export const telemetryAssets: EntityDef<TelAssetRow> = {
  key: 'telemetryAssets', label: 'host by connector telemetry', plural: 'hosts by connector telemetry', implemented: true,
  registerPath: '/risk-posture',
  // the Risk Posture list cannot apply state / source / factor: it shows them as "not applied here"
  toRegisterUrl: (f, o) => registerUrl('/risk-posture', f, o),
  fetch: async (f, o) => {
    let rows = await assetRows(f, o.q, o.matchOn);
    const sort = o.sort ?? '-score', key = sort.replace(/^-/, ''), desc = sort.startsWith('-');
    if (A_SORT[key]) rows = [...rows].sort((a, b) => A_SORT[key](a, b) * (desc ? -1 : 1) || a.id - b.id);
    return { rows: rows.slice(o.skip, o.skip + o.limit), total: rows.length };
  },
  groups: async (f, by, o) => {
    const out = new Map<string, GroupCount>();
    for (const a of await assetRows(f, o?.q, o?.matchOn)) {
      const key = by === 'side' ? (a.is_external ? 'external' : 'internal') : a.state;
      const label = by === 'side' ? (a.is_external ? 'External' : 'Internal') : TEL_STATE[a.state].label;
      out.set(key, { key, label, count: (out.get(key)?.count ?? 0) + 1 });
    }
    return Array.from(out.values()).sort((a, b) => b.count - a.count);
  },
  rowKey: (a) => a.id,
  rowHref: (a) => `/risk-posture/asset/${a.id}`,
  rowDrill: (a) => (a.factors.some((x) => (x.count ?? 0) > 0) ? { entity: 'telemetryRecords', filters: { asset: String(a.id) }, title: `Connector records on ${a.name}` } : null),
  defaultSort: '-score',
  facets: ASSET_FACETS,
  groupBys: [{ key: 'state', label: 'Telemetry state' }, { key: 'side', label: 'External / internal' }],
  searchFields: [{ key: 'name', label: 'Name' }, { key: 'host_name', label: 'Host name' }, { key: 'asset_type', label: 'Type' }],
  title: (f) => {
    const src = f.source ? dec.include(f.source).map(srcLabel).join(', ') : '';
    const st = f.state ? dec.include(f.state).map((s) => TEL_STATE[s as TelState]?.label ?? s).join(', ') : '';
    if (f.factor) return `Hosts where "${f.factor}" adds risk`;
    return `Hosts${src ? ` · ${src} telemetry` : ' · connector telemetry'}${st ? `: ${st}` : ''}`;
  },
  columns: [
    {
      key: 'name', label: 'Asset', sort: 'name', text: (a) => a.name,
      render: (a, { q }) => (
        <span className="block min-w-0">
          <span className="block truncate font-medium text-[#0F172A]" title={a.name}><Mark text={a.name} q={q} /></span>
          <span className="block truncate text-[10.5px] text-[#94A3B8]">{a.is_external ? 'External' : 'Internal'}{a.asset_type ? ` · ${a.asset_type}` : ''}</span>
        </span>
      ),
    },
    { key: 'state', label: 'Telemetry', width: 116, sort: 'state', text: (a) => TEL_STATE[a.state].label, render: (a) => <StatePill s={a.state} /> },
    {
      key: 'sources', label: 'Sources', width: 190, text: (a) => Object.entries(a.by_category).filter(([, s]) => s !== 'not_measured').map(([k, s]) => `${srcLabel(k)}${s === 'stale' ? ' (stale)' : ''}`).join(', '),
      render: (a) => {
        const on = Object.entries(a.by_category).filter(([, s]) => s !== 'not_measured');
        return on.length ? <span className="block truncate text-[#334155]">{on.map(([k, s]) => `${srcLabel(k)}${s === 'stale' ? ' (stale)' : ''}`).join(', ')}</span> : <span className="text-[#94A3B8]">—</span>;
      },
    },
    { key: 'score', label: 'Telemetry score', width: 110, align: 'right', sort: 'score', text: (a) => (a.score == null ? '' : String(a.score)), render: (a) => (a.score == null ? <span className="text-[#94A3B8]">—</span> : <b className="font-semibold tabular-nums text-[#0F172A]">{a.score}<span className="font-normal text-[#94A3B8]"> /100</span></b>) },
    { key: 'seen', label: 'Last seen', width: 96, align: 'right', sort: 'seen', text: (a) => a.last_seen ?? '', render: (a) => <span className="tabular-nums text-[#64748B]">{ago(a.last_seen)}</span> },
  ],
};

export function applyRecordFilters(rows: TelRecord[], f: Filters, q?: string, matchOn?: string[]): TelRecord[] {
  const fresh = dec.bool(f.fresh), matched = dec.bool(f.matched), scored = dec.bool(f.scored);
  const fields = matchOn?.length ? matchOn : ['title', 'host', 'asset_name', 'provider_label'];
  return rows.filter((r) =>
    pass(String(r.asset_id ?? 'none'), f.asset) && pass(r.category, f.source) && pass(r.severity ?? 'none', f.severity) &&
    (!f.factor || r.factors.includes(f.factor)) &&
    (fresh == null || r.fresh === fresh) && (matched == null || r.matched === matched) && (scored == null || r.scored === scored) &&
    matches((q ?? '').trim(), ...fields.map((k) => (r as Record<string, unknown>)[k] as string)),
  );
}
const R_SORT: Record<string, (a: TelRecord, b: TelRecord) => number> = {
  seen: (a, b) => (a.observed_at ?? '').localeCompare(b.observed_at ?? ''),
  severity: (a, b) => ['info', 'low', 'medium', 'high', 'critical'].indexOf(a.severity ?? '') - ['info', 'low', 'medium', 'high', 'critical'].indexOf(b.severity ?? ''),
  title: (a, b) => a.title.localeCompare(b.title),
};
const recGroup = (r: TelRecord, by: string): [string, string] =>
  by === 'source' ? [r.category, r.category_label] : by === 'severity' ? [r.severity ?? 'none', r.severity ? SEV[sevOf(r.severity)].label : 'No severity']
    : by === 'fresh' ? [r.fresh ? '1' : '0', r.fresh ? 'Fresh' : 'Stale'] : [String(r.asset_id ?? 'none'), r.asset_name ?? 'No matching asset'];

export const telemetryRecords: EntityDef<TelRecord> = {
  key: 'telemetryRecords', label: 'connector record', plural: 'connector records', implemented: true,
  registerPath: '/integrations',
  toRegisterUrl: () => '/integrations',
  fetch: async (f, o) => {
    let rows = applyRecordFilters((await loadTelemetry()).records, f, o.q, o.matchOn);
    const sort = o.sort ?? '-seen', key = sort.replace(/^-/, ''), desc = sort.startsWith('-');
    if (R_SORT[key]) rows = [...rows].sort((a, b) => R_SORT[key](a, b) * (desc ? -1 : 1) || a.key.localeCompare(b.key));
    return { rows: rows.slice(o.skip, o.skip + o.limit), total: rows.length };
  },
  groups: async (f, by, o) => {
    const out = new Map<string, GroupCount>();
    for (const r of applyRecordFilters((await loadTelemetry()).records, f, o?.q, o?.matchOn)) {
      const [key, label] = recGroup(r, by);
      out.set(key, { key, label, count: (out.get(key)?.count ?? 0) + 1 });
    }
    return Array.from(out.values()).sort((a, b) => b.count - a.count);
  },
  rowKey: (r) => r.key,
  rowHref: (r) => (r.asset_id ? `/risk-posture/asset/${r.asset_id}` : null),
  defaultSort: '-seen',
  facets: [
    { key: 'source', label: 'Source', type: 'enum', options: TEL_SOURCES },
    { key: 'severity', label: 'Severity', type: 'enum', options: [...(['critical', 'high', 'medium', 'low', 'info'] as const).map((s) => ({ value: s, label: SEV[s].label, color: SEV[s].c })), { value: 'none', label: 'No severity' }] },
    { key: 'fresh', label: 'Freshness', type: 'bool', trueLabel: 'Fresh (counted)', falseLabel: 'Stale (not counted)' },
    { key: 'matched', label: 'Asset match', type: 'bool', trueLabel: 'Matched to an asset', falseLabel: 'No matching asset' },
    { key: 'scored', label: 'Scored host', type: 'bool', trueLabel: 'On a scored host', falseLabel: 'Not on a scored host' },
    { key: 'factor', label: 'Feeds factor', type: 'text' },
    { key: 'asset', label: 'Asset', type: 'text' },
  ],
  groupBys: [{ key: 'source', label: 'Source' }, { key: 'severity', label: 'Severity' }, { key: 'fresh', label: 'Fresh / stale' }, { key: 'asset', label: 'Asset' }],
  searchFields: [{ key: 'title', label: 'Record' }, { key: 'host', label: 'Host' }, { key: 'asset_name', label: 'Asset' }, { key: 'provider_label', label: 'Provider' }],
  title: (f) => `Connector records${f.source ? ` · ${dec.include(f.source).map(srcLabel).join(', ')}` : ''}${f.factor ? ` · feeding ${f.factor}` : ''}${f.fresh === '0' ? ' · stale' : f.fresh === '1' ? ' · fresh' : ''}${f.matched === '0' ? ' · no matching asset' : ''}${f.scored === '1' ? ' · on a scored host' : ''}`,
  columns: [
    {
      key: 'title', label: 'Record', sort: 'title', text: (r) => r.title,
      render: (r, { q }) => (
        <span className="block min-w-0">
          <span className="block truncate font-medium text-[#0F172A]" title={r.title}><Mark text={r.title} q={q} /></span>
          <span className="block truncate text-[10.5px] text-[#94A3B8]">{r.category_label} · {r.provider_label} · {r.connection}</span>
        </span>
      ),
    },
    { key: 'severity', label: 'Severity', width: 84, sort: 'severity', text: (r) => r.severity ?? '', render: (r) => (r.severity ? <span className="rounded-full px-2 py-[1px] text-[11px] font-semibold" style={{ background: SEV[sevOf(r.severity)].bg, color: SEV[sevOf(r.severity)].ink }}>{SEV[sevOf(r.severity)].label}</span> : <span className="text-[#94A3B8]">—</span>) },
    {
      key: 'asset', label: 'Host → asset', width: 190, text: (r) => `${r.host ?? ''} -> ${r.asset_name ?? 'no match'}`,
      render: (r, { q }) => (
        <span className="block min-w-0">
          <span className="block truncate text-[#334155]"><Mark text={r.host ?? '—'} q={q} /></span>
          <span className="block truncate text-[10.5px]" style={{ color: r.matched ? '#94A3B8' : '#B45309' }}>{r.matched ? `asset: ${r.asset_name}${r.scored ? '' : ' (not a scored host)'}` : 'no matching asset'}</span>
        </span>
      ),
    },
    { key: 'seen', label: 'Seen', width: 120, align: 'right', sort: 'seen', text: (r) => `${r.observed_at ?? ''} ${r.fresh ? 'fresh' : 'stale'}`, render: (r) => <span className="tabular-nums text-[#64748B]">{ago(r.observed_at)}{!r.fresh && <b className="ml-1 font-semibold text-[#92400E]">stale</b>}</span> },
  ],
};
