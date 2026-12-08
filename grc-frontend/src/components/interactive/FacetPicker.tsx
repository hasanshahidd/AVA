'use client';

/**
 * The "+ Filter" popover of every SmartSearch bar (drill drawer, registers, card and tab bars).
 * Owner rule: a field with a known set of values is PICKED, never typed. Every value that exists in the
 * current result set is listed with its count, computed under the bar's other filters and text, so
 * picking one gives exactly that many rows. Names, never ids (the group labels carry the names).
 *   enum / text  → searchable checkbox list (top 50 by count, "Show more"); several = OR
 *   bool         → Yes / No with counts
 *   range / date → preset ranges with counts + a custom range
 *   free text    → a "contains…" box (title, description)
 */
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Check } from 'lucide-react';
import { clean, dec, enc, type Filters } from '@/lib/interactive/filters';
import { getEntity, type Facet, type FacetOption, type GroupCount } from '@/lib/interactive/entities';
import { nameOf } from '@/lib/interactive/names';

/** asset ids -> names, for value lists that only carry the id (names, never ids). One load per 2 minutes. */
let assetNames: { at: number; p: Promise<Map<string, string>> } | null = null;
async function namesOfAssets(): Promise<Map<string, string>> {
  if (!assetNames || Date.now() - assetNames.at > 120_000) {
    const p = (async () => {
      const r = await getEntity('assets')!.fetch({ scope: 'all' }, { skip: 0, limit: 10_000 });
      return new Map(r.rows.map((a: any) => [String(a.id), String(a.name ?? a.host_name ?? a.id)]));
    })();
    p.catch(() => { assetNames = null; });
    assetNames = { at: Date.now(), p };
  }
  return assetNames.p;
}
async function withNames(key: string, g: GroupCount[]): Promise<GroupCount[]> {
  const bare = g.filter((x) => /^\d+$/.test(x.label) && x.label === x.key);
  if (!bare.length || !/^(asset|assets|asset_id)$/.test(key)) return g;
  const m = await namesOfAssets().catch(() => new Map<string, string>());
  return g.map((x) => (bare.includes(x) ? { ...x, label: m.get(x.key) ?? (nameOf('asset', x.key) || x.label) } : x));
}

export type FacetCounter = {
  /** the values of `key` among the rows matching `filters`, with counts and display names; null = unknown */
  values?: (key: string, filters: Filters) => Promise<GroupCount[] | null>;
  /** the number of rows matching `filters` */
  total: (filters: Filters) => Promise<number>;
  /** cache key of what the counts depend on besides the filters (search text, entity) */
  id: string;
  /** keys the group-by really knows: a single "none" bucket is then a true answer (all unassigned) */
  groupable?: string[];
};

const TOP = 50;
const DATE_PRESETS = [7, 30, 90, 365];
const day = (d: Date) => d.toISOString().slice(0, 10);

/** the values a filter holds, as the picker writes them */
const partsOf = (f: Facet, raw: string) => (f.type === 'enum' ? dec.include(raw) : raw ? raw.split(f.sep ?? ',').map((x) => x.trim()).filter(Boolean) : []);
const writeParts = (f: Facet, raw: string, parts: string[]) =>
  f.type === 'enum' ? enc.list([...parts, ...dec.exclude(raw).map((x) => `!${x}`)]) || null : parts.join(f.sep ?? ',') || null;

/** a facet whose value is typed, not picked */
const typed = (f: Facet) => !!f.free;

