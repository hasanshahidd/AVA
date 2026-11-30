'use client';

/**
 * The Filters of global search, Explore and the module search bars, in plain language.
 *
 *   <FilterButton open n onClick />                      the "Filters" button (with the number of active filters)
 *   <FilterChips cat picks onChange />                   what is picked, as removable chips
 *   <FiltersPanel cat picks onChange />                  "What to search" + every filter with its values and counts
 *
 * Everything offered comes from GET /search/filters: the caller's own record types and the values present in
 * the tenant's data, each with the number of records carrying it. A filter that cannot apply to the picked
 * record types is listed at the bottom with the reason. lib/interactive/searchFilters.ts turns the picks into a query.
 */
import { useQuery } from '@tanstack/react-query';
import { Check, SlidersHorizontal, X } from 'lucide-react';
import { searchFilters } from '@/lib/interactive/search-api';
import { DAY_PRESETS, applies, days, valueWords, type FilterCatalogue, type FilterDef, type Picks } from '@/lib/interactive/searchFilters';

export const useFilterCatalogue = () => useQuery({ queryKey: ['idash', 'search-filters'], queryFn: searchFilters, staleTime: 60_000 });

const PILLS = 7;         // values shown as buttons; the rest sit in a "More" list
const pill = (on: boolean) => `inline-flex h-[24px] max-w-[220px] cursor-pointer items-center gap-1 rounded-full border px-2 text-[11.5px] outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#005B96] ${on ? 'border-[#005B96] bg-[#005B96] font-semibold text-white' : 'border-[#E2E5EC] bg-white text-[#334155] hover:border-[#005B96] hover:bg-[#EFF5FA]'}`;
const head = 'm-0 pb-1 text-[10.5px] font-semibold uppercase tracking-[.05em] text-[#64748B]';
const names = (cat: FilterCatalogue, keys: string[]) => keys.map((k) => cat.types.find((t) => t.key === k)?.name ?? k).join(', ');
const same = (a: string, b: string) => a.toLowerCase() === b.toLowerCase();

export function FilterButton({ open, n, onClick, label = 'Filters' }: { open: boolean; n: number; onClick: () => void; label?: string }) {
  return (
    <button type="button" onClick={onClick} aria-expanded={open} data-filters-button title="Choose what to search and narrow it: severity, department, owner, operating system…"
      className={`inline-flex h-[26px] shrink-0 cursor-pointer items-center gap-1.5 rounded-[8px] border px-2.5 text-[12px] font-semibold outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#005B96] ${open || n ? 'border-[#005B96] bg-[#EFF5FA] text-[#014A81]' : 'border-[#E2E5EC] bg-white text-[#334155] hover:bg-[#F6F7FB]'}`}>
      <SlidersHorizontal size={13} aria-hidden />{label}{n > 0 && <span className="rounded-full bg-[#005B96] px-1.5 text-[10.5px] leading-[16px] text-white" data-filters-active={n}>{n}</span>}
    </button>
  );
}

/** Number of things picked (the badge on the button). */
export const pickCount = (p: Picks) => (p.types.length ? 1 : 0) + Object.values(p.f).filter(Boolean).length;

export function FilterChips({ cat, picks, onChange, typesLabel = 'Searching only' }: { cat?: FilterCatalogue; picks: Picks; onChange: (p: Picks) => void; typesLabel?: string }) {
  if (!cat || !pickCount(picks)) return null;
  const chip = 'inline-flex max-w-full items-center gap-1 rounded-full border border-[#C9DCEA] bg-[#EFF5FA] py-[2px] pl-2.5 pr-1 text-[11.5px] font-medium text-[#014A81]';
  const x = 'grid h-4 w-4 cursor-pointer place-items-center rounded-full border-0 bg-transparent text-[#014A81] hover:bg-[#D5E4F0]';
  const drop = (key: string) => onChange({ ...picks, f: Object.fromEntries(Object.entries(picks.f).filter(([k]) => k !== key)) });
  return (
    <span className="flex min-w-0 flex-wrap items-center gap-1.5" aria-label="Active filters" data-filter-chips>
      {picks.types.length > 0 && (
        <span className={chip} data-chip="types"><span className="truncate">{typesLabel}: {names(cat, picks.types)}</span>
          <button type="button" aria-label="Search every record type again" onClick={() => onChange({ ...picks, types: [] })} className={x}><X size={11} /></button></span>
      )}
      {cat.filters.filter((d) => picks.f[d.key]).map((d) => (
        <span key={d.key} className={chip} data-chip={d.key}><span className="truncate">{d.label}: {valueWords(d, picks.f[d.key])}</span>
          <button type="button" aria-label={`Remove filter ${d.label}`} onClick={() => drop(d.key)} className={x}><X size={11} /></button></span>
      ))}
      <button type="button" onClick={() => onChange({ types: [], f: {} })} data-filters-clear className="cursor-pointer border-0 bg-transparent px-1 text-[11.5px] font-medium text-[#64748B] underline-offset-2 hover:text-[#0F172A] hover:underline">Clear all</button>
    </span>
  );
}

