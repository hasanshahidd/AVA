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
import { createContext, useContext, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { ArrowDown, ArrowUp, MoreHorizontal, Search } from 'lucide-react';
import { SmartSearch, applySmartSearch, localCounter, useUrlSmartSearch, EMPTY_SEARCH, type SmartSearchState } from '@/components/interactive/SmartSearch';
import { useOverlays } from '@/components/interactive/overlays';
import { SavedViews } from '@/components/interactive/SavedViews';
import type { EntityDef, Facet } from './entities/types';
import { dataFile } from './export/actions';
import { searchEverywhere, searchEverywhereHref } from './specLinks';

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

/**
 * THE one export function of the in-page search bars (CSV for now). Every "Export" in the list bars, the
 * rule library and the pages built on them calls this, so the merge can point it at the kit's
 * download/print (agent F) by changing this body only.
 */
export function exportRows(title: string, columns: string[], rows: string[][], kind: 'csv' | 'xlsx' = 'csv', context: { filters?: Record<string, string>; facets?: Facet[]; q?: string } = {}): void {
  // The kit's data-file path (KIT.md section 10): header block (title, page, filters, search, total, generated), progress
  // toast, CSV or Excel. The rows are handed over as a small in-memory entity, so the row count is exactly `rows.length`.
  const entity: EntityDef<string[]> = {
    key: 'packages', label: 'row', plural: 'rows', implemented: true, registerPath: '', toRegisterUrl: () => '',
    fetch: async (_f, o) => ({ rows: rows.slice(o.skip, o.skip + o.limit), total: rows.length }),
    columns: columns.map((label, i) => ({ key: `c${i}`, label, text: (r: string[]) => r[i] ?? '', render: (r: string[]) => r[i] ?? '' })),
    rowKey: () => '', facets: context.facets ?? [], groupBys: [], searchFields: [],
  };
  void dataFile(kind, { title: title.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase()), entity, filters: context.filters ?? {}, query: { q: context.q || undefined } });
}

/** A card's header slot. Inside it a list's bar folds to a search icon until it is opened or filtered, so small
 *  telemetry cards stay clean (owner, 7 Dec 2026). Pages without a CardSlot keep the bar always open. */
export const CardSlot = createContext<HTMLElement | null>(null);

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
    s, setS, rows, all, total: all.length, facets, active, box, sort, setSort,
    q: s.q,
    clear: () => setS(EMPTY_SEARCH),
    /** one-click filter from a summary count: toggles `key = value` */
    toggle: (key: string, value: string) => setS({ ...s, filters: s.filters[key] === value ? Object.fromEntries(Object.entries(s.filters).filter(([k]) => k !== key)) : { ...s.filters, [key]: value } }),
    toggleSort: (key: string) => setSort((cur) => (cur?.key !== key ? { key, dir: 1 } : cur.dir === 1 ? { key, dir: -1 } : null)),
  };
}
export type ListSearch<R = any> = ReturnType<typeof useListSearch<R>>;