export function FacetPicker({ facets: all, filters, onSet, onClose, counter, top }: {
  facets: Facet[]; filters: Filters; onSet: (key: string, v: string | null) => void; onClose: () => void; counter?: FacetCounter;
  /** a page's own quick filters, above the facet list (the register's type / criticality / status / scan) */
  top?: ReactNode;
}) {
  const facets = all.filter((f) => !f.hidden && (f.pick !== false || filters[f.key]));
  const ref = useRef<HTMLDivElement>(null);
  const [key, setKey] = useState(facets[0]?.key);
  const facet = facets.find((f) => f.key === key);
  const cur = facet ? filters[facet.key] ?? '' : '';
  const rest = useMemo(() => clean(Object.fromEntries(Object.entries(filters).filter(([k]) => k !== key))), [filters, key]);
  useEffect(() => {
    // a dropdown of the quick filters lists its options in a portal (.fsel-pop): a click there is not a click away
    const away = (e: MouseEvent) => { if (!ref.current?.parentElement?.contains(e.target as Node) && !(e.target as Element)?.closest?.('.fsel-pop')) onClose(); };
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') { e.stopPropagation(); onClose(); } };
    window.addEventListener('mousedown', away, true);
    window.addEventListener('keydown', esc, true);
    ref.current?.querySelector<HTMLElement>('button')?.focus();
    return () => { window.removeEventListener('mousedown', away, true); window.removeEventListener('keydown', esc, true); };
  }, [onClose]);

  return (
    <div ref={ref} role="dialog" aria-label="Add filter" data-facet-picker className="absolute right-0 top-[calc(100%+6px)] z-[80] w-[460px] max-w-[calc(100vw-32px)] overflow-hidden rounded-[12px] border border-[#E2E5EC] bg-white text-[12px] shadow-[0_14px_36px_-10px_rgba(15,23,42,.30)]">
      {top && <div className="border-b border-[#F1F3F7] p-2.5" data-facet-top>{top}</div>}
      {facets.length > 0 && <div className="flex">
      <div className="max-h-[340px] w-[168px] shrink-0 overflow-y-auto border-r border-[#F1F3F7] bg-[#FAFBFC] p-1">
        {facets.map((f) => (
          <button key={f.key} type="button" data-facet-key={f.key} onClick={() => setKey(f.key)} className={`${ROW} ${f.key === key ? '!bg-[#EAF2F8] font-semibold text-[#014A81]' : ''}`}>
            <span className="min-w-0 flex-1 truncate" title={f.label}>{f.label}</span>
            {filters[f.key] && <i aria-label="active" className="block h-[6px] w-[6px] shrink-0 rounded-full bg-[#005B96]" />}
          </button>
        ))}
      </div>
      <div className="max-h-[340px] min-w-0 flex-1 overflow-y-auto p-1.5" role="group" aria-label={facet?.label} data-facet-body={facet?.key}>
        {facet && <Body key={facet.key} facet={facet} cur={cur} rest={rest} counter={counter} set={(v) => onSet(facet.key, v)} />}
        {cur && <button type="button" onClick={() => onSet(facet!.key, null)} className="mt-1 cursor-pointer border-0 bg-transparent px-2 py-1 text-[11.5px] font-medium text-[#64748B] hover:text-[#0F172A] hover:underline">Clear {facet!.label.toLowerCase()}</button>}
      </div>
      </div>}
    </div>
  );
}

const ROW = 'flex w-full cursor-pointer items-center gap-2 rounded-[7px] border-0 bg-transparent px-2 py-[5px] text-left text-[12px] text-[#0F172A] hover:bg-[#F2F6FA] outline-none focus-visible:bg-[#EAF2F8]';
const FIELD = 'h-[28px] w-full rounded-[7px] border border-[#E2E5EC] px-2 text-[12px] outline-none focus:border-[#005B96]';
const APPLY = 'h-[28px] cursor-pointer rounded-[7px] border-0 bg-[#005B96] px-3 text-[12px] font-semibold text-white hover:bg-[#014A81]';