/** ISO date <-> whole days ago (the engine filters on days; the user picks dates). */
const daysAgo = (iso: string) => (iso ? String(Math.max(0, Math.floor((Date.now() - new Date(`${iso}T00:00:00`).getTime()) / 86_400_000))) : '');
const isoOf = (n: string) => (n === '' ? '' : new Date(Date.now() - Number(n) * 86_400_000).toISOString().slice(0, 10));

function Values({ d, value, set }: { d: FilterDef; value: string; set: (v: string) => void }) {
  if (d.kind === 'days') {
    const [lo, hi] = days(value);
    const date = 'h-[24px] rounded-[6px] border border-[#E2E5EC] bg-white !px-1.5 !py-0 !text-[11.5px] text-[#334155] outline-none focus:border-[#005B96]';
    return (
      <>
        {DAY_PRESETS.map(([v, l]) => {
          const n = d.options.find((o) => o.value === v)?.count;   // counted by the server from your data
          return (
            <button key={v} type="button" aria-pressed={value === v} data-option={v} data-option-count={n} onClick={() => set(value === v ? '' : v)} className={pill(value === v)}>
              {l}{n != null && <span className={`tabular-nums ${value === v ? 'text-white/80' : 'text-[#94A3B8]'}`}>{n.toLocaleString()}</span>}
            </button>
          );
        })}
        <label className="inline-flex items-center gap-1 text-[11px] text-[#64748B]">from<input type="date" aria-label={`${d.label} from`} value={isoOf(hi)} max={isoOf(lo || '0')} onChange={(e) => set(e.target.value || lo ? `${lo}..${daysAgo(e.target.value)}` : '')} className={date} /></label>
        <label className="inline-flex items-center gap-1 text-[11px] text-[#64748B]">to<input type="date" aria-label={`${d.label} to`} value={lo === '' || lo === '0' ? '' : isoOf(lo)} onChange={(e) => set(e.target.value || hi ? `${daysAgo(e.target.value)}..${hi}` : '')} className={date} /></label>
      </>
    );
  }
  const multi = d.kind === 'multi';
  const picked = value ? (multi ? value.split(',') : [value]) : [];
  const on = (v: string) => picked.some((p) => same(p, v));
  const flip = (v: string) => set(multi ? (on(v) ? picked.filter((p) => !same(p, v)) : [...picked, v]).join(',') : on(v) ? '' : v);
  // a value picked elsewhere (a bar, a link) that this tenant's data does not list is still shown, so it can be removed
  const opts = [...d.options, ...picked.filter((p) => !d.options.some((o) => same(o.value, p))).map((p) => ({ value: p, label: p, count: 0 }))];
  const first = opts.slice(0, PILLS), rest = opts.slice(PILLS);
  if (!opts.length) return <span className="text-[11.5px] text-[#94A3B8]">No value recorded in your data yet.</span>;
  return (
    <>
      {first.map((o) => (
        <button key={o.value} type="button" aria-pressed={on(o.value)} data-option={o.value} data-option-count={o.count} onClick={() => flip(o.value)}
          title={`${o.count.toLocaleString()} ${d.counts}`} className={pill(on(o.value))}>
          {on(o.value) && <Check size={11} aria-hidden />}<span className="truncate capitalize">{o.label}</span><span className={`tabular-nums ${on(o.value) ? 'text-white/80' : 'text-[#94A3B8]'}`}>{o.count.toLocaleString()}</span>
        </button>
      ))}
      {rest.length > 0 && (
        <select aria-label={`More ${d.label} values`} value="" onChange={(e) => e.target.value && flip(e.target.value)}
          className="h-[24px] max-w-[190px] rounded-full border border-[#E2E5EC] bg-white !py-0 !pl-2 !pr-6 !text-[11.5px] text-[#334155] outline-none [background-position:right_2px_center] focus:border-[#005B96]">
          <option value="">{rest.filter((o) => on(o.value)).length ? `${rest.filter((o) => on(o.value)).map((o) => o.label).join(', ')} · change…` : `More (${rest.length})…`}</option>
          {rest.map((o) => <option key={o.value} value={o.value}>{on(o.value) ? '✓ ' : ''}{o.label} ({o.count.toLocaleString()})</option>)}
        </select>
      )}
    </>
  );
}

