'use client';

/**
 * useUrlFilters(ns) — filter state that lives in the query string, namespaced so several users
 * coexist on one page:  ?pf.severity=critical,high&pf.age=8..30&f.kev=1
 *
 *   const f = useUrlFilters('f');
 *   f.filters                       // { severity: 'critical,high', age: '8..30' }  (URL-shaped strings)
 *   f.list('severity')              // ['critical', 'high']     f.range('age') // { min: 8, max: 30 }
 *   f.bool('kev')                   // true | false | null      f.text('q')    // '' when unset
 *   f.set('severity', 'high')       // pushState  -> browser Back undoes it (clicks)
 *   f.set('q', text, 'replace')     // replaceState -> no history entry (typing)
 *   f.patch({ a: '1', b: null })    f.replaceAll({...})    f.clear()
 *
 * Reads through Next's useSearchParams (it follows native pushState/replaceState since Next 14.1),
 * writes with the History API: no navigation, no scroll jump, no refetch of the route.
 */
import { useCallback, useMemo } from 'react';
import { useSearchParams } from 'next/navigation';
import { clean, dec, qs, readNs, writeNs, type Filters } from './filters';

export type HistoryMode = 'push' | 'replace';

/** Rewrite the current query string in place. `edit` mutates the params it is given. */
export function updateUrl(edit: (params: URLSearchParams) => void, mode: HistoryMode = 'push') {
  if (typeof window === 'undefined') return;
  const params = new URLSearchParams(window.location.search);
  edit(params);
  const url = `${window.location.pathname}${qs(params)}${window.location.hash}`;
  if (url === `${window.location.pathname}${window.location.search}${window.location.hash}`) return;
  if (mode === 'push') window.history.pushState(null, '', url);
  else window.history.replaceState(null, '', url);
}

export function useUrlFilters(ns: string) {
  const sp = useSearchParams();
  const key = sp?.toString() ?? '';
  const filters = useMemo(() => readNs(new URLSearchParams(key), ns), [key, ns]);

  const replaceAll = useCallback((next: Filters, mode: HistoryMode = 'push') => updateUrl((p) => { writeNs(p, ns, next); }, mode), [ns]);
  const patch = useCallback((changes: Record<string, string | null | undefined>, mode: HistoryMode = 'push') =>
    updateUrl((p) => {
      const cur: Record<string, string | null | undefined> = { ...readNs(p, ns), ...changes };
      writeNs(p, ns, clean(Object.fromEntries(Object.entries(cur).filter(([, v]) => v != null)) as Filters));
    }, mode), [ns]);
  const set = useCallback((k: string, v: string | null | undefined, mode: HistoryMode = 'push') => patch({ [k]: v }, mode), [patch]);
  const clear = useCallback((mode: HistoryMode = 'push') => replaceAll({}, mode), [replaceAll]);

  return useMemo(() => ({
    filters, set, patch, replaceAll, clear,
    active: Object.keys(filters).length > 0,
    list: (k: string) => dec.list(filters[k]),
    range: (k: string) => dec.range(filters[k]),
    bool: (k: string) => dec.bool(filters[k]),
    text: (k: string) => filters[k] ?? '',
  }), [filters, set, patch, replaceAll, clear]);
}
export type UrlFilters = ReturnType<typeof useUrlFilters>;
