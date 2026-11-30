/** Human wording for filters, shared by chips, drawer titles, tooltips and menus. Pure. */
import { dec, type Filters } from '../filters';
import { nameOf } from '../names';
import type { EntityDef, Facet } from './types';

const rangeText = (v: string, unit?: string) => {
  const r = dec.range(v);
  if (!r) return v;
  const u = unit ? ` ${unit}` : '';
  if (r.min != null && r.max != null) return `${r.min}–${r.max}${u}`;
  if (r.min != null) return `≥ ${r.min}${u}`;
  if (r.max != null) return `≤ ${r.max}${u}`;
  return 'any';
};

/** One facet value in words: "Critical", "8–30 days", "Internet-facing", "not Info". */
export function valueLabel(facet: Facet | undefined, value: string): string {
  if (!facet) return value;
  const opt = (v: string) => facet.options?.find((o) => o.value === v)?.label ?? v;
  if (facet.type === 'bool') return dec.bool(value) ? (facet.trueLabel ?? facet.label) : (facet.falseLabel ?? `Not ${facet.label.toLowerCase()}`);
  if (facet.type === 'range') return facet.options?.find((o) => o.value === value)?.label ?? rangeText(value, facet.unit);
  if (facet.type === 'date') {   // 'YYYY-MM-DD' or 'from..to' -> "29 Aug – 27 Nov 2026"
    const d = (s: string) => { const [y, m, dd] = s.slice(0, 10).split('-').map(Number); return new Date(y, (m || 1) - 1, dd || 1); };
    const [a, b] = value.includes('..') ? value.split('..') : [value, value];
    const fmt = (s: string, year: boolean) => d(s).toLocaleDateString(undefined, { day: 'numeric', month: 'short', ...(year ? { year: 'numeric' } : {}) });
    if (!a && !b) return 'any date';
    if (!a) return `until ${fmt(b, true)}`;
    if (!b) return `since ${fmt(a, true)}`;
    return a.slice(0, 10) === b.slice(0, 10) ? fmt(a, true) : `${fmt(a, a.slice(0, 4) !== b.slice(0, 4))} – ${fmt(b, true)}`;
  }
  if (facet.type === 'enum') {
    const inc = dec.include(value).map(opt), exc = dec.exclude(value).map(opt);
    return [inc.join(' or '), exc.length ? `not ${exc.join(', ')}` : ''].filter(Boolean).join(' · ');
  }
  if (facet.key === 'ids') return `${value.split(',').length} selected`;
  // id-valued text facets read as names once known (names.ts); several picked values read "a or b"
  const sep = facet.sep ?? ',';
  return !facet.free && value.includes(sep) ? value.split(sep).map((v) => nameOf(facet.key, v.trim())).join(' or ') : nameOf(facet.key, value);
}

export type Chip = { key: string; label: string; value: string; text: string };
/** Chips for a filter set, in facet order; unknown keys last (shown raw so nothing is ever hidden). */
const INTERNAL = new Set(['raw']);   // plumbing keys (lib/interactive/api.ts ignores `raw` too), never a human filter
const LIST_MAX = 5;                   // more picked values than this read as a count: "26 findings", not 26 ids
export function chipsFor(entity: (Pick<EntityDef, 'facets'> & { plural?: string }) | undefined, filters: Filters): Chip[] {
  const facets = entity?.facets ?? [];
  const order = (k: string) => { const i = facets.findIndex((f) => f.key === k); return i === -1 ? 999 : i; };
  return Object.keys(filters).filter((k) => !INTERNAL.has(k) && !facets.find((f) => f.key === k)?.hidden).sort((a, b) => order(a) - order(b)).map((key) => {
    const facet = facets.find((f) => f.key === key);
    const picked = dec.include(filters[key]);
    if (picked.length > LIST_MAX && !dec.exclude(filters[key]).length && (facet?.type === 'enum' || ['id', 'ids', 'finding'].includes(key))) {
      const label = facet?.label ?? key;
      const text = ['id', 'ids', 'finding'].includes(key) && entity?.plural ? `${picked.length} ${entity.plural}` : `${label}: ${picked.length} selected`;
      return { key, label, value: `${picked.length} selected`, text };
    }
    const value = valueLabel(facet, filters[key]);
    const label = facet?.label ?? ({ q: 'Search', match: 'Match on', sort: 'Sort' } as Record<string, string>)[key] ?? key;
    return { key, label, value, text: facet?.type === 'bool' ? value : `${label}: ${value}` };
  });
}

/** Drawer / menu title for a target. Entity's own wording first, else "Findings · Severity: Critical". */
export function titleFor(entity: EntityDef | undefined, filters: Filters): string {
  if (!entity) return 'Records';
  if (entity.title) return entity.title(filters);
  const chips = chipsFor(entity, filters).map((c) => c.text);
  const name = entity.plural.charAt(0).toUpperCase() + entity.plural.slice(1);
  return chips.length ? `${name} · ${chips.join(' · ')}` : `All ${entity.plural}`;
}

/** The enum facets of an entity — the keys that multi-select on Ctrl+click. */
export const multiKeysOf = (entity?: Pick<EntityDef, 'facets'>) => (entity?.facets ?? []).filter((f) => f.type === 'enum').map((f) => f.key);

/** Build a register URL: path + `f.<key>` filters (+ `f.q`, `f.sort`) + fixed extras such as { pane: 'reg' }. */
export function registerUrl(path: string, filters: Filters, opts: { q?: string; sort?: string } = {}, extra: Record<string, string> = {}): string {
  const p = new URLSearchParams(extra);
  const all: Filters = { ...filters, ...(opts.q ? { q: opts.q } : {}), ...(opts.sort ? { sort: opts.sort } : {}) };
  for (const k of Object.keys(all).sort()) if (all[k] !== '' && all[k] != null) p.set(`f.${k}`, all[k]);
  const s = p.toString().replace(/%2C/g, ',').replace(/%21/g, '!');
  return s ? `${path}?${s}` : path;
}
