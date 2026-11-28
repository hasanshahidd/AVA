/**
 * assetChanges — entries of the estate-wide asset change journal (GET /asset-change-log), the rows the
 * Inventory → Asset history dashboard counts. One row = one recorded change to one asset (it may carry
 * many field changes). The dashboard counts through `applyChangeFilters`, with the journal's own
 * rules (change-history/model.ts: source, category, field label, Pakistan-time day), so a number and
 * its drawer are the same rows.
 *
 * Filter keys: days (period: 7 · 30 · 90, default 30) · source · category (the change touched a field of
 * that category) · field (it touched that field / section, by label) · actor · asset (asset id) ·
 * day (YYYY-MM-DD, Pakistan time) · hour ("YYYY-MM-DD, HH").
 * The journal read is capped at the newest 1,000 entries, exactly as the dashboard reads it.
 */
import apiClient from '@/lib/api';
import {
  CATEGORY_META, CATEGORY_ORDER, SOURCE_META, SOURCE_ORDER, TIME_ZONE, TZ_LABEL, type ChangeEntry, actorOf, categoryCounts, dayKey, entrySummary,
  fieldLabel, fieldsOf, fmtDate, fmtTime, sectionLabel, sourceMeta, sourceOf, totalOf, withUtc,
} from '@/app/(dashboard)/assets/[id]/_components/change-history/model';
import { dec, type Filters } from '../filters';
import { Mark, matches } from '../mark';
import { registerUrl } from './describe';
import type { EntityDef, Facet, GroupCount } from './types';

