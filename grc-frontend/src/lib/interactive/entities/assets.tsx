/**
 * assets — inventory assets. Counting, filtering and the three count bases (managed hosts · scope=all ·
 * rollup=1) live in ../assetBasis.ts, which the Inventory register uses too: a tile number, the drawer
 * total and the register total are one computation.
 *
 * Filter keys (also the register's ?f.* params): criticality · lane · scan_mode · side · status · agent ·
 * internet_facing · pci · hipaa · owned · assessed · has_findings · advisory · stale · seen · seen30 ·
 * cls · sub · os · os_line · verification · hosting · root · probed · tls_expired · tls_expiring · cis ·
 * eol · lifecycle · life_set · environment · data_class · origin · mgmt · in_scope · regulated · hw ·
 * posture · team · owner · department · location · os_family · asset_type · subnet · id · rollup · scope.
 *
 * A row drills one level deeper into that asset's own open findings (assetFindings: asset=<id>): the
 * per-asset basis, whose total IS the row's number, for uncredentialed sweep hosts as well.
 */
import { dec, type Filters } from '../filters';
import { Mark } from '../mark';
import { SEV, sevOf, utc } from '../tokens';
import {
  ASSET_FACETS, CRIT_KEYS, LANE_LABEL, SEARCH_FIELDS, applyAssetFilters, assetValue, assetValueLabel, critOf, exposed, fetchRiskBands, laneOf, loadAssets,
  type AssetRec,
} from '../assetBasis';
import { chipsFor, registerUrl } from './describe';
import type { EntityDef, GroupCount } from './types';

export type AssetRow = AssetRec;

const SORTS: Record<string, (a: AssetRec, b: AssetRec) => number> = {
  name: (a, b) => (a.name || '').localeCompare(b.name || ''),
  open_findings: (a, b) => (a.open_findings ?? 0) - (b.open_findings ?? 0),
  criticality: (a, b) => CRIT_KEYS.indexOf(critOf(b)) - CRIT_KEYS.indexOf(critOf(a)),
  lane: (a, b) => laneOf(a).localeCompare(laneOf(b)),
  last_seen_at: (a, b) => (utc(a.last_seen_at)?.getTime() ?? 0) - (utc(b.last_seen_at)?.getTime() ?? 0),
  owner: (a, b) => (a.owner_name || '').localeCompare(b.owner_name || ''),
};
const BASIS_KEYS = ['rollup', 'scope'];

/** "Assets · Type: Host · Without an owner" + the basis in words, so the drawer always says what it counts. */
function title(f: Filters): string {
  const chips = chipsFor({ facets: ASSET_FACETS }, Object.fromEntries(Object.entries(f).filter(([k]) => !BASIS_KEYS.includes(k)))).map((c) => c.text);
  const head = dec.bool(f.rollup) ? 'Assets' : f.scope === 'all' ? 'Hosts' : 'Managed hosts';
  const basis = [dec.bool(f.rollup) ? 'one per domain' : '', f.scope === 'all' ? 'sweep-only included' : ''].filter(Boolean).join(', ');
  return [chips.length ? `${head} · ${chips.join(' · ')}` : `All ${head.toLowerCase()}`, basis ? `(${basis})` : ''].filter(Boolean).join(' ');
}
const seenText = (a: AssetRec) => {
  const d = utc(a.last_seen_at);
  if (!d) return 'Never';
  const n = Math.floor((Date.now() - d.getTime()) / 864e5);
  return n <= 0 ? 'today' : `${n}d ago`;
};

