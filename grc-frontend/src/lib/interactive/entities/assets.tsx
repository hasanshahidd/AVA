/**
 * assets — inventory assets, as GET /assets returns them (ad-hoc pentest targets already excluded).
 *
 * Filter keys: id (list) · criticality (list) · asset_type (list) · scan_mode (list: easm | credential |
 * uncredential) · internet_facing · has_findings (bools).
 * A row drills deeper into the findings on that asset (findings: asset=<id>) when the two counts are on
 * the same basis: `open_findings` here is the per-asset distinct fold, the findings entity counts on the
 * dashboard basis, where an UNCREDENTIALED sweep host is not inventory (its findings have no inventory
 * asset). Verified equal for managed / EASM assets; for uncredentialed hosts the row opens the asset page
 * instead of showing a drawer whose total would disagree with the row.
 *
 * shortcut: the whole inventory is loaded once (limit 5000, cached 30 s) and filtered / sorted / paged
 * here, because GET /assets has no total, sort or search params. Move server-side past ~5k assets.
 */
import apiClient from '@/lib/api';
import { dec, type Filters } from '../filters';
import { Mark, matches } from '../mark';
import { SEV, sevOf, utc } from '../tokens';
import { registerUrl } from './describe';
import type { EntityDef, Facet, GroupCount } from './types';

export type AssetRow = {
  id: number; name: string; host_name?: string | null; ip_address?: string | null; asset_type?: string | null;
  criticality?: string | null; internet_facing?: boolean | null; is_internet_facing?: boolean | null;
  open_findings?: number | null; scan_mode?: string | null; os_normalized?: string | null; os_family?: string | null;
  last_seen_at?: string | null; owner_name?: string | null; status?: string | null;
};

let cache: { at: number; rows: Promise<AssetRow[]> } | null = null;
function loadAll(): Promise<AssetRow[]> {
  if (!cache || Date.now() - cache.at > 30_000) {
    const rows = apiClient.get('/assets', { params: { limit: 5000 } }).then((r) => (r.data ?? []) as AssetRow[]);
    rows.catch(() => { cache = null; });
    cache = { at: Date.now(), rows };
  }
  return cache.rows;
}

const exposed = (a: AssetRow) => !!(a.internet_facing || a.is_internet_facing);
const SCAN_MODES = [{ value: 'credential', label: 'Credentialed' }, { value: 'easm', label: 'External (EASM)' }, { value: 'uncredential', label: 'Uncredentialed' }];
const CRIT = ['critical', 'high', 'medium', 'low'];
const FACETS: Facet[] = [
  { key: 'criticality', label: 'Criticality', type: 'enum', options: CRIT.map((c) => ({ value: c, label: c[0].toUpperCase() + c.slice(1), color: SEV[sevOf(c)].c })) },
  { key: 'scan_mode', label: 'Discovery', type: 'enum', options: SCAN_MODES },
  { key: 'asset_type', label: 'Type', type: 'enum' },
  { key: 'internet_facing', label: 'Internet-facing', type: 'bool', trueLabel: 'Internet-facing', falseLabel: 'Internal' },
  { key: 'has_findings', label: 'Has open findings', type: 'bool', trueLabel: 'Has open findings', falseLabel: 'No open findings' },
  { key: 'id', label: 'Asset', type: 'text' },
];

/** value of a row for an enum key ('' -> 'none' so "no value" is a selectable group). */
const val = (a: AssetRow, key: string): string => String((a as Record<string, unknown>)[key] ?? '').toLowerCase() || 'none';
const passList = (v: string, f?: string) => {
  if (!f) return true;
  const inc = dec.include(f).map((x) => x.toLowerCase()), exc = dec.exclude(f).map((x) => x.toLowerCase());
  return (!inc.length || inc.includes(v)) && !exc.includes(v);
};
function apply(rows: AssetRow[], f: Filters, q?: string, matchOn?: string[]): AssetRow[] {
  const inet = dec.bool(f.internet_facing), hasF = dec.bool(f.has_findings);
  const fields = matchOn?.length ? matchOn : ['name', 'host_name', 'ip_address', 'os_normalized'];
  return rows.filter((a) =>
    passList(String(a.id), f.id) && passList(val(a, 'criticality'), f.criticality) && passList(val(a, 'asset_type'), f.asset_type) &&
    passList(val(a, 'scan_mode'), f.scan_mode) && (inet == null || exposed(a) === inet) &&
    (hasF == null || ((a.open_findings ?? 0) > 0) === hasF) &&
    matches(q ?? '', ...fields.map((k) => (a as Record<string, unknown>)[k] as string)));
}
const SORTS: Record<string, (a: AssetRow, b: AssetRow) => number> = {
  name: (a, b) => (a.name || '').localeCompare(b.name || ''),
  open_findings: (a, b) => (a.open_findings ?? 0) - (b.open_findings ?? 0),
  criticality: (a, b) => CRIT.indexOf(val(b, 'criticality')) - CRIT.indexOf(val(a, 'criticality')),
  asset_type: (a, b) => val(a, 'asset_type').localeCompare(val(b, 'asset_type')),
  last_seen_at: (a, b) => (utc(a.last_seen_at)?.getTime() ?? 0) - (utc(b.last_seen_at)?.getTime() ?? 0),
};
const nice = (s: string) => (s === 'none' ? 'Not set' : s.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase()));