export const CHANGE_LIMIT = 1000;
/** Hour bucket in Pakistan time, e.g. "2026-11-11T17" (the Change volume chart's hourly axis; no comma: commas separate filter values). */
export const changeHourKey = (iso?: string) => (iso ? new Date(iso).toLocaleString('en-CA', { timeZone: TIME_ZONE, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', hour12: false }).replace(', ', 'T') : 'undated');
/** Categories a change touched (same rule as the dashboard's "Where changes happen"). */
export const changeCategories = (e: ChangeEntry): string[] => {
  const cats = Array.from(categoryCounts(e).keys());
  return cats.length ? cats : ['other'];
};
/** Field / section labels a change touched (same rule as "Most-changed fields"). */
export const changeFields = (e: ChangeEntry): string[] =>
  (e.sections && Object.keys(e.sections).length ? Object.keys(e.sections).map(sectionLabel) : fieldsOf(e).map(fieldLabel));
const lc = (s: string) => s.trim().toLowerCase();
const pass = (values: string[], f?: string) => {
  if (!f) return true;
  const inc = dec.include(f).map(lc), exc = dec.exclude(f).map(lc);
  return (!inc.length || values.some((v) => inc.includes(v))) && !values.some((v) => exc.includes(v));
};

/** The changes a filter set means. Pure. */
export function applyChangeFilters(all: ChangeEntry[], f: Filters, q?: string, matchOn?: string[]): ChangeEntry[] {
  const text = (q ?? f.q ?? '').trim();
  const on = matchOn?.length ? matchOn : ['asset', 'field', 'actor', 'detail'];
  return all.filter((e) =>
    pass([lc(sourceOf(e))], f.source) && pass(changeCategories(e), f.category) && pass(changeFields(e).map(lc), f.field) &&
    pass([lc(actorOf(e))], f.actor) && pass([String(e.asset_id ?? 'none')], f.asset) && pass([dayKey(e.created_at)], f.day) &&
    pass([lc(changeHourKey(e.created_at))], f.hour) &&
    matches(text, ...(on.includes('asset') ? [e.asset_name] : []), ...(on.includes('field') ? changeFields(e) : []),
      ...(on.includes('actor') ? [actorOf(e)] : []), ...(on.includes('detail') ? [e.detail, e.action] : [])));
}

const cache = new Map<number, { at: number; data: Promise<ChangeEntry[]> }>();
export const changeDays = (f: Filters) => { const n = Number(f.days); return [7, 30, 90].includes(n) ? n : 30; };
export function loadChanges(days = 30): Promise<ChangeEntry[]> {
  const hit = cache.get(days);
  if (hit && Date.now() - hit.at < 30_000) return hit.data;
  const data = apiClient.get('/asset-change-log', { params: { days, limit: CHANGE_LIMIT } }).then((r) => withUtc((r.data ?? []) as ChangeEntry[]));
  data.catch(() => cache.delete(days));
  cache.set(days, { at: Date.now(), data });
  return data;
}

const srcOpts = SOURCE_ORDER.map((s) => ({ value: s, label: SOURCE_META[s]?.label ?? s, color: SOURCE_META[s]?.color }));
const catOpts = CATEGORY_ORDER.map((c) => ({ value: c, label: CATEGORY_META[c]?.label ?? c, color: CATEGORY_META[c]?.color }));
export const CHANGE_FACETS: Facet[] = [
  { key: 'days', label: 'Period', type: 'enum', options: [{ value: '7', label: 'Last 7 days' }, { value: '30', label: 'Last 30 days' }, { value: '90', label: 'Last 90 days' }] },
  { key: 'source', label: 'Made by', type: 'enum', options: srcOpts },
  { key: 'category', label: 'Category', type: 'enum', options: catOpts },
  { key: 'field', label: 'Field', type: 'text' },
  { key: 'actor', label: 'Contributor', type: 'text' },
  { key: 'asset', label: 'Asset', type: 'text' },
  { key: 'day', label: `Day (${TZ_LABEL})`, type: 'text' },
  { key: 'hour', label: `Hour (${TZ_LABEL})`, type: 'text' },
];
const groupValues = (e: ChangeEntry, by: string): [string, string][] => {
  if (by === 'source') return [[lc(sourceOf(e)), sourceMeta(sourceOf(e)).label]];
  if (by === 'category') return changeCategories(e).map((c) => [c, CATEGORY_META[c]?.label ?? c]);
  if (by === 'field') return Array.from(new Set(changeFields(e))).map((x) => [lc(x), x]);
  if (by === 'actor') return [[lc(actorOf(e)), actorOf(e)]];
  if (by === 'day') return [[dayKey(e.created_at), fmtDate(e.created_at) || 'Undated']];
  return [[String(e.asset_id ?? 'none'), e.asset_name || (e.asset_id ? `Asset ${e.asset_id}` : 'No asset named')]];
};
const SORTS: Record<string, (a: ChangeEntry, b: ChangeEntry) => number> = {
  when: (a, b) => (Date.parse(a.created_at ?? '') || 0) - (Date.parse(b.created_at ?? '') || 0),
  fields: (a, b) => totalOf(a) - totalOf(b),
  asset: (a, b) => (a.asset_name || '').localeCompare(b.asset_name || ''),
  source: (a, b) => sourceOf(a).localeCompare(sourceOf(b)),
};

const assetChanges: EntityDef<ChangeEntry> = {
  key: 'assetChanges', label: 'asset change', plural: 'asset changes', implemented: true,
  registerPath: '/assets',
  toRegisterUrl: (f, o) => registerUrl('/assets', f, o, { tab: 'history' }),
  fetch: async (f, o) => {
    let rows = applyChangeFilters(await loadChanges(changeDays(f)), f, o.q, o.matchOn);
    const sort = o.sort ?? '-when', key = sort.replace(/^-/, ''), dir = sort.startsWith('-') ? -1 : 1;
    if (SORTS[key]) rows = [...rows].sort((a, b) => SORTS[key](a, b) * dir || b.id - a.id);
    return { rows: rows.slice(o.skip, o.skip + o.limit), total: rows.length };
  },
  // a change that touched several categories / fields counts once under each
  groups: async (f, by, o) => {
    const out = new Map<string, GroupCount>();
    for (const e of applyChangeFilters(await loadChanges(changeDays(f)), f, o?.q, o?.matchOn))
      for (const [key, label] of groupValues(e, by)) out.set(key, { key, label, count: (out.get(key)?.count ?? 0) + 1 });
    return Array.from(out.values()).sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
  },
  rowKey: (e) => e.id,
  rowHref: (e) => (e.asset_id ? `/assets/${e.asset_id}/history` : null),
  defaultSort: '-when',
  title: (f) => {
    const bits = [f.source && `Made by: ${dec.include(f.source).map((s) => sourceMeta(s).label).join(' or ')}`, f.category && `Category: ${dec.include(f.category).map((c) => CATEGORY_META[c]?.label ?? c).join(' or ')}`,
      f.field && `Field: ${f.field}`, f.actor && `By: ${f.actor}`, f.asset && `Asset: ${f.asset}`, f.day && `Day: ${f.day}`, f.hour && `Hour: ${f.hour}:00`].filter(Boolean);
    return [`Asset changes · last ${changeDays(f)} days`, ...bits].join(' · ');
  },
  facets: CHANGE_FACETS,
  groupBys: [{ key: 'asset', label: 'Asset' }, { key: 'source', label: 'Made by' }, { key: 'category', label: 'Category' }, { key: 'field', label: 'Field' }, { key: 'actor', label: 'Contributor' }, { key: 'day', label: 'Day' }],
  searchFields: [{ key: 'asset', label: 'Asset' }, { key: 'field', label: 'Field' }, { key: 'actor', label: 'Contributor' }, { key: 'detail', label: 'Detail' }],
  columns: [
    { key: 'when', label: `When (${TZ_LABEL})`, width: 122, sort: 'when', text: (e) => `${fmtDate(e.created_at)} ${fmtTime(e.created_at)}`, render: (e) => <span className="tabular-nums text-[#334155]">{fmtDate(e.created_at)}, {fmtTime(e.created_at)}</span> },
    { key: 'asset', label: 'Asset', width: 160, sort: 'asset', text: (e) => e.asset_name ?? '', render: (e, { q }) => <span className="block truncate font-medium text-[#0F172A]" title={e.asset_name ?? ''}><Mark text={e.asset_name || (e.asset_id ? `Asset ${e.asset_id}` : '—')} q={q} /></span> },
    {
      key: 'what', label: 'What changed', text: (e) => entrySummary(e),
      render: (e, { q }) => (
        <span className="block min-w-0">
          <span className="block truncate text-[#0F172A]" title={entrySummary(e)}><Mark text={entrySummary(e)} q={q} /></span>
          <span className="block truncate text-[10.5px] text-[#94A3B8]">{changeCategories(e).map((c) => CATEGORY_META[c]?.label ?? c).join(' · ')}</span>
        </span>
      ),
    },
    { key: 'fields', label: 'Fields', width: 54, align: 'right', sort: 'fields', text: (e) => String(totalOf(e)), render: (e) => <b className="font-semibold tabular-nums text-[#0F172A]">{totalOf(e).toLocaleString()}</b> },
    { key: 'source', label: 'Made by', width: 110, sort: 'source', text: (e) => actorOf(e), render: (e, { q }) => <span className="block truncate text-[#334155]"><i aria-hidden className="mr-1.5 inline-block h-[7px] w-[7px] rounded-full" style={{ background: sourceMeta(sourceOf(e)).color }} /><Mark text={actorOf(e)} q={q} /></span> },
  ],
};
export default assetChanges;