function Body({ facet, cur, rest, counter, set }: { facet: Facet; cur: string; rest: Filters; counter?: FacetCounter; set: (v: string | null) => void }) {
  const restKey = JSON.stringify(rest);
  // the options to count one by one: bool = yes/no, range and date = presets
  const presets: FacetOption[] = facet.type === 'bool'
    ? [{ value: '1', label: facet.trueLabel ?? 'Yes' }, { value: '0', label: facet.falseLabel ?? 'No' }]
    : facet.type === 'range' ? facet.options ?? []
      : facet.type === 'date' ? DATE_PRESETS.map((n) => ({ value: `${day(new Date(Date.now() - n * 864e5))}..`, label: `Last ${n} days` }))
        : [];
  const listed = facet.type === 'enum' || (facet.type === 'text' && !typed(facet));
  const values = useQuery({
    queryKey: ['idash', 'facet-values', counter?.id, facet.key, restKey],
    queryFn: async () => {
      let g = counter?.values ? await counter.values(facet.key, rest).catch(() => null) : null;
      // a group-by that knows nothing about this key returns one "none" bucket: not a value list
      if (g && g.length === 1 && /^(none|)$/.test(g[0].key) && facet.type !== 'enum' && !counter?.groupable?.includes(facet.key)) g = null;
      if (g) return withNames(facet.key, g);
      if (!counter || !facet.options?.length) return g;
      // known options, no group-by: count each option
      return Promise.all(facet.options.map(async (o) => ({ key: o.value, label: o.label, count: await counter.total({ ...rest, [facet.key]: o.value }) })));
    },
    enabled: listed && !!counter, staleTime: 15_000, retry: 0,
  });
  const presetCounts = useQuery({
    queryKey: ['idash', 'facet-presets', counter?.id, facet.key, restKey],
    queryFn: async () => Object.fromEntries(await Promise.all(presets.map(async (o) => [o.value, await counter!.total({ ...rest, [facet.key]: o.value }).catch(() => null)] as const))),
    enabled: !listed && presets.length > 0 && !!counter, staleTime: 15_000, retry: 0,
  });

  if (listed) {
    const opts: GroupCount[] | null = values.data
      ?? (facet.options?.length ? facet.options.map((o) => ({ key: o.value, label: o.label, count: NaN })) : null);
    if (values.isLoading && counter) return <p className="m-0 px-2 py-2 text-[11.5px] text-[#94A3B8]" data-facet-loading>Counting the values…</p>;
    if (!opts || (!opts.length && !cur)) return opts && !opts.length
      ? <p className="m-0 px-2 py-2 text-[11.5px] text-[#64748B]" data-facet-empty>No value of {facet.label.toLowerCase()} in these results.</p>
      : <Contains facet={facet} cur={cur} set={set} />;
    return <ValueList facet={facet} cur={cur} opts={opts} set={set} />;
  }
  if (facet.type === 'bool' || facet.type === 'range' || facet.type === 'date') {
    if (presetCounts.isLoading && counter && presets.length) return <p className="m-0 px-2 py-2 text-[11.5px] text-[#94A3B8]" data-facet-loading>Counting the values…</p>;
    return (
      <>
        {presets.map((o) => {
          const n = presetCounts.data?.[o.value];
          const on = cur === o.value;
          return (
            <button key={o.value} type="button" role="menuitemradio" aria-checked={on} data-facet-value={o.value} data-facet-count={n ?? undefined} className={ROW} onClick={() => set(on ? null : o.value)}>
              <span className={`grid h-[15px] w-[15px] shrink-0 place-items-center rounded-full border ${on ? 'border-[#005B96]' : 'border-[#CBD5E1]'}`}>{on && <i className="block h-[7px] w-[7px] rounded-full bg-[#005B96]" />}</span>
              <span className="min-w-0 flex-1 truncate" title={o.label}>{o.label}</span>
              <Count n={n} />
            </button>
          );
        })}
        {facet.type !== 'bool' && <CustomRange facet={facet} cur={cur} set={set} />}
      </>
    );
  }
  return <Contains facet={facet} cur={cur} set={set} />;
}

function Count({ n }: { n: number | null | undefined }) {
  return <span className="shrink-0 tabular-nums text-[11px] text-[#64748B]" data-count>{n == null || Number.isNaN(n) ? '' : n.toLocaleString()}</span>;
}