const assets: EntityDef<AssetRow> = {
  key: 'assets', label: 'asset', plural: 'assets', implemented: true,
  registerPath: '/assets',
  toRegisterUrl: (f, o) => registerUrl('/assets', f, o, { tab: 'inventory' }),
  fetch: async (f, o) => {
    if (f.band) await fetchRiskBands();                    // the band comes from the risk engine: have it before filtering
    let rows = applyAssetFilters(await loadAssets(), f, o.q, o.matchOn);
    const sort = o.sort ?? '-open_findings', key = sort.replace(/^-/, ''), desc = sort.startsWith('-');
    if (SORTS[key]) rows = [...rows].sort((a, b) => SORTS[key](a, b) * (desc ? -1 : 1) || a.id - b.id);
    return { rows: rows.slice(o.skip, o.skip + o.limit), total: rows.length };
  },
  groups: async (f, by, o) => {
    const out = new Map<string, GroupCount>();
    if (f.band || by === 'band') await fetchRiskBands();
    for (const a of applyAssetFilters(await loadAssets(), f, o?.q, o?.matchOn)) {
      const key = assetValue(a, by);
      out.set(key, { key, label: assetValueLabel(a, by), count: (out.get(key)?.count ?? 0) + 1 });
    }
    return Array.from(out.values()).sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
  },
  rowKey: (a) => a.id,
  rowHref: (a) => `/assets/${a.id}`,
  // 2-6 = AssetCompare's own limits; the register reads ?r.compare= and opens the side-by-side view
  selectAction: { label: 'Compare', min: 2, max: 6, href: (ids) => `/assets?tab=inventory&r.compare=${ids.join(',')}` },
  rowDrill: (a) => ((a.open_findings ?? 0) > 0 ? { entity: 'assetFindings', filters: { asset: String(a.id) }, title: `Open findings on ${a.name}` } : null),
  defaultSort: '-open_findings',
  title,
  facets: ASSET_FACETS,
  groupBys: [
    { key: 'criticality', label: 'Criticality' }, { key: 'lane', label: 'Type' }, { key: 'side', label: 'External / internal' },
    { key: 'cls', label: 'Class' }, { key: 'os', label: 'OS family' }, { key: 'scan_mode', label: 'Discovery' }, { key: 'root', label: 'Domain' },
    { key: 'owned', label: 'Ownership' }, { key: 'seen', label: 'Last seen' }, { key: 'lifecycle', label: 'Lifecycle' }, { key: 'subnet', label: 'Subnet' },
  ],
  searchFields: SEARCH_FIELDS.map(({ key, label }) => ({ key, label })),
  columns: [
    {
      key: 'name', label: 'Asset', sort: 'name', text: (a) => a.name,
      render: (a, { q }) => (
        <span className="block min-w-0">
          <span className="block truncate font-medium text-[#0F172A]" title={a.name}><Mark text={a.name} q={q} /></span>
          <span className="block truncate text-[10.5px] text-[#94A3B8]"><Mark text={a.ip_address || a.host_name || ''} q={q} />{a.tags?.sub ? ` · ${a.tags.sub}` : ''}</span>
        </span>
      ),
    },
    { key: 'lane', label: 'Type', width: 104, sort: 'lane', text: (a) => LANE_LABEL[laneOf(a)], render: (a) => <span className="block truncate text-[#334155]" title={a.tags?.cls}>{LANE_LABEL[laneOf(a)]}</span> },
    { key: 'criticality', label: 'Criticality', width: 84, sort: 'criticality', text: (a) => a.criticality ?? '', render: (a) => (a.criticality ? <span className="font-semibold capitalize" style={{ color: SEV[sevOf(a.criticality)].ink }}>{a.criticality}</span> : <span className="text-[#94A3B8]">—</span>) },
    { key: 'exposure', label: 'Exposure', width: 98, text: (a) => (exposed(a) ? 'Internet-facing' : 'Internal'), render: (a) => <span className="text-[#334155]">{exposed(a) ? 'Internet-facing' : 'Internal'}</span> },
    { key: 'owner', label: 'Owner', width: 96, sort: 'owner', text: (a) => a.owner_name ?? '', render: (a, { q }) => (a.owner_name ? <span className="block truncate text-[#334155]"><Mark text={a.owner_name} q={q} /></span> : <span className="text-[#B98585]">No owner</span>) },
    { key: 'last_seen', label: 'Last seen', width: 72, sort: 'last_seen_at', text: seenText, render: (a) => <span className="tabular-nums text-[#334155]">{seenText(a)}</span> },
    { key: 'open_findings', label: 'Findings', width: 66, align: 'right', sort: 'open_findings', text: (a) => String(a.open_findings ?? 0), render: (a) => <b className="font-semibold tabular-nums text-[#0F172A]">{(a.open_findings ?? 0).toLocaleString()}</b> },
  ],
};
export default assets;
