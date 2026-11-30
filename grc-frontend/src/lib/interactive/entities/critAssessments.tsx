/**
 * critAssessments — criticality assessments: Information System (ISCA) and Infrastructure Asset (IACA)
 * items together, from GET /criticality-assessments/info-system and /infra-asset. The analytics page
 * and the list page count through `applyCritFilters`, so a number and its drawer are the same rows.
 *
 * Filter keys: kind (isca · iaca) · band (mission_critical · high · moderate · low · none = not scored) ·
 * status (approval status; an item with none is "draft") · overdue (in a review state for more than
 * 14 days since submission) · linked (has an inventory asset) · asset (linked asset id) · id ("isca:12").
 */
import apiClient from '@/lib/api';
import { dec, type Filters } from '../filters';
import { Mark, matches } from '../mark';
import { registerUrl } from './describe';
import type { EntityDef, Facet, GroupCount } from './types';

export type CritRow = {
  id: number; kind: 'isca' | 'iaca'; name: string; criticality_level?: string | null; approval_status?: string | null; submitted_at?: string | null;
  linked_asset_id?: number | null; linked_asset_name?: string | null; total_score?: number | null;
  business_owner_user_name?: string | null; business_owner_name?: string | null; assessor_user_name?: string | null; assessor_name?: string | null;
};
export const CRIT_SLA_DAYS = 14;
export const CRIT_BANDS = ['mission_critical', 'high', 'moderate', 'low', 'none'];
export const CRIT_BAND_COLOR: Record<string, string> = { mission_critical: '#f43f5e', high: '#fb923c', moderate: '#fbbf24', low: '#34d399', none: '#cbd5e1' };
export const CRIT_STATUS_COLOR: Record<string, string> = { draft: '#94a3b8', submitted: '#3b82f6', business_owner_review: '#f59e0b', ciso_review: '#8b5cf6', approved: '#10b981', rejected: '#f43f5e', returned: '#fb923c' };
const REVIEW = ['submitted', 'business_owner_review', 'ciso_review'];
const words = (s: string) => (s === 'none' ? 'Not scored' : s.replace(/_/g, ' ').replace(/^\w/, (c) => c.toUpperCase()));
export const critBand = (r: CritRow) => (CRIT_BANDS.includes(r.criticality_level || '') ? (r.criticality_level as string) : 'none');
export const critStatus = (r: CritRow) => r.approval_status || 'draft';
export const critDaysInReview = (r: CritRow) => (r.submitted_at ? Math.floor((Date.now() - new Date(r.submitted_at).getTime()) / 86_400_000) : null);
/** Still in a review state and submitted more than the SLA ago (strictly more than 14 × 24 h). */
export const critOverdue = (r: CritRow) => !!r.submitted_at && REVIEW.includes(critStatus(r)) && Date.now() - new Date(r.submitted_at).getTime() > CRIT_SLA_DAYS * 86_400_000;
const pass = (v: string, f?: string) => {
  if (!f) return true;
  const inc = dec.include(f).map((x) => x.toLowerCase()), exc = dec.exclude(f).map((x) => x.toLowerCase());
  return (!inc.length || inc.includes(v)) && !exc.includes(v);
};

/** The assessments a filter set means. Pure. */
export function applyCritFilters<T extends CritRow>(all: T[], f: Filters, q?: string, matchOn?: string[]): T[] {
  const overdue = dec.bool(f.overdue), linked = dec.bool(f.linked);
  const fields = matchOn?.length ? matchOn : ['name', 'linked_asset_name', 'owner', 'assessor'];
  const text = (q ?? f.q ?? '').trim();
  return all.filter((r) =>
    pass(r.kind, f.kind) && pass(critBand(r), f.band) && pass(critStatus(r), f.status) && pass(`${r.kind}:${r.id}`, f.id) &&
    pass(String(r.linked_asset_id ?? 'none'), f.asset) && (overdue == null || critOverdue(r) === overdue) && (linked == null || !!r.linked_asset_id === linked) &&
    matches(text, ...(fields.includes('name') ? [r.name] : []), ...(fields.includes('linked_asset_name') ? [r.linked_asset_name] : []),
      ...(fields.includes('owner') ? [r.business_owner_user_name, r.business_owner_name] : []), ...(fields.includes('assessor') ? [r.assessor_user_name, r.assessor_name] : [])));
}
/** Tag the two list payloads with their kind (the pages hold them already; no second fetch). */
export const critRows = (iscas: unknown[] = [], iacas: unknown[] = []): CritRow[] =>
  [...(iscas as CritRow[]).map((r) => ({ ...r, kind: 'isca' as const })), ...(iacas as CritRow[]).map((r) => ({ ...r, kind: 'iaca' as const }))];

let cache: { at: number; rows: Promise<CritRow[]> } | null = null;
export function loadCrit(): Promise<CritRow[]> {
  if (!cache || Date.now() - cache.at > 30_000) {
    const rows = Promise.all([apiClient.get('/criticality-assessments/info-system'), apiClient.get('/criticality-assessments/infra-asset')])
      .then(([a, b]) => critRows(a.data ?? [], b.data ?? []));
    rows.catch(() => { cache = null; });
    cache = { at: Date.now(), rows };
  }
  return cache.rows;
}

