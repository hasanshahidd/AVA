/**
 * discoveryObservations — what ONE discovery run saw (GET /discovery/runs/{id}/observations), or the open
 * review inbox (GET /discovery/inbox). This is the basis of the per-run numbers on a scan row
 * (awaiting login = resolution "unclaimed" · added to inventory = "created" · matched existing = "merged" ·
 * needs review = "review" · dismissed = "ignored"), which are counts of that run's observation rows —
 * NOT the deduplicated device backlog (entity `hosts`).
 *
 * Filter keys: run (one run id) OR inbox=open (the review queue; no run) · resolution · kind (device type) ·
 * source · named · tier (identified · partial · dark: how far a run's device was identified).
 */
import apiClient from '@/lib/api';
import { dec, type Filters } from '../filters';
import { Mark, matches } from '../mark';
import type { EntityDef, Facet, GroupCount } from './types';

export type ObsRow = {
  id: number; run_id?: number | null; source?: string | null; observed_at?: string | null; ip_address?: string | null; host_name?: string | null;
  mac_address?: string | null; vendor?: string | null; device_type?: string | null; os_guess?: string | null; open_ports?: number[];
  resolution?: string | null; asset_id?: number | null; asset_name?: string | null; resolution_note?: string | null; kind?: string | null; status?: string | null;
};
const RES = [
  { value: 'unclaimed', label: 'Awaiting login' }, { value: 'created', label: 'Added to inventory' }, { value: 'merged', label: 'Matched an existing asset' },
  { value: 'review', label: 'Needs review' }, { value: 'ignored', label: 'Dismissed' }, { value: 'pending', label: 'Pending' },
];
const lower = (s?: string | null) => String(s ?? '').trim().toLowerCase() || 'none';
/** The Attention queue's own grouping rule (asset-discovery/page.tsx imports it). */
export const obsKind = (o: ObsRow) => (typeof o.kind === 'string' && o.kind) || (typeof o.device_type === 'string' && o.device_type) || (typeof o.status === 'string' && o.status) || 'Needs a decision';
/** identified / partial / dark for a run's device list. The rule is built on the Discovery page's own
    device-type tables, so that page registers it at load (asset-discovery/page.tsx).
    shortcut: a `tier` drill resolves only where the rule is registered (the Discovery page, the one place
    that emits it); move the type tables here if another page needs it. */
let tierRule: ((o: ObsRow) => string) | null = null;
export const setObsTierRule = (fn: (o: ObsRow) => string) => { tierRule = fn; };
const TIERS = [{ value: 'identified', label: 'Identified' }, { value: 'partial', label: 'Found, type unknown' }, { value: 'dark', label: 'Unidentified' }];
const pass = (v: string, f?: string) => {
  if (!f) return true;
  const inc = dec.include(f).map((x) => x.toLowerCase()), exc = dec.exclude(f).map((x) => x.toLowerCase());
  return (!inc.length || inc.includes(v)) && !exc.includes(v);
};
/** The observations a filter set means, out of the rows of its run / the inbox. Pure. */
export function applyObsFilters<T extends ObsRow>(all: T[], f: Filters, q?: string, matchOn?: string[]): T[] {
  const named = dec.bool(f.named);
  const fields = matchOn?.length ? matchOn : ['ip_address', 'host_name', 'mac_address', 'vendor'];
  const text = (q ?? f.q ?? '').trim();
  return all.filter((o) =>
    pass(lower(o.resolution), f.resolution) && pass(obsKind(o).toLowerCase(), f.kind) && pass(lower(o.source), f.source) && (!f.tier || !tierRule || pass(tierRule(o), f.tier)) &&
    (named == null || !!o.host_name === named) && matches(text, ...fields.map((k) => (o as Record<string, unknown>)[k] as string)));
}

const cache = new Map<string, { at: number; data: Promise<ObsRow[]> }>();
export function loadObservations(f: Filters): Promise<ObsRow[]> {
  const key = f.run ? `run:${f.run}` : 'inbox';
  const hit = cache.get(key);
  if (hit && Date.now() - hit.at < 30_000) return hit.data;
  const data = (f.run
    ? apiClient.get(`/discovery/runs/${encodeURIComponent(f.run)}/observations`)
    : apiClient.get('/discovery/inbox', { params: { status_filter: 'open' } })).then((r) => (r.data?.observations ?? []) as ObsRow[]);
  data.catch(() => cache.delete(key));
  cache.set(key, { at: Date.now(), data });
  return data;
}

