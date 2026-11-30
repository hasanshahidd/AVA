'use client';

/**
 * useLocalSearch — a sub-module search bar for a list the page already holds in memory: one <SmartSearch>
 * (search, "Match on", facets) bound to the URL (`?f.*` by default), the filtered rows, and a count.
 *
 *   const runs = useLocalSearch(allRuns, { noun: 'runs', placeholder: 'Search runs…', fields: […], text: (r, f) => … });
 *   {runs.bar}  …  {runs.shown.map(…)}
 *
 * Enum facets without `options` get their options from the rows, so the filter menu only offers real values.
 */
import { useMemo, type ReactNode } from 'react';
import type { EntityKey, Facet } from '@/lib/interactive/entities';
import type { Filters } from '@/lib/interactive/filters';
import { Drill } from './Drill';
import { SmartSearch, applySmartSearch, localCounter, useUrlSmartSearch } from './SmartSearch';

export function useLocalSearch<Row>(rows: Row[], cfg: {
  noun: string; placeholder: string; ns?: string;
  fields: { key: string; label: string }[];
  text: (row: Row, field: string) => unknown;
  facets?: Facet[];
  value?: (row: Row, facetKey: string) => unknown;
  children?: ReactNode;
  /** the same records as an entity: the count opens them in the drawer (when no search or filter narrows the list) */
  drill?: { entity: EntityKey; filters: Filters };
}) {
  const [s, setS] = useUrlSmartSearch(cfg.ns ?? 'f');
  const value = cfg.value ?? cfg.text;
  const facets = useMemo<Facet[]>(() => (cfg.facets ?? []).map((f) => (f.type !== 'enum' || f.options ? f : {
    ...f, options: Array.from(new Set(rows.map((r) => String(value(r, f.key) ?? '')).filter(Boolean))).sort().map((v) => ({ value: v.toLowerCase(), label: v })),
  })), [rows, cfg.facets]);   // eslint-disable-line react-hooks/exhaustive-deps
  const shown = useMemo(() => applySmartSearch(rows, s, facets, { fields: cfg.fields.map((f) => f.key), text: cfg.text, value }), [rows, s, facets]);   // eslint-disable-line react-hooks/exhaustive-deps
  const active = !!s.q || Object.keys(s.filters).length > 0;
  const clear = () => setS({ q: '', matchOn: [], filters: {} });
  const bar = (
    <SmartSearch facets={facets} searchFields={cfg.fields} value={s} onChange={setS} placeholder={cfg.placeholder}
      counter={localCounter(cfg.noun, rows, s, facets, { fields: cfg.fields.map((f) => f.key), text: cfg.text, value })}>
      <span className="whitespace-nowrap text-xs text-slate-500"><b className="text-slate-900" data-register-total={shown.length}>{cfg.drill ? <Drill entity={cfg.drill.entity} scope="none" filters={cfg.drill.filters} count={shown.length} disabled={active} label={cfg.noun.replace(/^./, (c) => c.toUpperCase())} variant="text" as="span">{shown.length}</Drill> : shown.length}</b>{active ? ` of ${rows.length}` : ''} {cfg.noun}</span>
      {cfg.children}
    </SmartSearch>
  );
  /** A "nothing matches" line with Clear filters, for the list's empty state while a search is active. */
  const none = active && rows.length > 0 && shown.length === 0 ? (
    <div className="px-4 py-6 text-center text-xs text-slate-500" data-register-state="empty">
      No {cfg.noun} match. <button type="button" className="font-semibold text-[#005B96] underline" onClick={clear}>Clear filters</button>
    </div>
  ) : null;
  return { shown, bar, none, active, clear, q: s.q, filters: s.filters, set: setS, state: s };
}