const KINDS = [{ value: 'isca', label: 'Information System (ISCA)' }, { value: 'iaca', label: 'Infrastructure Asset (IACA)' }];
export const CRIT_FACETS: Facet[] = [
  { key: 'kind', label: 'Kind', type: 'enum', options: KINDS },
  { key: 'band', label: 'Criticality', type: 'enum', options: CRIT_BANDS.map((b) => ({ value: b, label: words(b), color: CRIT_BAND_COLOR[b] })) },
  { key: 'status', label: 'Approval', type: 'enum', options: Object.keys(CRIT_STATUS_COLOR).map((s) => ({ value: s, label: words(s), color: CRIT_STATUS_COLOR[s] })) },
  { key: 'overdue', label: 'Approval SLA', type: 'bool', trueLabel: `Over ${CRIT_SLA_DAYS} days in review`, falseLabel: 'Within SLA / not in review' },
  { key: 'linked', label: 'Inventory asset', type: 'bool', trueLabel: 'Linked to an asset', falseLabel: 'No linked asset' },
  { key: 'asset', label: 'Asset', type: 'text' },
  { key: 'id', label: 'Assessment', type: 'text', pick: false },
];
const RANK = ['none', 'low', 'moderate', 'high', 'mission_critical'];
const SORTS: Record<string, (a: CritRow, b: CritRow) => number> = {
  band: (a, b) => RANK.indexOf(critBand(a)) - RANK.indexOf(critBand(b)),
  name: (a, b) => a.name.localeCompare(b.name),
  status: (a, b) => critStatus(a).localeCompare(critStatus(b)),
  days: (a, b) => (critDaysInReview(a) ?? -1) - (critDaysInReview(b) ?? -1),
};
const groupKey = (r: CritRow, by: string) => (by === 'kind' ? r.kind : by === 'band' ? critBand(r) : critStatus(r));
const groupLabel = (k: string, by: string) => (by === 'kind' ? KINDS.find((x) => x.value === k)?.label ?? k : words(k));

const critAssessments: EntityDef<CritRow> = {
  key: 'critAssessments', label: 'criticality assessment', plural: 'criticality assessments', implemented: true,
  registerPath: '/assets/criticality-assessments',
  toRegisterUrl: (f, o) => registerUrl('/assets/criticality-assessments', f, o),
  fetch: async (f, o) => {
    let rows = applyCritFilters(await loadCrit(), f, o.q, o.matchOn);
    const sort = o.sort ?? '-band', key = sort.replace(/^-/, ''), dir = sort.startsWith('-') ? -1 : 1;
    if (SORTS[key]) rows = [...rows].sort((a, b) => SORTS[key](a, b) * dir || a.name.localeCompare(b.name));
    return { rows: rows.slice(o.skip, o.skip + o.limit), total: rows.length };
  },
  groups: async (f, by, o) => {
    const out = new Map<string, GroupCount>();
    for (const r of applyCritFilters(await loadCrit(), f, o?.q, o?.matchOn)) { const k = groupKey(r, by); out.set(k, { key: k, label: groupLabel(k, by), count: (out.get(k)?.count ?? 0) + 1 }); }
    return Array.from(out.values()).sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
  },
  rowKey: (r) => `${r.kind}:${r.id}`,
  rowHref: (r) => `/assets/criticality-assessments?open=${r.kind}:${r.id}`,
  defaultSort: '-band',
  facets: CRIT_FACETS,
  groupBys: [{ key: 'band', label: 'Criticality' }, { key: 'kind', label: 'Kind' }, { key: 'status', label: 'Approval' }],
  searchFields: [{ key: 'name', label: 'Name' }, { key: 'linked_asset_name', label: 'Linked asset' }, { key: 'owner', label: 'Business owner' }, { key: 'assessor', label: 'Assessor' }],
  columns: [
    {
      key: 'name', label: 'Assessment', sort: 'name', text: (r) => r.name,
      render: (r, { q }) => (
        <span className="block min-w-0">
          <span className="block truncate font-medium text-[#0F172A]" title={r.name}><Mark text={r.name} q={q} /></span>
          <span className="block truncate text-[10.5px] text-[#94A3B8]">{r.kind.toUpperCase()}{r.linked_asset_name ? <> · <Mark text={r.linked_asset_name} q={q} /></> : ' · no linked asset'}</span>
        </span>
      ),
    },
    { key: 'band', label: 'Criticality', width: 118, sort: 'band', text: (r) => words(critBand(r)), render: (r) => <span className="inline-flex items-center gap-1.5 text-[#334155]"><i aria-hidden className="inline-block h-[8px] w-[8px] rounded-[2px]" style={{ background: CRIT_BAND_COLOR[critBand(r)] }} />{words(critBand(r))}</span> },
    { key: 'status', label: 'Approval', width: 132, sort: 'status', text: (r) => words(critStatus(r)), render: (r) => <span className="text-[#334155]">{words(critStatus(r))}</span> },
    { key: 'days', label: 'Days in review', width: 92, align: 'right', sort: 'days', text: (r) => (critDaysInReview(r) == null ? '' : String(critDaysInReview(r))), render: (r) => (critDaysInReview(r) == null ? <span className="text-[#94A3B8]">—</span> : <b className="font-semibold tabular-nums" style={{ color: critOverdue(r) ? '#BE123C' : '#0F172A' }}>{critDaysInReview(r)}</b>) },
    { key: 'score', label: 'Score', width: 54, align: 'right', text: (r) => (r.total_score == null ? '' : String(r.total_score)), render: (r) => <span className="tabular-nums text-[#334155]">{r.total_score ?? '—'}</span> },
  ],
};
export default critAssessments;
