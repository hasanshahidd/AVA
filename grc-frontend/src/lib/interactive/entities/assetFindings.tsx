/**
 * assetFindings — the DISTINCT open findings on ONE asset: the per-asset basis.
 *
 * GET /assets/{id}/open-findings returns exactly the rows an asset row's `open_findings` number counts
 * (same query, same per-asset fold), so `assets` row number == this drawer total for every asset,
 * including uncredentialed sweep hosts, which the dashboard findings basis (entity `findings`) leaves
 * out. Use `findings` for estate-wide numbers and this entity for any number shown ON an asset.
 *
 * Filter keys: asset (one asset id, required) · severity (list) · kev · has_cve (bools).
 */
import apiClient from '@/lib/api';
import { rememberName } from '../names';
import { dec, type Filters } from '../filters';
import { Mark, matches } from '../mark';
import { SEV, SEV_ORDER, sevOf, utc } from '../tokens';
import { registerUrl } from './describe';
import type { EntityDef, Facet, GroupCount } from './types';

export type AssetFindingRow = {
  id: number; vuln_id?: string | null; title: string; severity?: string | null; status?: string | null; cve_id?: string | null;
  cvss_score?: number | null; epss_score?: number | null; kev_flag?: boolean | null; source?: string | null; discovered_at?: string | null;
};
type Payload = { asset: { id: number; name: string }; total: number; findings: AssetFindingRow[] };

const cache = new Map<string, { at: number; data: Promise<Payload> }>();
function load(asset: string): Promise<Payload> {
  const hit = cache.get(asset);
  if (hit && Date.now() - hit.at < 30_000) return hit.data;
  const data = apiClient.get(`/assets/${encodeURIComponent(asset)}/open-findings`).then((r) => {
    const d = r.data as Payload;
    rememberName('asset', asset, d.asset?.name);   // the chip reads "Asset: DESKTOP-CE3EFJB", not the id
    return d;
  });
  data.catch(() => cache.delete(asset));
  cache.set(asset, { at: Date.now(), data });
  return data;
}
const passList = (v: string, f?: string) => {
  if (!f) return true;
  const inc = dec.include(f), exc = dec.exclude(f);
  return (!inc.length || inc.includes(v)) && !exc.includes(v);
};
async function rowsFor(f: Filters, q?: string, matchOn?: string[]): Promise<AssetFindingRow[]> {
  if (!f.asset) throw new Error('assetFindings needs an asset id (filters.asset).');
  const kev = dec.bool(f.kev), cve = dec.bool(f.has_cve);
  const fields = matchOn?.length ? matchOn : ['title', 'cve_id', 'vuln_id'];
  return (await load(f.asset)).findings.filter((r) =>
    passList(sevOf(r.severity), f.severity) && (kev == null || !!r.kev_flag === kev) && (cve == null || !!r.cve_id === cve) &&
    matches(q ?? '', ...fields.map((k) => (r as Record<string, unknown>)[k] as string)));
}
const rank = (r: AssetFindingRow) => SEV_ORDER.indexOf(sevOf(r.severity));
const SORTS: Record<string, (a: AssetFindingRow, b: AssetFindingRow) => number> = {
  severity: (a, b) => rank(b) - rank(a),
  title: (a, b) => a.title.localeCompare(b.title),
  cvss: (a, b) => (a.cvss_score ?? -1) - (b.cvss_score ?? -1),
  discovered_at: (a, b) => (utc(a.discovered_at)?.getTime() ?? 0) - (utc(b.discovered_at)?.getTime() ?? 0),
};
const FACETS: Facet[] = [
  { key: 'severity', label: 'Severity', type: 'enum', options: SEV_ORDER.map((s) => ({ value: s, label: SEV[s].label, color: SEV[s].c })) },
  { key: 'kev', label: 'CISA KEV', type: 'bool', trueLabel: 'CISA KEV', falseLabel: 'Not in CISA KEV' },
  { key: 'has_cve', label: 'Carries a CVE', type: 'bool', trueLabel: 'Carries a CVE', falseLabel: 'No CVE' },
  { key: 'asset', label: 'Asset', type: 'text' },
];
const SevPill = ({ s }: { s?: string | null }) => {
  const t = SEV[sevOf(s)];
  return <span className="inline-flex items-center gap-1.5 whitespace-nowrap rounded-full px-2 py-[1px] text-[11px] font-semibold" style={{ background: t.bg, color: t.ink }}><i aria-hidden className="inline-block h-[6px] w-[6px] rounded-full" style={{ background: t.c }} />{t.label}</span>;
};
const age = (r: AssetFindingRow) => { const d = utc(r.discovered_at); return d ? Math.max(0, Math.floor((Date.now() - d.getTime()) / 864e5)) : null; };

