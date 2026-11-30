'use client';

/**
 * <EntityRegister> — a full register for any registered entity, built from the entity contract alone:
 * SmartSearch (search + "Match on" + facets) bound to the URL (`?f.*`), removable chips, sortable columns,
 * a total (`data-register-total`), and rows that drill deeper (`rowDrill`) or open the record (`rowHref`).
 * It is what "Open in register" lands on for entities that had no list page of their own.
 *
 * A URL filter the entity has no facet for is listed as "not applied here" rather than dropped silently.
 */
import { useMemo, useState, type ReactNode } from 'react';
import { useRouter } from 'next/navigation';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { ArrowDown, ArrowUp } from 'lucide-react';
import { getEntity, type EntityKey } from '@/lib/interactive/entities';
import { without, type Filters } from '@/lib/interactive/filters';
import { useDrill } from '@/lib/interactive/drill';
import { Drill } from './Drill';
import { openHref, wantsNewTab } from '@/lib/interactive/nav';
import { SmartSearch, useUrlSmartSearch } from './SmartSearch';
import { TileMenu } from './TileMenu';

const PAGE = 200;

export function EntityRegister({ entity: key, ns = 'f', fixed, placeholder, children, emptyHint }: {
  entity: EntityKey; ns?: string;
  /** Filters this register always applies (not shown as chips), e.g. { run: '9' } on a run page. */
  fixed?: Filters;
  placeholder?: string; emptyHint?: string;
  /** Extra controls on the right of the search bar. */
  children?: ReactNode;
}) {
  const entity = getEntity(key)!;
  const router = useRouter();
  const drill = useDrill();
  const [s, setS] = useUrlSmartSearch(ns);
  const [sort, setSort] = useState(entity.defaultSort ?? '');
  const [limit, setLimit] = useState(PAGE);
  const known = useMemo(() => new Set(entity.facets.map((f) => f.key)), [entity]);
  const unknown = Object.keys(s.filters).filter((k) => !known.has(k));
  const filters = useMemo(() => ({ ...without(s.filters, unknown), ...(fixed ?? {}) }), [s.filters, fixed, unknown.join(',')]);   // eslint-disable-line react-hooks/exhaustive-deps
  const q = useQuery({
    queryKey: ['idash', 'register', key, filters, s.q, s.matchOn, sort, limit],
    queryFn: () => entity.fetch(filters, { skip: 0, limit, sort, q: s.q, matchOn: s.matchOn }),
    placeholderData: keepPreviousData,
  });
  const rows = q.data?.rows ?? [], total = q.data?.total ?? 0;
  const openRow = (r: unknown, e?: React.MouseEvent | React.KeyboardEvent) => {
    const href = entity.rowHref?.(r);
    if (href && wantsNewTab(e)) return openHref(href, e);   // Ctrl / middle click: the record in a new tab, origin kept
    const deeper = entity.rowDrill?.(r);
    if (deeper) return drill.open(deeper);
    if (href) router.push(href);
  };
  const active = !!s.q || Object.keys(s.filters).length > 0;

  return (
    <div className="flex h-full min-h-0 flex-col gap-2" data-entity-register={key} data-tile>
      <SmartSearch entity={key} value={s} onChange={setS} placeholder={placeholder ?? `Search ${entity.plural}…`}>
        <span className="whitespace-nowrap text-[12px] text-[#64748B]" aria-live="polite">
          {/* the total opens the same records in the drawer (with a search typed it stays a counter: the drawer has no text) */}
          <b className="font-semibold tabular-nums text-[#0F172A]" data-register-total={q.isFetching ? undefined : total}>{q.isLoading ? '…' : <Drill entity={key} scope="none" filters={filters} count={total} disabled={!!s.q} label={entity.plural.replace(/^./, (c) => c.toUpperCase())} variant="text" as="span">{total.toLocaleString()}</Drill>}</b> {total === 1 ? entity.label : entity.plural}
        </span>
        <TileMenu entity={key} filters={filters} title={entity.plural.replace(/^./, (c) => c.toUpperCase())} />
        {children}
      </SmartSearch>
      {unknown.length > 0 && (
        <div className="rounded-[8px] border border-[#FDE68A] bg-[#FFFBEB] px-3 py-1.5 text-[11.5px] text-[#92400E]" data-not-applied>
          Not applied here: {unknown.map((k) => `${k} = ${s.filters[k]}`).join(' · ')} ({entity.plural} have no such field).
          <button type="button" className="ml-2 font-semibold underline" onClick={() => setS({ ...s, filters: without(s.filters, unknown) })}>Remove</button>
        </div>
      )}
      <div className="min-h-0 flex-1 overflow-auto rounded-[10px] border border-[#E2E5EC] bg-white">
        {q.isError ? (
          <div className="p-8 text-center text-[12.5px] text-[#B91C1C]" data-register-state="error">
            Could not load {entity.plural}. <button type="button" className="font-semibold underline" onClick={() => q.refetch()}>Retry</button>
          </div>
        ) : q.isLoading ? (
          <div className="space-y-2 p-4" data-register-state="loading">{[0, 1, 2, 3, 4].map((i) => <div key={i} className="h-7 animate-pulse rounded bg-[#F1F3F7]" />)}</div>
        ) : rows.length === 0 ? (
          <div className="p-8 text-center text-[12.5px] text-[#64748B]" data-register-state="empty">
            {active ? `No ${entity.plural} match.` : (emptyHint ?? `No ${entity.plural} yet.`)}
            {active && <button type="button" className="ml-2 font-semibold text-[#005B96] underline" onClick={() => setS({ q: '', matchOn: [], filters: {} })}>Clear filters</button>}
          </div>
        ) : (
          <table className="w-full table-fixed border-collapse text-[12px]">
            <thead className="sticky top-0 z-10 bg-[#F8FAFC]">
              <tr>
                {entity.columns.map((c) => {
                  const on = sort.replace(/^-/, '') === c.sort, desc = sort.startsWith('-');
                  return (
                    <th key={c.key} style={{ width: c.width }} className={`border-b border-[#E2E5EC] px-3 py-2 text-[10.5px] font-semibold uppercase tracking-wide text-[#475569] ${c.align === 'right' ? 'text-right' : 'text-left'}`}
                      aria-sort={on ? (desc ? 'descending' : 'ascending') : undefined}>
                      {c.sort ? (
                        <button type="button" className="inline-flex items-center gap-1 uppercase hover:text-[#005B96]" onClick={() => setSort(on && desc ? c.sort! : `-${c.sort}`)} title={`Sort by ${c.label}`}>
                          {c.label}{on ? (desc ? <ArrowDown size={11} /> : <ArrowUp size={11} />) : null}
                        </button>
                      ) : c.label}
                    </th>
                  );
                })}
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={entity.rowKey(r)} role="button" tabIndex={0} data-register-row onClick={(e) => { if ((e.target as Element).closest('a[href]')) return; openRow(r, e); }} onAuxClick={(e) => { if (e.button === 1 && !(e.target as Element).closest('a[href]')) openRow(r, e); }}
                  onKeyDown={(e) => { if (e.target === e.currentTarget && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); openRow(r, e); } }}
                  aria-label={`${entity.columns[0].text(r)}. Press Enter to ${entity.rowDrill?.(r) ? 'drill deeper' : 'open'}.`}
                  className="cursor-pointer border-b border-[#F1F3F7] outline-none hover:bg-[#F7FAFC] focus-visible:bg-[#EAF2F8]">
                  {entity.columns.map((c) => <td key={c.key} className={`overflow-hidden px-3 py-1.5 align-middle ${c.align === 'right' ? 'text-right' : ''}`}>{c.render(r, { q: s.q })}</td>)}
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {rows.length < total && (
          <div className="p-2 text-center"><button type="button" className="text-[12px] font-semibold text-[#005B96] hover:underline" onClick={() => setLimit(limit + PAGE)}>Show more ({rows.length.toLocaleString()} of {total.toLocaleString()})</button></div>
        )}
      </div>
    </div>
  );
}
