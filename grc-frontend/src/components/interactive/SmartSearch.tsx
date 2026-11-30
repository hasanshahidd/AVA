'use client';

/**
 * <SmartSearch> — the search box used everywhere: text, a "Match on" field selector, an "Add filter"
 * popover built from facets, the active filters as removable chips, and `/` to focus.
 *
 * It is a controlled component over one value: { q, matchOn, filters }. Two ways to hold that value:
 *
 *   URL-bound (registers):        const [s, setS] = useUrlSmartSearch('f');     // ?f.q= &f.match= &f.<facet>=
 *   local (cards, small tables):  const [s, setS] = useState(EMPTY_SEARCH);
 *                                 const shown = applySmartSearch(rows, s, facets, { text, value });
 *
 *   <SmartSearch entity="findings" value={s} onChange={setS} />
 *   <SmartSearch facets={FACETS} searchFields={FIELDS} value={s} onChange={setS} placeholder="Search packages…" />
 *
 * Typing is debounced (200 ms) before onChange, so server search and URL writes stay calm; local
 * filtering of a few thousand rows is far inside one frame. <Mark> (re-exported) highlights the hits.
 */
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { Check, Globe, ListFilter, Search, SlidersHorizontal, X } from 'lucide-react';
import { clean, dec, enc, readNs, writeNs, type Filters } from '@/lib/interactive/filters';
import { chipsFor, getEntity, type EntityKey, type Facet, type FacetOption } from '@/lib/interactive/entities';
import { Mark, matches } from '@/lib/interactive/mark';
import { updateUrl, useUrlFilters } from '@/lib/interactive/useUrlFilters';
import { useOverlays } from './overlays';
import { carry, openEverywhere } from '@/lib/interactive/searchFilters';
import { plainText } from '@/lib/interactive/specLinks';

export type SmartSearchState = { q: string; matchOn: string[]; filters: Filters };
export const EMPTY_SEARCH: SmartSearchState = { q: '', matchOn: [], filters: {} };
export const SEARCH_DEBOUNCE_MS = 200;
export { Mark, matches };

/**
 * URL-bound state: `?<ns>.q`, `?<ns>.match`, and every other `<ns>.<key>` is a facet filter. A new search and
 * filter changes push (Back undoes them); editing the text replaces. `from`: an older namespace whose params
 * (links written before the page moved its bar) are moved to `ns` once, on arrival.
 */
export function useUrlSmartSearch(ns: string, from?: string): [SmartSearchState, (next: SmartSearchState) => void] {
  const url = useUrlFilters(ns);
  useEffect(() => {
    if (!from) return;
    updateUrl((u) => { const old = readNs(u, from); if (!Object.keys(old).length) return; writeNs(u, from, {}); writeNs(u, ns, { ...old, ...readNs(u, ns) }); }, 'replace');
  }, [from, ns]);
  const state = useMemo<SmartSearchState>(() => {
    const { q = '', match, ...filters } = url.filters;
    return { q, matchOn: dec.list(match), filters };
  }, [url.filters]);
  const set = (next: SmartSearchState) => {
    const typing = next.q !== state.q && JSON.stringify(clean(next.filters)) === JSON.stringify(state.filters);
    url.replaceAll(clean({ ...next.filters, q: next.q, match: enc.list(next.matchOn) }), typing && state.q ? 'replace' : 'push');
  };
  return [state, set];
}

/** Local mode: filter rows in the browser with the same value. `text(row, field)` feeds the search, `value(row, facetKey)` the filters. */
export function applySmartSearch<Row>(rows: Row[], s: SmartSearchState, facets: Facet[], get: {
  text: (row: Row, field: string) => unknown; value?: (row: Row, facetKey: string) => unknown; fields: string[];
}): Row[] {
  const fields = s.matchOn.length ? s.matchOn : get.fields;
  const tests = Object.entries(s.filters).map(([key, raw]) => {
    const type = facets.find((f) => f.key === key)?.type ?? 'text';
    if (type === 'bool') { const want = dec.bool(raw); return (v: unknown) => !!v === want; }
    if (type === 'range') { const r = dec.range(raw); return (v: unknown) => !r || v == null || ((r.min == null || Number(v) >= r.min) && (r.max == null || Number(v) <= r.max)); }
    if (type === 'enum') {
      const inc = dec.include(raw).map((x) => x.toLowerCase()), exc = dec.exclude(raw).map((x) => x.toLowerCase());
      return (v: unknown) => { const x = String(v ?? '').toLowerCase(); return (!inc.length || inc.includes(x)) && !exc.includes(x); };
    }
    return (v: unknown) => matches(raw, v as string);
  });
  const keys = Object.keys(s.filters);
  return rows.filter((row) =>
    matches(s.q, ...fields.map((f) => get.text(row, f) as string)) &&
    tests.every((t, i) => t(get.value ? get.value(row, keys[i]) : get.text(row, keys[i]))));
}

