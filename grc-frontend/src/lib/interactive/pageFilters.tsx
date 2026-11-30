'use client';

/**
 * Page cross-filter — the selection that filters every tile on the current page (`?pf.<key>=...`).
 *
 *   const pf = usePageFilters();
 *   pf.filters                              // { severity: 'critical', age: '8..30' }
 *   pf.toggle({ severity: 'critical' }, multiKeys)   // Ctrl/Shift+click (multiKeys = enum facet keys)
 *   pf.exclude('severity', 'info')          // "Exclude this"
 *   pf.remove('severity')   pf.clear()      pf.active
 *   pf.selection(datum, multiKeys)          // 'selected' | 'dimmed' | null  (highlighting)
 *
 * Tiles pass `pf.filters` to their queries. It is URL state, so it is per page by nature: another
 * route has another query string. Entity-agnostic: keys are facet keys of whatever the page shows.
 */
import { createContext, useContext, useEffect, useMemo, type ReactNode } from 'react';
import { exclude as excludeIn, selection as selectionIn, toggle as toggleIn, type Filters } from './filters';
import { useUrlFilters } from './useUrlFilters';

export const PAGE_NS = 'pf';

type PageFilterApi = {
  filters: Filters; active: boolean;
  toggle: (datum: Filters, multiKeys?: string[]) => void;
  exclude: (key: string, value: string, isBool?: boolean) => void;
  remove: (key: string) => void; clear: () => void;
  /** replace one key's value (a chip edited in the "+ Filter" picker); null removes it */
  set: (key: string, value: string | null) => void;
  selection: (datum: Filters, multiKeys?: string[]) => 'selected' | 'dimmed' | null;
};
const Ctx = createContext<PageFilterApi | null>(null);

export function PageFilterProvider({ children }: { children: ReactNode }) {
  const url = useUrlFilters(PAGE_NS);
  const api = useMemo<PageFilterApi>(() => ({
    filters: url.filters, active: url.active,
    toggle: (datum, multiKeys = []) => url.replaceAll(toggleIn(url.filters, datum, multiKeys)),
    exclude: (key, value, isBool = false) => url.replaceAll(excludeIn(url.filters, key, value, isBool)),
    remove: (key) => url.set(key, null),
    set: (key, value) => url.set(key, value),
    clear: () => url.clear(),
    selection: (datum, multiKeys = []) => selectionIn(url.filters, datum, multiKeys),
  }), [url]);
  return <Ctx.Provider value={api}>{children}</Ctx.Provider>;
}

export function usePageFilters(): PageFilterApi {
  const v = useContext(Ctx);
  if (!v) throw new Error('usePageFilters must be used inside <InteractiveRoot> (mounted in the dashboard layout).');
  return v;
}

/* A page whose figures drill with scope 'none' (each names its own basis) can still take Ctrl+click as a page
   filter for ONE entity: it registers that entity here while mounted, and <Drill> toggles the datum into the
   page filter for drills of that entity (the page shows the chip and honours it in its drawers). */
let pageEntity: string | null = null;
export function usePageEntity(entity: string) {
  useEffect(() => { pageEntity = entity; return () => { if (pageEntity === entity) pageEntity = null; }; }, [entity]);
}
export const currentPageEntity = () => pageEntity;