const assets: EntityDef<AssetRow> = {
  key: 'assets', label: 'asset', plural: 'assets', implemented: true,
  registerPath: '/assets',
  toRegisterUrl: (f, o) => registerUrl('/assets', f, o),
  fetch: async (f, o) => {
    let rows = apply(await loadAll(), f, o.q, o.matchOn);
    const key = (o.sort ?? '-open_findings').replace(/^-/, ''), desc = (o.sort ?? '-open_findings').startsWith('-');
    if (SORTS[key]) rows = [...rows].sort((a, b) => SORTS[key](a, b) * (desc ? -1 : 1) || a.id - b.id);
    return { rows: rows.slice(o.skip, o.skip + o.limit), total: rows.length };
  },
  groups: async (f, by, o) => {
    const out = new Map<string, GroupCount>();
    for (const a of apply(await loadAll(), f, o?.q, o?.matchOn)) {
      const key = by === 'internet_facing' ? (exposed(a) ? '1' : '0') : val(a, by);
      const label = by === 'internet_facing' ? (exposed(a) ? 'Internet-facing' : 'Internal')
        : SCAN_MODES.find((m) => m.value === key)?.label ?? nice(key);
      out.set(key, { key, label, count: (out.get(key)?.count ?? 0) + 1 });
    }
    return Array.from(out.values()).sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
  },
  rowKey: (a) => a.id,
  rowHref: (a) => `/assets/${a.id}`,
  rowDrill: (a) => ((a.open_findings ?? 0) > 0 && a.scan_mode !== 'uncredential' ? { entity: 'findings', filters: { asset: String(a.id) }, title: `Open findings on ${a.name}` } : null),
  defaultSort: '-open_findings',
  facets: FACETS,
  groupBys: [{ key: 'criticality', label: 'Criticality' }, { key: 'asset_type', label: 'Type' }, { key: 'scan_mode', label: 'Discovery' }, { key: 'internet_facing', label: 'Exposure' }],
  searchFields: [{ key: 'name', label: 'Name' }, { key: 'host_name', label: 'Host name' }, { key: 'ip_address', label: 'IP address' }, { key: 'os_normalized', label: 'Operating system' }],
  columns: [
    {
      key: 'name', label: 'Asset', sort: 'name', text: (a) => a.name,
      render: (a, { q }) => (
        <span className="block min-w-0">
          <span className="block truncate font-medium text-[#0F172A]" title={a.name}><Mark text={a.name} q={q} /></span>
          <span className="block truncate text-[10.5px] text-[#94A3B8]"><Mark text={a.ip_address || a.host_name || ''} q={q} /></span>
        </span>
      ),
    },
    { key: 'asset_type', label: 'Type', width: 110, sort: 'asset_type', text: (a) => a.asset_type ?? '', render: (a) => <span className="capitalize text-[#334155]">{(a.asset_type ?? '—').replace(/_/g, ' ')}</span> },
    { key: 'criticality', label: 'Criticality', width: 92, sort: 'criticality', text: (a) => a.criticality ?? '', render: (a) => (a.criticality ? <span className="font-semibold capitalize" style={{ color: SEV[sevOf(a.criticality)].ink }}>{a.criticality}</span> : <span className="text-[#94A3B8]">—</span>) },
    { key: 'exposure', label: 'Exposure', width: 110, text: (a) => (exposed(a) ? 'Internet-facing' : 'Internal'), render: (a) => <span className="text-[#334155]">{exposed(a) ? 'Internet-facing' : 'Internal'}</span> },
    { key: 'open_findings', label: 'Open findings', width: 96, align: 'right', sort: 'open_findings', text: (a) => String(a.open_findings ?? 0), render: (a) => <b className="font-semibold tabular-nums text-[#0F172A]">{(a.open_findings ?? 0).toLocaleString()}</b> },
  ],
};
export default assets;
