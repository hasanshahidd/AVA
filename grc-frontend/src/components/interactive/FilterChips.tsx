'use client';

/**
 * <FilterChips> — the active filters as removable chips with "Clear all".
 *
 *   <FilterChips entity="findings" />                       // the page cross-filter (usePageFilters)
 *   <FilterChips entity="findings" filters={f.filters} onRemove={(k) => f.set(k, null)} onClear={f.clear} />   // any other filter set
 *
 * Renders nothing when no filter is active. `entity` only supplies the wording of keys and values.
 * `floating`: a pill that sticks to the top of the scrolling area and takes NO layout height, so the
 * tile that was just Ctrl+clicked does not jump from under the cursor. Put it in a plain block wrapper
 * right before the content it filters (as a direct grid/flex child it would still cost one gap); it stays
 * stuck to the top for as long as that wrapper is on screen.
 */
import { X } from 'lucide-react';
import { useState, type ReactNode } from 'react';
import { FacetPicker, type FacetCounter } from './FacetPicker';
import { chipsFor, getEntity, type EntityKey } from '@/lib/interactive/entities';
import type { Filters } from '@/lib/interactive/filters';
import { usePageFilters } from '@/lib/interactive/pageFilters';

export function FilterChips({ entity, filters, onRemove, onClear, onSet, label = 'Filtered by', floating, className = '', children }: {
  entity?: EntityKey; filters?: Filters; onRemove?: (key: string) => void; onClear?: () => void;
  /** edit a chip's value (defaults to the page cross-filter when `filters` is not passed) */
  onSet?: (key: string, value: string | null) => void;
  label?: string; floating?: boolean; className?: string; children?: ReactNode;
}) {
  const pf = usePageFilters();
  const [editing, setEditing] = useState<string | null>(null);
  const f = filters ?? pf.filters;
  const def = entity ? getEntity(entity) : undefined;
  const chips = chipsFor(def, f);
  if (!chips.length) return null;
  const remove = onRemove ?? pf.remove, clear = onClear ?? pf.clear;
  const set = onSet ?? (filters ? undefined : pf.set);
  // editing a chip offers the same value picker as "+ Filter" (values with counts, names not ids)
  const counter: FacetCounter | undefined = def ? { id: `${def.key}|chip`, groupable: def.groupBys.map((g) => g.key), values: def.groups ? (k, x) => def.groups!(x, k) : undefined, total: async (x) => (await def.fetch(x, { skip: 0, limit: 1 })).total } : undefined;
  const bar = (extra: string) => (
    <div className={`flex flex-wrap items-center gap-1.5 text-[12px] ${extra}`} role="group" aria-label="Active filters" data-filter-chips>
      <span className="text-[11.5px] font-medium text-[#64748B]">{label}</span>
      {chips.map((c) => (
        <span key={c.key} data-chip={c.key} className="inline-flex max-w-full items-center gap-1 rounded-full border border-[#C9DCEA] bg-[#EFF5FA] py-[2px] pl-2.5 pr-1 text-[11.5px] font-medium text-[#014A81]">
          {set && def?.facets.some((x) => x.key === c.key)
            ? <span className="relative min-w-0"><button type="button" title={`Change ${c.text}`} onClick={() => setEditing(editing === c.key ? null : c.key)} data-chip-edit={c.key}
                className="max-w-full cursor-pointer truncate border-0 bg-transparent p-0 text-left font-[inherit] text-inherit hover:underline">{c.text}</button>
                {editing === c.key && <FacetPicker facets={def.facets.filter((x) => x.key === c.key)} filters={f} counter={counter} onClose={() => setEditing(null)} onSet={(k, v) => set(k, v)} />}</span>
            : <span className="truncate">{c.text}</span>}
          <button type="button" aria-label={`Remove filter ${c.text}`} onClick={() => remove(c.key)}
            className="grid h-4 w-4 cursor-pointer place-items-center rounded-full border-0 bg-transparent text-[#014A81] hover:bg-[#D5E4F0] outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96]"><X size={11} /></button>
        </span>
      ))}
      <button type="button" onClick={clear} data-chips-clear
        className="cursor-pointer rounded border-0 bg-transparent px-1 text-[11.5px] font-medium text-[#64748B] underline-offset-2 hover:text-[#0F172A] hover:underline outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96]">Clear all</button>
      {children}
    </div>
  );
  if (!floating) return bar(className);
  return (
    <div className={`pointer-events-none sticky top-2 z-[30] h-0 ${className}`}>
      {bar('pointer-events-auto absolute left-1/2 top-[-19px] w-max max-w-[92%] -translate-x-1/2 rounded-full border border-[#C9DCEA] bg-white py-1 pl-3.5 pr-2.5 shadow-[0_6px_18px_-6px_rgba(15,23,42,.28)]')}
    </div>
  );
}