function ValueList({ facet, cur, opts, set }: { facet: Facet; cur: string; opts: GroupCount[]; set: (v: string | null) => void }) {
  const [q, setQ] = useState('');
  const [more, setMore] = useState(false);
  const picked = partsOf(facet, cur);
  const low = (s: string) => s.toLowerCase();
  const known = new Set(opts.map((o) => low(o.key)));
  // a picked value that no longer has rows under the other filters stays listed (with 0) so it can be unticked
  const rows = [...opts, ...picked.filter((p) => !known.has(low(p))).map((p) => ({ key: p, label: p, count: 0 }))]
    .filter((o) => !q || low(o.label).includes(low(q)) || low(o.key).includes(low(q)));
  const shown = more ? rows : rows.slice(0, TOP);
  const isOn = (v: string) => picked.some((p) => low(p) === low(v));
  const flip = (v: string) => {
    if (facet.single) return set(isOn(v) ? null : v);
    set(writeParts(facet, cur, isOn(v) ? picked.filter((p) => low(p) !== low(v)) : [...picked, v]));
  };
  return (
    <>
      {opts.length > 8 && <input aria-label={`Search ${facet.label.toLowerCase()} values`} value={q} onChange={(e) => setQ(e.target.value)} placeholder={`Search ${opts.length.toLocaleString()} values…`} className={`${FIELD} mb-1`} />}
      {shown.map((o) => (
        <button key={o.key} type="button" role={facet.single ? 'menuitemradio' : 'menuitemcheckbox'} aria-checked={isOn(o.key)} data-facet-value={o.key} data-facet-count={Number.isNaN(o.count) ? undefined : o.count} className={ROW} onClick={() => flip(o.key)}>
          <span className={`grid h-[15px] w-[15px] shrink-0 place-items-center rounded-[4px] border ${isOn(o.key) ? 'border-[#005B96] bg-[#005B96] text-white' : 'border-[#CBD5E1] bg-white'}`}>{isOn(o.key) && <Check size={11} />}</span>
          {facet.options?.find((x) => x.value === o.key)?.color && <i aria-hidden className="inline-block h-[8px] w-[8px] shrink-0 rounded-[2px]" style={{ background: facet.options!.find((x) => x.value === o.key)!.color }} />}
          <span className="min-w-0 flex-1 truncate" title={o.label}>{o.label}</span>
          <Count n={o.count} />
        </button>
      ))}
      {!shown.length && <p className="m-0 px-2 py-1.5 text-[11.5px] text-[#94A3B8]">No value matches “{q}”.</p>}
      {rows.length > shown.length && <button type="button" onClick={() => setMore(true)} className="mt-0.5 cursor-pointer border-0 bg-transparent px-2 py-1 text-[11.5px] font-semibold text-[#005B96] hover:underline">Show {rows.length - shown.length} more</button>}
    </>
  );
}

function CustomRange({ facet, cur, set }: { facet: Facet; cur: string; set: (v: string | null) => void }) {
  const date = facet.type === 'date';
  const r = date ? (() => { const [a = '', b = ''] = cur.includes('..') ? cur.split('..') : [cur, cur]; return { a, b }; })() : (() => { const x = dec.range(cur); return { a: x?.min != null ? String(x.min) : '', b: x?.max != null ? String(x.max) : '' }; })();
  const [lo, setLo] = useState(r.a);
  const [hi, setHi] = useState(r.b);
  const submit = () => {
    if (lo === '' && hi === '') return set(null);
    set(date ? `${lo}..${hi}` : enc.range(lo === '' ? null : Number(lo), hi === '' ? null : Number(hi)));
  };
  const input = (v: string, on: (s: string) => void, l: string) => date
    ? <input aria-label={`${facet.label} ${l}`} type="date" value={v.slice(0, 10)} onChange={(e) => on(e.target.value)} className={FIELD} />
    : <input aria-label={`${facet.label} ${l}`} inputMode="decimal" value={v} onChange={(e) => on(e.target.value.replace(/[^\d.-]/g, ''))} placeholder={l} className={FIELD} />;
  return (
    <form className="mt-1.5 flex items-center gap-1.5 px-2" onSubmit={(e) => { e.preventDefault(); submit(); }} data-facet-custom>
      {input(lo, setLo, 'from')}<span className="text-[#94A3B8]">–</span>{input(hi, setHi, 'to')}
      <button type="submit" className={APPLY}>Apply</button>
    </form>
  );
}

function Contains({ facet, cur, set }: { facet: Facet; cur: string; set: (v: string | null) => void }): ReactNode {
  const [draft, setDraft] = useState(cur);
  return (
    <form className="flex flex-col gap-1.5 p-1.5" onSubmit={(e) => { e.preventDefault(); set(draft.trim() || null); }} data-facet-text>
      <label className="text-[11px] font-medium text-[#64748B]">{facet.label} contains…</label>
      <div className="flex gap-1.5"><input aria-label={`${facet.label} contains`} value={draft} onChange={(e) => setDraft(e.target.value)} placeholder="contains…" className={FIELD} /><button type="submit" className={APPLY}>Apply</button></div>
    </form>
  );
}