const FACETS: Facet[] = [
  { key: 'run', label: 'Scan run', type: 'text' },
  { key: 'inbox', label: 'Review queue', type: 'enum', options: [{ value: 'open', label: 'Open, awaiting a decision' }] },
  { key: 'resolution', label: 'Outcome', type: 'enum', options: RES },
  { key: 'kind', label: 'Kind', type: 'enum' },
  { key: 'source', label: 'Scope kind', type: 'enum' },
  { key: 'tier', label: 'Identification', type: 'enum', options: TIERS },
  { key: 'named', label: 'Named', type: 'bool', trueLabel: 'Has a host name', falseLabel: 'No host name' },
];
const resLabel = (v: string) => RES.find((x) => x.value === v)?.label ?? (v === 'none' ? 'No outcome' : v);
const nameOf = (o: ObsRow) => o.host_name || o.ip_address || o.mac_address || `Observation ${o.id}`;
const SORTS: Record<string, (a: ObsRow, b: ObsRow) => number> = {
  ip: (a, b) => (a.ip_address || '').localeCompare(b.ip_address || '', undefined, { numeric: true }),
  name: (a, b) => nameOf(a).localeCompare(nameOf(b)),
  resolution: (a, b) => lower(a.resolution).localeCompare(lower(b.resolution)),
};
const groupKey = (o: ObsRow, by: string) => (by === 'resolution' ? lower(o.resolution) : by === 'kind' ? obsKind(o).toLowerCase() : lower(o.source));

const discoveryObservations: EntityDef<ObsRow> = {
  key: 'discoveryObservations', label: 'observation', plural: 'observations', implemented: true,
  registerPath: '/asset-discovery',
  toRegisterUrl: (f) => (f.run ? '/asset-discovery?tab=runs' : '/asset-discovery?tab=inbox'),
  fetch: async (f, o) => {
    let rows = applyObsFilters(await loadObservations(f), f, o.q, o.matchOn);
    const sort = o.sort ?? 'ip', key = sort.replace(/^-/, ''), dir = sort.startsWith('-') ? -1 : 1;
    if (SORTS[key]) rows = [...rows].sort((a, b) => SORTS[key](a, b) * dir || a.id - b.id);
    return { rows: rows.slice(o.skip, o.skip + o.limit), total: rows.length };
  },
  groups: async (f, by, o) => {
    const out = new Map<string, GroupCount>();
    for (const r of applyObsFilters(await loadObservations(f), f, o?.q, o?.matchOn)) {
      const k = groupKey(r, by);
      out.set(k, { key: k, label: by === 'resolution' ? resLabel(k) : by === 'kind' ? obsKind(r) : r.source || 'None', count: (out.get(k)?.count ?? 0) + 1 });
    }
    return Array.from(out.values()).sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
  },
  rowKey: (o) => o.id,
  rowHref: (o) => (o.asset_id ? `/assets/${o.asset_id}` : null),
  // relation: the inventory asset this observation became / matched
  rowDrill: (o) => (o.asset_id ? { entity: 'assets', filters: { id: String(o.asset_id) }, title: `The asset ${nameOf(o)} ${lower(o.resolution) === 'merged' ? 'matched' : 'became'}` } : null),
  defaultSort: 'ip',
  title: (f) => {
    const head = f.run ? `Seen by scan run #${f.run}` : 'Review queue';
    const bits = [f.resolution && [dec.include(f.resolution).map(resLabel).join(' or '), dec.exclude(f.resolution).map((v) => `not ${resLabel(v)}`).join(', ')].filter(Boolean).join(' · '), f.tier && dec.include(f.tier).map((v) => TIERS.find((t) => t.value === v)?.label ?? v).join(' or '), f.kind && `Kind: ${f.kind}`, f.source && `Scope: ${f.source}`].filter(Boolean);
    return [`Observations · ${head}`, ...bits].join(' · ');
  },
  facets: FACETS,
  groupBys: [{ key: 'resolution', label: 'Outcome' }, { key: 'kind', label: 'Kind' }, { key: 'source', label: 'Scope kind' }],
  searchFields: [{ key: 'ip_address', label: 'IP address' }, { key: 'host_name', label: 'Host name' }, { key: 'mac_address', label: 'MAC address' }, { key: 'vendor', label: 'Vendor' }],
  columns: [
    {
      key: 'name', label: 'Device', sort: 'name', text: nameOf,
      render: (o, { q }) => (
        <span className="block min-w-0">
          <span className="block truncate font-medium text-[#0F172A]" title={nameOf(o)}><Mark text={nameOf(o)} q={q} /></span>
          <span className="block truncate text-[10.5px] text-[#94A3B8]"><Mark text={[o.ip_address, o.mac_address, o.vendor].filter(Boolean).join(' · ')} q={q} /></span>
        </span>
      ),
    },
    { key: 'kind', label: 'Kind', width: 110, text: obsKind, render: (o) => <span className="block truncate text-[#334155]">{obsKind(o)}</span> },
    { key: 'resolution', label: 'Outcome', width: 170, sort: 'resolution', text: (o) => resLabel(lower(o.resolution)), render: (o) => <span className="block truncate text-[#334155]" title={o.resolution_note ?? ''}>{resLabel(lower(o.resolution))}{o.asset_name ? <span className="text-[#94A3B8]"> · {o.asset_name}</span> : null}</span> },
    { key: 'ports', label: 'Open ports', width: 100, text: (o) => (o.open_ports ?? []).join(' '), render: (o) => <span className="block truncate tabular-nums text-[#334155]">{(o.open_ports ?? []).join(', ') || '—'}</span> },
  ],
};
export default discoveryObservations;
