'use client';

/**
 * Thin recharts click adapters — for pages that are NOT inside a CSS `zoom` wrapper (recharts text
 * blurs there: use the kit's HTML charts instead). Click drills, Ctrl/⌘/Shift+click cross-filters.
 *
 *   const rd = useRechartsDrill('findings', (d) => ({ severity: d.key }));   // datum -> filters (null = not clickable)
 *   <Bar dataKey="n" {...rd.bar} />                       // also <Pie {...rd.pie}>, and each <Cell> inherits it
 *   <Line dataKey="n" activeDot={rd.dot} />               // click a point
 *
 * recharts passes (payloadEntry, index, event) to Bar/Pie/Cell onClick and (event, { payload }) to an
 * activeDot onClick; both shapes are handled. Keyboard users need a table twin (TileMenu "View as table").
 */
import { useMemo } from 'react';
import { getEntity, multiKeysOf, type EntityKey } from './entities';
import { clean, merge, type Filters } from './filters';
import { useDrill } from './drill';
import { usePageFilters } from './pageFilters';

export function useRechartsDrill<D = any>(entity: EntityKey, toFilters: (datum: D) => Filters | null, title?: (datum: D) => string) {
  const drill = useDrill();
  const pf = usePageFilters();
  return useMemo(() => {
    const def = getEntity(entity);
    const act = (datum: D | undefined, e?: { ctrlKey?: boolean; metaKey?: boolean; shiftKey?: boolean }) => {
      const f = datum == null ? null : toFilters(datum);
      if (!f || !def?.implemented) return;
      if (e?.ctrlKey || e?.metaKey || e?.shiftKey) pf.toggle(clean(f), multiKeysOf(def));
      else drill.open({ entity, filters: merge(pf.filters, f), ...(title ? { title: title(datum as D) } : {}) });
    };
    const mark = { cursor: 'pointer', onClick: (entry: any, _i: number, e: any) => act((entry?.payload ?? entry) as D, e) };
    return { bar: mark, pie: mark, cell: mark, dot: { cursor: 'pointer', r: 5, onClick: (e: any, p: any) => act(p?.payload as D, e) }, act };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [entity, drill, pf]);
}
