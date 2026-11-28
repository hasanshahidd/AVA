'use client';

/**
 * Search + filters for ONE list inside a page (a card, a tab, a sub-table): the kit's SmartSearch in
 * local mode, bound to the URL under its own namespace so several lists coexist on one page:
 *
 *   ?c.packages.q=openssl&c.packages.source=dpkg&c.nics.status=Up
 *
 *   const DEF: ListDef<Pkg> = { key: 'packages', scope: 'installed packages on this asset',
 *     fields: [{ key: 'name', label: 'Name', get: (p) => p.name }], facets: [...] };
 *   const card = useListSearch(DEF, rows);
 *   <ListBar def={DEF} list={card} />            // search · Match on · Filter · "N of M" · "⋯" (export, copy link)
 *   {card.rows.map(...)}  <ListEmpty def={DEF} list={card} />
 *
 * `scope` says in words WHAT the box searches; it is the placeholder, the aria-label and the
 * `data-list-scope` attribute, so a search bar can never be mistaken for another list's.
 * The count on the bar (`data-list-count`) is the number of rows rendered: both come from `list.rows`.
 */
import { useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { ArrowDown, ArrowUp, MoreHorizontal } from 'lucide-react';
import { SmartSearch, applySmartSearch, useUrlSmartSearch, EMPTY_SEARCH, type SmartSearchState } from '@/components/interactive/SmartSearch';
import { useOverlays } from '@/components/interactive/overlays';
import { SavedViews } from '@/components/interactive/SavedViews';
import type { EntityDef, Facet } from './entities/types';
import { dataFile } from './export/actions';
import { searchEverywhereHref } from './specLinks';

export type ListField<R> = { key: string; label: string; get: (r: R) => unknown };
export type ListFacet<R> = Facet & { get: (r: R) => unknown };
export type ListDef<R = any> = {
  key: string;                 // URL namespace: c.<key>.*
  scope: string;               // what this box searches, in words: "installed packages on this asset"
  fields: ListField<R>[];      // "Match on" fields; also the CSV columns
  facets?: ListFacet<R>[];     // enum facets without `options` get the values present in the rows
};

export const cell = (v: unknown): string => (Array.isArray(v) ? v.filter((x) => x != null && x !== '').join(' ') : v == null ? '' : String(v));

/** The one filter function: the bar's count, the rows on screen and the page-wide search all use it. */
export function filterList<R>(def: ListDef<R>, rows: R[], s: SmartSearchState): R[] {
  return applySmartSearch(rows, s, def.facets ?? [], {
    fields: def.fields.map((f) => f.key),
    text: (r, k) => cell(def.fields.find((f) => f.key === k)?.get(r)),
    value: (r, k) => def.facets?.find((f) => f.key === k)?.get(r),
  });
}

function facetsWithOptions<R>(def: ListDef<R>, rows: R[]): Facet[] {
  return (def.facets ?? []).map(({ get, ...f }) => {
    if (f.type !== 'enum' || f.options) return f;
    const seen = new Map<string, string>();
    for (const r of rows) { const v = cell(get(r)); if (v && !/[,!]/.test(v) && !seen.has(v.toLowerCase())) seen.set(v.toLowerCase(), v); }
    return { ...f, options: Array.from(seen.values()).sort((a, b) => a.localeCompare(b, undefined, { numeric: true })).map((v) => ({ value: v, label: v })) };
  });
}

export type SortState = { key: string; dir: 1 | -1 } | null;
const cmp = (a: unknown, b: unknown) => (typeof a === 'number' && typeof b === 'number' ? a - b : cell(a).localeCompare(cell(b), undefined, { numeric: true, sensitivity: 'base' }));

export function useListSearch<R>(def: ListDef<R>, all: R[]) {
  const [s, setS] = useUrlSmartSearch(`c.${def.key}`);
  const [sort, setSort] = useState<SortState>(null);
  const facets = useMemo(() => facetsWithOptions(def, all), [def, all]);
  const rows = useMemo(() => {
    const out = filterList(def, all, s);
    const get = sort && (def.fields.find((f) => f.key === sort.key)?.get ?? def.facets?.find((f) => f.key === sort.key)?.get);
    return get ? [...out].sort((a, b) => cmp(get(a), get(b)) * sort.dir) : out;
  }, [def, all, s, sort]);
  const active = !!s.q.trim() || Object.keys(s.filters).length > 0;
  // keep the list's height while it is filtered, so the card (and the page under the cursor) does not jump
  const box = useRef<HTMLDivElement>(null);
  const tall = useRef(0);
  useLayoutEffect(() => {
    const el = box.current;
    if (!el) return;
    if (!active) { el.style.minHeight = ''; tall.current = el.offsetHeight; } else if (tall.current) el.style.minHeight = `${tall.current}px`;
  });
  return {
    s, setS, rows, total: all.length, facets, active, box, sort,
    q: s.q,
    clear: () => setS(EMPTY_SEARCH),
    /** one-click filter from a summary count: toggles `key = value` */
    toggle: (key: string, value: string) => setS({ ...s, filters: s.filters[key] === value ? Object.fromEntries(Object.entries(s.filters).filter(([k]) => k !== key)) : { ...s.filters, [key]: value } }),
    toggleSort: (key: string) => setSort((cur) => (cur?.key !== key ? { key, dir: 1 } : cur.dir === 1 ? { key, dir: -1 } : null)),
  };
}
export type ListSearch<R = any> = ReturnType<typeof useListSearch<R>>;

/** The bar: search, Match on, Filter, the "N of M" count and a "⋯" menu (export the filtered rows, copy link, clear). */
export function ListBar<R>({ def, list, className = '', slash = false, views, children }: { def: ListDef<R>; list: ListSearch<R>; className?: string; slash?: boolean; /** saved-views scope: lets the user save this search + filters by name */ views?: string; children?: ReactNode }) {
  const overlays = useOverlays();
  // One export behaviour in the whole product (KIT.md §10): the rows on screen as an entity, through the kit's
  // data-file path (header block with the search and filters, progress toast, CSV or Excel).
  const exportRows = (kind: 'csv' | 'xlsx') => {
    const rows = list.rows;
    const entity: EntityDef<R> = {
      key: 'packages', label: 'row', plural: 'rows', implemented: true, registerPath: '', toRegisterUrl: () => '',
      fetch: async (_f, o) => ({ rows: rows.slice(o.skip, o.skip + o.limit), total: rows.length }),
      columns: def.fields.map((f) => ({ key: f.key, label: f.label, text: (r: R) => cell(f.get(r)), render: (r: R) => cell(f.get(r)) })),
      rowKey: () => '', facets: list.facets, groupBys: [], searchFields: [],
    };
    void dataFile(kind, { title: def.scope.replace(/^./, (c) => c.toUpperCase()), entity, filters: list.s.filters, query: { q: list.q.trim() || undefined } });
  };
  const menu = (e: React.MouseEvent) => {
    const r = e.currentTarget.getBoundingClientRect();
    overlays.showMenu(r.left, r.bottom + 4, [
      { label: `Download ${list.rows.length.toLocaleString()} row${list.rows.length === 1 ? '' : 's'} (CSV)`, onSelect: () => exportRows('csv'), disabled: !list.rows.length },
      { label: `Download ${list.rows.length.toLocaleString()} row${list.rows.length === 1 ? '' : 's'} (Excel)`, onSelect: () => exportRows('xlsx'), disabled: !list.rows.length },
      { label: 'Copy link to this view', onSelect: () => { void navigator.clipboard?.writeText(window.location.href); } },
      { label: list.q.trim() ? `Search “${list.q.trim().slice(0, 30)}” in every module` : 'Search in every module', hint: 'Explore', disabled: !list.q.trim(), onSelect: () => { window.location.assign(searchEverywhereHref(list.q)); } },
      { separator: true },
      { label: 'Clear search and filters', onSelect: list.clear, disabled: !list.active },
    ], def.scope);
  };
  return (
    <div className={className} data-list={def.key} data-list-scope={def.scope} role="search" aria-label={`Search ${def.scope}`}>
      <SmartSearch facets={list.facets} searchFields={def.fields.map(({ key, label }) => ({ key, label }))} value={list.s} onChange={list.setS} slash={slash} placeholder={`Search ${def.scope}…`}>
        <span className="shrink-0 whitespace-nowrap text-[11.5px] tabular-nums text-[#64748B]" aria-live="polite" title={`${list.rows.length} of ${list.total} ${def.scope}`}
          data-list-count={list.rows.length} data-list-total={list.total}>
          <b className="font-semibold text-[#0F172A]">{list.rows.length.toLocaleString()}</b> of {list.total.toLocaleString()}
        </span>
        {children}
        {views && <SavedViews scope={views} current={list.s as unknown as Record<string, unknown>} onApply={(p) => list.setS({ q: String(p.q ?? ''), matchOn: Array.isArray(p.matchOn) ? (p.matchOn as string[]) : [], filters: (p.filters ?? {}) as Record<string, string> })} />}
        <button type="button" onClick={menu} aria-haspopup="menu" aria-label={`More actions for ${def.scope}`} title="Export, copy link, clear"
          className="grid h-[30px] w-[30px] shrink-0 cursor-pointer place-items-center rounded-[8px] border border-[#E2E5EC] bg-white text-[#64748B] hover:bg-[#F6F7FB] outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96]"><MoreHorizontal size={15} /></button>
      </SmartSearch>
    </div>
  );
}

/** Honest empty state for a filtered list. Renders nothing while rows are shown. */
export function ListEmpty<R>({ def, list }: { def: ListDef<R>; list: ListSearch<R> }) {
  if (list.rows.length || !list.total) return null;
  return (
    <div className="flex items-center justify-center gap-2 py-4 text-[12px] text-[#64748B]" data-list-empty={def.key}>
      No {def.scope} match.
      <button type="button" onClick={list.clear} className="cursor-pointer border-0 bg-transparent p-0 text-[12px] font-semibold text-[#005B96] hover:underline">Clear filters</button>
    </div>
  );
}

/** A sortable column header button (put it inside your own <th>). */
export function SortBtn<R>({ list, k, children }: { list: ListSearch<R>; k: string; children: ReactNode }) {
  const on = list.sort?.key === k;
  return (
    <button type="button" onClick={() => list.toggleSort(k)} aria-label={`Sort by ${typeof children === 'string' ? children : k}`}
      className="inline-flex cursor-pointer items-center gap-1 border-0 bg-transparent p-0 font-[inherit] uppercase tracking-[inherit] text-inherit hover:text-[#005B96] outline-none focus-visible:underline" style={{ fontSize: 'inherit', fontWeight: 'inherit' }}>
      {children}{on && (list.sort!.dir === 1 ? <ArrowUp size={11} aria-label="ascending" /> : <ArrowDown size={11} aria-label="descending" />)}
    </button>
  );
}