const assetFindings: EntityDef<AssetFindingRow> = {
  key: 'assetFindings', label: 'open finding', plural: 'open findings', implemented: true,
  registerPath: '/assets',
  // "Open in register" = the asset's own findings list (Vulnerabilities tab), which counts on THIS per-asset basis, so
  // the drawer total and the list agree for every asset. The estate findings register is on the dashboard basis, which
  // leaves an uncredentialed sweep host out (asset 296 locally: 104 here, 0 there), so it is used only for filters the
  // asset list cannot apply (KEV, has-CVE), where the asset + filters travel as removable chips.
  toRegisterUrl: (f, o) => {
    const other = Object.keys(f).filter((k) => k !== 'asset' && k !== 'severity');
    if (!f.asset || !/^\d+$/.test(f.asset) || other.length) return registerUrl('/vulnerabilities', f, o, { pane: 'reg' });
    const p = new URLSearchParams({ tab: 'vulnerabilities' });
    if (f.severity) p.set('c.vulns.severity', f.severity);
    if (o?.q) p.set('c.vulns.q', o.q);
    return `/assets/${f.asset}?${p.toString()}`;
  },
  fetch: async (f, o) => {
    let rows = await rowsFor(f, o.q, o.matchOn);
    const sort = o.sort ?? '-severity', key = sort.replace(/^-/, ''), desc = sort.startsWith('-');
    if (SORTS[key]) rows = [...rows].sort((a, b) => SORTS[key](a, b) * (desc ? -1 : 1) || a.id - b.id);
    return { rows: rows.slice(o.skip, o.skip + o.limit), total: rows.length };
  },
  groups: async (f, by, o) => {
    const out = new Map<string, GroupCount>();
    for (const r of await rowsFor(f, o?.q, o?.matchOn)) {
      const key = by === 'source' ? (r.source || 'manual').toLowerCase() : sevOf(r.severity);
      out.set(key, { key, label: by === 'source' ? key : SEV[sevOf(key)].label, count: (out.get(key)?.count ?? 0) + 1 });
    }
    const list = Array.from(out.values());
    return by === 'severity' ? SEV_ORDER.flatMap((s) => list.filter((g) => g.key === s)) : list.sort((a, b) => b.count - a.count);
  },
  rowKey: (r) => r.id,
  rowHref: (r) => `/vulnerabilities/${r.id}`,
  defaultSort: '-severity',
  title: (f) => `Open findings on asset ${f.asset ?? ''}${f.severity ? ` · ${dec.include(f.severity).map((s) => SEV[sevOf(s)].label).join(' + ')}` : ''}`,
  facets: FACETS,
  groupBys: [{ key: 'severity', label: 'Severity' }],
  searchFields: [{ key: 'title', label: 'Title' }, { key: 'cve_id', label: 'CVE' }, { key: 'vuln_id', label: 'Finding ID' }],
  columns: [
    {
      key: 'title', label: 'Finding', sort: 'title', text: (r) => r.title,
      render: (r, { q }) => (
        <span className="block min-w-0">
          <span className="block truncate font-medium text-[#0F172A]" title={r.title}><Mark text={r.title} q={q} /></span>
          <span className="block truncate text-[10.5px] text-[#94A3B8]"><Mark text={r.vuln_id || `VULN-${r.id}`} q={q} />{r.source ? ` · ${r.source}` : ''}</span>
        </span>
      ),
    },
    { key: 'severity', label: 'Severity', width: 86, sort: 'severity', text: (r) => SEV[sevOf(r.severity)].label, render: (r) => <SevPill s={r.severity} /> },
    { key: 'cvss', label: 'CVSS', width: 46, align: 'right', sort: 'cvss', text: (r) => (r.cvss_score == null ? '' : String(r.cvss_score)), render: (r) => <span className="tabular-nums">{r.cvss_score ?? '—'}</span> },
    { key: 'cve', label: 'CVE', width: 118, text: (r) => r.cve_id ?? '', render: (r, { q }) => (r.cve_id ? <span className="font-mono text-[11px] text-[#334155]"><Mark text={r.cve_id} q={q} /></span> : <span className="text-[#94A3B8]">—</span>) },
    { key: 'age', label: 'Age', width: 44, align: 'right', sort: 'discovered_at', text: (r) => String(age(r) ?? ''), render: (r) => <span className="tabular-nums">{age(r) == null ? '—' : `${age(r)}d`}</span> },
    { key: 'status', label: 'Status', width: 70, text: (r) => r.status ?? 'open', render: (r) => <span className="capitalize text-[#334155]">{(r.status ?? 'open').replace(/_/g, ' ')}</span> },
  ],
};
export default assetFindings;