export function FiltersPanel({ cat, picks, onChange, single = false, typeKeys, counts, only, className = '' }: {
  cat: FilterCatalogue | undefined; picks: Picks; onChange: (p: Picks) => void;
  /** Explore lists one record type: "What to search" becomes a single choice. */
  single?: boolean;
  /** Offer only these record types (a module bar offers the types of its module). */
  typeKeys?: string[];
  /** Matches per type for the current search; shown instead of the type's total. */
  counts?: Record<string, number | undefined>;
  /** A dashboard offers only the filters its cards can apply; the rest are named as not available there. */
  only?: string[];
  className?: string;
}) {
  if (!cat) return <div className={`px-3 py-3 text-[12px] text-[#64748B] ${className}`} data-filters-panel aria-busy>Loading the filters from your data…</div>;
  const types = cat.types.filter((t) => !typeKeys || typeKeys.includes(t.key));
  const scope = picks.types.length ? picks.types : typeKeys ?? [];                  // the types the filters must reach
  const ok = (d: FilterDef) => (only ? only.includes(d.key) : applies(d, scope));
  const shown = cat.filters.filter(ok), hidden = cat.filters.filter((d) => !ok(d));
  const flipType = (k: string) => onChange({ ...picks, types: single ? [k] : picks.types.includes(k) ? picks.types.filter((x) => x !== k) : [...picks.types, k] });
  const set = (key: string, v: string) => onChange({ ...picks, f: Object.fromEntries(Object.entries({ ...picks.f, [key]: v }).filter(([, x]) => x)) });
  return (
    <div className={`flex min-h-0 gap-3 text-[12px] text-[#0F172A] ${className}`} data-filters-panel role="group" aria-label="Filters">
      {types.length > 1 && (
        <div className="w-[236px] shrink-0 overflow-y-auto border-r border-[#F1F3F7] pr-2" data-filter="types">
          <p className={head}>What to search</p>
          {!single && (
            <button type="button" role="checkbox" aria-checked={!picks.types.length} onClick={() => onChange({ ...picks, types: [] })} data-type="all"
              className="flex w-full cursor-pointer items-center gap-2 rounded-[6px] border-0 bg-transparent px-1.5 py-[4px] text-left hover:bg-[#F2F6FA] outline-none focus-visible:bg-[#EAF2F8]">
              <Box on={!picks.types.length} /><span className="font-semibold">Everything</span>
            </button>
          )}
          {types.map((t) => {
            const on = picks.types.includes(t.key), n = counts ? counts[t.key] : t.total;
            return (
              <button key={t.key} type="button" role={single ? 'radio' : 'checkbox'} aria-checked={on} onClick={() => flipType(t.key)} data-type={t.key} title={t.meaning}
                className="flex w-full cursor-pointer items-start gap-2 rounded-[6px] border-0 bg-transparent px-1.5 py-[4px] text-left hover:bg-[#F2F6FA] outline-none focus-visible:bg-[#EAF2F8]">
                <Box on={on} round={single} />
                <span className="min-w-0 flex-1"><span className="block truncate font-medium">{t.name}</span><span className="block truncate text-[10.5px] leading-[1.25] text-[#64748B]">{t.meaning}</span></span>
                {n != null && <span className="shrink-0 tabular-nums text-[11px] text-[#94A3B8]" data-type-count={n}>{n.toLocaleString()}</span>}
              </button>
            );
          })}
        </div>
      )}
      <div className="min-w-0 flex-1 overflow-y-auto">
        <p className={head}>Narrow by</p>
        {shown.map((d) => (
          <div key={d.key} className="flex items-start gap-2 py-[3px]" data-filter={d.key}>
            <span className="w-[132px] shrink-0 pt-[4px] text-[11.5px] font-medium text-[#334155]" title={`Counts are ${d.counts}`}>{d.label}</span>
            <span className="flex min-w-0 flex-1 flex-wrap items-center gap-1">{<Values d={d} value={picks.f[d.key] ?? ''} set={(v) => set(d.key, v)} />}</span>
          </div>
        ))}
        {hidden.length > 0 && (
          <p className="m-0 pt-1.5 text-[11px] leading-[1.45] text-[#94A3B8]" data-filters-hidden={hidden.map((d) => d.key).join(',')}>
            {only ? `Not available on this page (its cards cannot apply them): ${hidden.map((d) => d.label).join(' · ')}.` : `Hidden for this selection: ${hidden.map((d) => `${d.label} (applies to ${names(cat, d.applies)})`).join(' · ')}.`}
          </p>
        )}
      </div>
    </div>
  );
}

const Box = ({ on, round = false }: { on: boolean; round?: boolean }) => (
  <span aria-hidden className={`mt-[1px] grid h-[15px] w-[15px] shrink-0 place-items-center border ${round ? 'rounded-full' : 'rounded-[4px]'} ${on ? 'border-[#005B96] bg-[#005B96] text-white' : 'border-[#CBD5E1] bg-white'}`}>{on && <Check size={11} />}</span>
);
