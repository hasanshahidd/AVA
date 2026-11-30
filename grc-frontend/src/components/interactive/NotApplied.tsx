'use client';

/**
 * <NotApplied> — a filter that travelled to this page in the URL (?f.*) but that this page's entity
 * cannot apply is never dropped silently: it is listed as "Not applied here", removable like a chip.
 *
 *   <NotApplied entity="assets" filters={f.filters} onRemove={(k) => f.set(k, null)} />
 */
import { getEntity, type EntityKey } from '@/lib/interactive/entities';
import type { Filters } from '@/lib/interactive/filters';

const OWN = ['q', 'match', 'sort'];   // register plumbing every entity understands

export function notAppliedKeys(entity: EntityKey, filters: Filters): string[] {
  const known = new Set([...(getEntity(entity)?.facets ?? []).map((f) => f.key), ...OWN]);
  return Object.keys(filters).filter((k) => !known.has(k));
}

export function NotApplied({ entity, filters, onRemove }: { entity: EntityKey; filters: Filters; onRemove?: (key: string) => void }) {
  const keys = notAppliedKeys(entity, filters);
  if (!keys.length) return null;
  return (
    <span data-not-applied className="inline-flex flex-wrap items-center gap-1.5 text-[11.5px] text-[#92400E]" role="status">
      Not applied here:
      {keys.map((k) => (
        <span key={k} data-chip-not-applied={k} className="inline-flex items-center gap-1 rounded-full border border-dashed border-[#F59E0B] bg-[#FFFBEB] px-2 py-[1px]">
          {k.replace(/_/g, ' ')}: {filters[k]}
          {onRemove && <button type="button" onClick={() => onRemove(k)} aria-label={`Remove ${k}`} className="cursor-pointer border-0 bg-transparent p-0 text-[#92400E]">×</button>}
        </span>
      ))}
    </span>
  );
}