// `/` focuses the most recently mounted search box (so the Drill Drawer's box wins while it is open).
const slashStack: (() => void)[] = [];
if (typeof window !== 'undefined') {
  window.addEventListener('keydown', (e) => {
    const t = e.target as HTMLElement | null;
    if (e.key !== '/' || e.ctrlKey || e.metaKey || e.altKey || !slashStack.length) return;
    if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable)) return;
    e.preventDefault();
    slashStack[slashStack.length - 1]();
  });
}

const btn = 'inline-flex h-[30px] shrink-0 cursor-pointer items-center gap-1.5 rounded-[8px] border border-[#E2E5EC] bg-white px-2.5 text-[12px] font-medium text-[#334155] hover:bg-[#F6F7FB] outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#005B96]';

export function SmartSearch({ value, onChange, entity, facets: facetsProp, searchFields: fieldsProp, placeholder, slash = true, chips = true, everywhere = true, className = '', children }: {
  value: SmartSearchState; onChange: (next: SmartSearchState) => void;
  /** Take facets + search fields from a registered entity… */
  entity?: EntityKey;
  /** …or pass them (cards and tables that are not an entity). */
  facets?: Facet[]; searchFields?: { key: string; label: string }[];
  placeholder?: string; slash?: boolean; chips?: boolean; className?: string;
  /** The "Search everywhere for …" escape under the bar (opens the global palette with this text and the filters it can carry). */
  everywhere?: boolean;
  /** Extra controls on the right of the bar (Group by, Export…). */
  children?: ReactNode;
}) {
  const def = entity ? getEntity(entity) : undefined;
  const facets = facetsProp ?? def?.facets ?? [];
  const fields = fieldsProp ?? def?.searchFields ?? [];
  const overlays = useOverlays();
  const input = useRef<HTMLInputElement>(null);
  const [text, setText] = useState(value.q);
  const [picker, setPicker] = useState(false);
  const latest = useRef(value);
  latest.current = value;

  useEffect(() => { setText(value.q); }, [value.q]);
  useEffect(() => {   // debounce typing
    if (text === latest.current.q) return;
    const t = window.setTimeout(() => onChange({ ...latest.current, q: text }), SEARCH_DEBOUNCE_MS);
    return () => window.clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [text]);
  useEffect(() => {
    if (!slash) return;
    const focus = () => { input.current?.focus(); input.current?.select(); };
    slashStack.push(focus);
    return () => { slashStack.splice(slashStack.indexOf(focus), 1); };
  }, [slash]);

  const setFilter = (key: string, v: string | null) => onChange({ ...value, q: text, filters: clean({ ...value.filters, [key]: v ?? '' }) });
  const list = chipsFor({ facets }, value.filters);
  const nFilters = list.length;   // the chips shown (a hidden basis filter is not one the user picked)
  /** Cross-level search: this bar's text and filters, taken to the global palette (every module). */
  const goEverywhere = () => {
    const c = carry(def?.key, value.filters, (k) => facets.find((f) => f.key === k)?.label ?? k);
    openEverywhere({ q: plainText(text), picks: { types: [], f: c.f }, dropped: c.dropped, from: (placeholder ?? `Search ${def?.plural ?? 'this list'}`).replace(/^Search\s+/i, '').replace(/[….\s]*(\(\s*\/\s*\))?[….\s]*$/, '') });
  };
  const matchLabel = value.matchOn.length ? value.matchOn.map((k) => fields.find((f) => f.key === k)?.label ?? k).join(', ') : 'All fields';
  const openMatch = (e: React.MouseEvent) => {
    const r = e.currentTarget.getBoundingClientRect();
    overlays.showMenu(r.left, r.bottom + 4, [
      { label: 'All fields', checked: value.matchOn.length === 0, onSelect: () => onChange({ ...value, q: text, matchOn: [] }) },
      { separator: true },
      ...fields.map((f) => ({
        label: f.label, checked: value.matchOn.includes(f.key),
        onSelect: () => onChange({ ...value, q: text, matchOn: value.matchOn.includes(f.key) ? value.matchOn.filter((k) => k !== f.key) : [...value.matchOn, f.key] }),
      })),
    ], 'Match on');
  };

  return (
    <div className={`flex min-w-0 flex-col gap-1.5 ${className}`} data-smart-search>
      <div className="flex min-w-0 items-center gap-1.5">
        <label className="relative min-w-[120px] flex-1">
          <span className="sr-only">Search</span>
          <Search size={14} aria-hidden className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-[#94A3B8]" />
          <input ref={input} type="search" value={text} onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Escape' && text) { e.stopPropagation(); setText(''); } }}
            placeholder={placeholder ?? `Search ${def?.plural ?? ''}…`.replace(' …', '…')}
            aria-keyshortcuts={slash ? '/' : undefined}
            className="h-[30px] w-full rounded-[8px] border border-[#E2E5EC] bg-white pl-8 pr-7 text-[12.5px] text-[#0F172A] outline-none placeholder:text-[#94A3B8] focus:border-[#005B96] focus:ring-2 focus:ring-[rgba(0,91,150,.18)] [&::-webkit-search-cancel-button]:hidden" />
          {slash && !text && <kbd aria-hidden className="pointer-events-none absolute right-2 top-1/2 -translate-y-1/2 rounded border border-[#E2E5EC] bg-[#F6F7FB] px-1 text-[10px] leading-[14px] text-[#94A3B8]">/</kbd>}
          {text && <button type="button" aria-label="Clear search" onClick={() => { setText(''); input.current?.focus(); }} className="absolute right-1.5 top-1/2 grid h-5 w-5 -translate-y-1/2 cursor-pointer place-items-center rounded border-0 bg-transparent text-[#94A3B8] hover:text-[#0F172A]"><X size={13} /></button>}
        </label>
        {fields.length > 1 && (
          <button type="button" className={btn} onClick={openMatch} aria-haspopup="menu" title="Match on: choose which fields the text must match" data-match-on>
            <ListFilter size={13} aria-hidden /><span className="sr-only">Match on</span><span className="max-w-[96px] truncate">{matchLabel}</span>
          </button>
        )}
        {facets.length > 0 && (
          <span className="relative">
            <button type="button" className={btn} onClick={() => setPicker((o) => !o)} aria-haspopup="dialog" aria-expanded={picker} data-bar-filters title="Filter this list">
              <SlidersHorizontal size={13} aria-hidden />Filters{nFilters > 0 && <span className="rounded-full bg-[#005B96] px-1.5 text-[10.5px] leading-[16px] text-white">{nFilters}</span>}
            </button>
            {picker && <FacetPicker facets={facets} filters={value.filters} onSet={setFilter} onClose={() => setPicker(false)} />}
          </span>
        )}
        {children}
      </div>
      {everywhere && text.trim().length >= 2 && (
        <button type="button" onClick={goEverywhere} data-search-everywhere title="Search this text in every module (assets, vulnerabilities, software, hosts, advisories…), with the filters that apply there"
          className="inline-flex max-w-full cursor-pointer items-center gap-1 self-start border-0 bg-transparent p-0 text-[11.5px] font-medium text-[#005B96] underline-offset-2 hover:underline outline-none focus-visible:underline">
          <Globe size={12} aria-hidden /><span className="truncate">Search everywhere for “{text.trim()}”</span>
        </button>
      )}
      {chips && list.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5" aria-label="Active filters">
          {list.map((c) => (
            <span key={c.key} className="inline-flex max-w-full items-center gap-1 rounded-full border border-[#C9DCEA] bg-[#EFF5FA] py-[2px] pl-2.5 pr-1 text-[11.5px] font-medium text-[#014A81]">
              <span className="truncate">{c.text}</span>
              <button type="button" aria-label={`Remove filter ${c.text}`} onClick={() => setFilter(c.key, null)} className="grid h-4 w-4 cursor-pointer place-items-center rounded-full border-0 bg-transparent text-[#014A81] hover:bg-[#D5E4F0]"><X size={11} /></button>
            </span>
          ))}
          <button type="button" onClick={() => onChange({ ...value, q: text, filters: {} })} className="cursor-pointer border-0 bg-transparent px-1 text-[11.5px] font-medium text-[#64748B] underline-offset-2 hover:text-[#0F172A] hover:underline">Clear all</button>
        </div>
      )}
    </div>
  );
}

/** The "Add filter" popover: pick a facet on the left, set its value on the right. Applies immediately. */
function FacetPicker({ facets, filters, onSet, onClose }: { facets: Facet[]; filters: Filters; onSet: (key: string, v: string | null) => void; onClose: () => void }) {
  const ref = useRef<HTMLDivElement>(null);
  const [key, setKey] = useState(facets[0]?.key);
  const facet = facets.find((f) => f.key === key);
  const cur = facet ? filters[facet.key] ?? '' : '';
  const [draft, setDraft] = useState('');
  const [lo, setLo] = useState('');
  const [hi, setHi] = useState('');
  useEffect(() => { setDraft(facet?.type === 'text' || facet?.type === 'date' ? cur : ''); const r = dec.range(cur); setLo(r?.min != null ? String(r.min) : ''); setHi(r?.max != null ? String(r.max) : ''); }, [key, cur, facet?.type]);
  useEffect(() => {
    const away = (e: MouseEvent) => { if (!ref.current?.parentElement?.contains(e.target as Node)) onClose(); };
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') { e.stopPropagation(); onClose(); } };
    window.addEventListener('mousedown', away, true);
    window.addEventListener('keydown', esc, true);
    ref.current?.querySelector<HTMLElement>('button')?.focus();
    return () => { window.removeEventListener('mousedown', away, true); window.removeEventListener('keydown', esc, true); };
  }, [onClose]);

  const row = 'flex w-full cursor-pointer items-center gap-2 rounded-[7px] border-0 bg-transparent px-2 py-[5px] text-left text-[12px] text-[#0F172A] hover:bg-[#F2F6FA] outline-none focus-visible:bg-[#EAF2F8]';
  const field = 'h-[28px] w-full rounded-[7px] border border-[#E2E5EC] px-2 text-[12px] outline-none focus:border-[#005B96]';
  const apply = 'h-[28px] cursor-pointer rounded-[7px] border-0 bg-[#005B96] px-3 text-[12px] font-semibold text-white hover:bg-[#014A81]';
  let body: ReactNode = null;
  if (facet?.type === 'enum') {
    const inc = dec.include(cur), exc = dec.exclude(cur);
    const flip = (v: string) => onSet(facet.key, enc.list([...(inc.includes(v) ? inc.filter((x) => x !== v) : [...inc, v]), ...exc.map((x) => `!${x}`)]) || null);
    const opts: FacetOption[] = facet.options?.length ? facet.options : inc.map((v) => ({ value: v, label: v }));
    body = opts.map((o) => (
      <button key={o.value} type="button" role="menuitemcheckbox" aria-checked={inc.includes(o.value)} className={row} onClick={() => flip(o.value)}>
        <span className={`grid h-[15px] w-[15px] shrink-0 place-items-center rounded-[4px] border ${inc.includes(o.value) ? 'border-[#005B96] bg-[#005B96] text-white' : 'border-[#CBD5E1] bg-white'}`}>{inc.includes(o.value) && <Check size={11} />}</span>
        {o.color && <i aria-hidden className="inline-block h-[8px] w-[8px] shrink-0 rounded-[2px]" style={{ background: o.color }} />}
        <span className="truncate">{o.label}</span>
      </button>
    ));
    if (!facet.options?.length) body = <TextValue value={draft} onChange={setDraft} onApply={() => onSet(facet.key, draft.trim() || null)} field={field} apply={apply} hint="Comma-separated values" />;
  } else if (facet?.type === 'bool') {
    body = ([['1', facet.trueLabel ?? 'Yes'], ['0', facet.falseLabel ?? 'No']] as const).map(([v, l]) => (
      <button key={v} type="button" role="menuitemradio" aria-checked={cur === v} className={row} onClick={() => onSet(facet.key, cur === v ? null : v)}>
        <span className={`grid h-[15px] w-[15px] shrink-0 place-items-center rounded-full border ${cur === v ? 'border-[#005B96]' : 'border-[#CBD5E1]'}`}>{cur === v && <i className="block h-[7px] w-[7px] rounded-full bg-[#005B96]" />}</span>{l}
      </button>
    ));
  } else if (facet?.type === 'range') {
    body = (
      <>
        {facet.options?.map((o) => (
          <button key={o.value} type="button" role="menuitemradio" aria-checked={cur === o.value} className={row} onClick={() => onSet(facet.key, cur === o.value ? null : o.value)}>
            <span className={`grid h-[15px] w-[15px] shrink-0 place-items-center rounded-full border ${cur === o.value ? 'border-[#005B96]' : 'border-[#CBD5E1]'}`}>{cur === o.value && <i className="block h-[7px] w-[7px] rounded-full bg-[#005B96]" />}</span>{o.label}
          </button>
        ))}
        <form className="mt-1.5 flex items-center gap-1.5 px-2" onSubmit={(e) => { e.preventDefault(); onSet(facet.key, lo === '' && hi === '' ? null : enc.range(lo === '' ? null : Number(lo), hi === '' ? null : Number(hi))); }}>
          <input aria-label={`${facet.label} from`} inputMode="decimal" value={lo} onChange={(e) => setLo(e.target.value.replace(/[^\d.-]/g, ''))} placeholder="from" className={field} />
          <span className="text-[#94A3B8]">–</span>
          <input aria-label={`${facet.label} to`} inputMode="decimal" value={hi} onChange={(e) => setHi(e.target.value.replace(/[^\d.-]/g, ''))} placeholder="to" className={field} />
          <button type="submit" className={apply}>Apply</button>
        </form>
      </>
    );
  } else if (facet) {
    body = <TextValue value={draft} onChange={setDraft} onApply={() => onSet(facet.key, draft.trim() || null)} field={field} apply={apply} date={facet.type === 'date'} />;
  }

  return (
    <div ref={ref} role="dialog" aria-label="Add filter" className="absolute right-0 top-[calc(100%+6px)] z-[80] flex w-[420px] max-w-[calc(100vw-32px)] overflow-hidden rounded-[12px] border border-[#E2E5EC] bg-white text-[12px] shadow-[0_14px_36px_-10px_rgba(15,23,42,.30)]">
      <div className="max-h-[300px] w-[168px] shrink-0 overflow-y-auto border-r border-[#F1F3F7] bg-[#FAFBFC] p-1">
        {facets.map((f) => (
          <button key={f.key} type="button" onClick={() => setKey(f.key)} className={`${row} ${f.key === key ? '!bg-[#EAF2F8] font-semibold text-[#014A81]' : ''}`}>
            <span className="min-w-0 flex-1 truncate">{f.label}</span>
            {filters[f.key] && <i aria-label="active" className="block h-[6px] w-[6px] shrink-0 rounded-full bg-[#005B96]" />}
          </button>
        ))}
      </div>
      <div className="max-h-[300px] min-w-0 flex-1 overflow-y-auto p-1.5" role="group" aria-label={facet?.label}>
        {body}
        {cur && <button type="button" onClick={() => onSet(facet!.key, null)} className="mt-1 cursor-pointer border-0 bg-transparent px-2 py-1 text-[11.5px] font-medium text-[#64748B] hover:text-[#0F172A] hover:underline">Clear {facet!.label.toLowerCase()}</button>}
      </div>
    </div>
  );
}

function TextValue({ value, onChange, onApply, field, apply, hint, date }: { value: string; onChange: (v: string) => void; onApply: () => void; field: string; apply: string; hint?: string; date?: boolean }) {
  return (
    <form className="flex flex-col gap-1.5 p-1.5" onSubmit={(e) => { e.preventDefault(); onApply(); }}>
      <div className="flex gap-1.5"><input aria-label="Filter value" type={date ? 'date' : 'text'} value={value} onChange={(e) => onChange(e.target.value)} className={field} /><button type="submit" className={apply}>Apply</button></div>
      {hint && <span className="text-[10.5px] text-[#94A3B8]">{hint}</span>}
    </form>
  );
}