/** The bar: search, Match on, Filter, the "N of M" count and a "⋯" menu (export the filtered rows, copy link, clear). */
export function ListBar<R>({ def, list, className = '', slash = false, views, sortMenu = false, children }: { def: ListDef<R>; list: ListSearch<R>; className?: string; slash?: boolean; /** lists that are not a table (cards, chips): a "Sort" button listing the fields */ sortMenu?: boolean; /** saved-views scope: lets the user save this search + filters by name */ views?: string; children?: ReactNode }) {
  const overlays = useOverlays();
  const slot = useContext(CardSlot);
  const [open, setOpen] = useState(false);
  if (slot && !open && !list.active && !list.sort) {
    return createPortal(
      <button type="button" onClick={() => setOpen(true)} data-list-open={def.key} aria-label={`Search ${def.scope}`} title={`Search, filter, sort or export ${def.scope}`}
        className="grid h-[22px] w-[22px] shrink-0 cursor-pointer place-items-center rounded-[6px] border-0 bg-transparent text-[#8a95a1] hover:bg-[#F3F7FA] hover:text-[#005B96] outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96]"><Search size={13} /></button>,
      slot);
  }
  // one export behaviour in the whole product: the rows on screen through the kit (exportRows -> agent F's data file)
  const exportList = (kind: 'csv' | 'xlsx') => exportRows(def.scope, def.fields.map((f) => f.label), list.rows.map((r) => def.fields.map((f) => cell(f.get(r)))), kind, { filters: list.s.filters, facets: list.facets, q: list.q.trim() });
  const menu = (e: React.MouseEvent) => {
    const r = e.currentTarget.getBoundingClientRect();
    overlays.showMenu(r.left, r.bottom + 4, [
      { label: `Download ${list.rows.length.toLocaleString()} row${list.rows.length === 1 ? '' : 's'} (CSV)`, onSelect: () => exportList('csv'), disabled: !list.rows.length },
      { label: `Download ${list.rows.length.toLocaleString()} row${list.rows.length === 1 ? '' : 's'} (Excel)`, onSelect: () => exportList('xlsx'), disabled: !list.rows.length },
      { label: 'Copy link to this view', onSelect: () => { void navigator.clipboard?.writeText(window.location.href); } },
      { label: list.q.trim() ? `Open “${list.q.trim().slice(0, 30)}” in Search results (assets matching the text)` : 'Open the search text in Search results', hint: 'Search results', disabled: !list.q.trim(), onSelect: () => { window.location.assign(searchEverywhereHref(list.q)); } },
      { label: list.q.trim() ? `Search “${list.q.trim().slice(0, 30)}” in every module` : 'Search the text in every module', hint: 'Ctrl+K', disabled: !list.q.trim(), onSelect: () => searchEverywhere(list.q) },
      { separator: true },
      { label: 'Clear search and filters', onSelect: list.clear, disabled: !list.active },
    ], def.scope);
  };
  return (
    <div className={className} data-list={def.key} data-list-scope={def.scope} role="search" aria-label={`Search ${def.scope}`}>
      <SmartSearch facets={list.facets} searchFields={def.fields.map(({ key, label }) => ({ key, label }))} value={list.s} onChange={list.setS} slash={slash}
        counter={localCounter(def.key, list.all, list.s, def.facets ?? [], { fields: def.fields.map((f) => f.key), text: (r, k) => cell(def.fields.find((f) => f.key === k)?.get(r)), value: (r, k) => def.facets?.find((f) => f.key === k)?.get(r) })} placeholder={`Search ${def.scope}…`}>
        <span className="shrink-0 whitespace-nowrap text-[11.5px] tabular-nums text-[#64748B]" aria-live="polite" title={`${list.rows.length} of ${list.total} ${def.scope}`}
          data-list-count={list.rows.length} data-list-total={list.total}>
          <b className="font-semibold text-[#0F172A]">{list.rows.length.toLocaleString()}</b> of {list.total.toLocaleString()}
        </span>
        {sortMenu && (
          <button type="button" data-list-sort aria-haspopup="menu" title="Sort this list" onClick={(e) => {
            const r = e.currentTarget.getBoundingClientRect();
            overlays.showMenu(r.left, r.bottom + 4, [
              { label: 'Original order', checked: !list.sort, onSelect: () => list.setSort(null) },
              { separator: true },
              ...def.fields.flatMap((f) => [
                { label: `${f.label} (A to Z, low to high)`, checked: list.sort?.key === f.key && list.sort.dir === 1, onSelect: () => list.setSort({ key: f.key, dir: 1 }) },
                { label: `${f.label} (Z to A, high to low)`, checked: list.sort?.key === f.key && list.sort.dir === -1, onSelect: () => list.setSort({ key: f.key, dir: -1 }) },
              ]),
            ], 'Sort');
          }} className="inline-flex h-[30px] shrink-0 cursor-pointer items-center gap-1 rounded-[8px] border border-[#E2E5EC] bg-white px-2 text-[12px] font-medium text-[#334155] hover:bg-[#F6F7FB] outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96]">
            {list.sort ? (list.sort.dir === 1 ? <ArrowUp size={12} /> : <ArrowDown size={12} />) : null}Sort{list.sort ? `: ${def.fields.find((f) => f.key === list.sort!.key)?.label ?? ''}` : ''}
          </button>
        )}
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
  const inCard = !!useContext(CardSlot);
  if (!list.total) return inCard ? null :  <p className="m-0 py-1 text-[11px] text-[#94A3B8]" data-list-hint={def.key}>Nothing to search yet: once there are {def.scope}, a search with filters appears here.</p>;
  if (list.rows.length) return null;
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
