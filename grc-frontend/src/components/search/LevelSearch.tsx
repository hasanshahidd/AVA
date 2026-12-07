'use client';

/**
 * <LevelSearchHost> — the module / sub-module search bar of every page that does not bring its own.
 * Mounted once around the page content in the dashboard layout; lib/interactive/searchLevels.ts says what
 * each page's bar searches. Guide: docs/interactive/SEARCH-LEVELS.md
 *
 *   records  search the module's records (search engine), plain-language Filters, "N of M", results under the bar
 *   rows     filter the rows listed on the page: text + one filter per column that holds a few distinct values
 *   adopt    the page has a plain search box of its own: the strip adds Filters, the count and the escape to it
 *
 * Every bar: a placeholder that states the scope, Filters, a count, state in the URL (?ls.*), and
 * "Search everywhere for …" which opens the global palette with the text and the filters.
 *
 * shortcut: rows / adopt work on the rows the page has rendered (a paged table = the page shown), by hiding
 * rows in the DOM; a list that needs server-side search across pages should get the kit's SmartSearch instead.
 */
import { Suspense, useCallback, useEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from 'react';
import { createPortal } from 'react-dom';
import { usePathname, useRouter, useSearchParams } from 'next/navigation';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { Check, Globe, LayoutGrid, Loader2, Search, X } from 'lucide-react';
import { updateUrl, useUrlFilters } from '@/lib/interactive/useUrlFilters';
import { useDrill } from '@/lib/interactive/drill';
import { getEntity, type EntityKey } from '@/lib/interactive/entities';
import { SmartSearch, useUrlSmartSearch } from '@/components/interactive/SmartSearch';
import { FilterChips as PageChips } from '@/components/interactive/FilterChips';
import { readNs, writeNs, type Filters } from '@/lib/interactive/filters';
import { explore, globalSearch, searchError, type Hit } from '@/lib/interactive/search-api';
import { carriedKeys, carry, openEverywhere, qualifiers, reachingKeys, registerFilters, type Picks } from '@/lib/interactive/searchFilters';
const facetBar = (l: Level) => !!l.pf && !carriedKeys(l.pf).length;   // no global filter reaches it: its own facets
import { findLevel, type Level } from '@/lib/interactive/searchLevels';
import { plainText } from '@/lib/interactive/specLinks';
import { SEV, sevOf } from '@/lib/interactive/tokens';
import { FilterButton, FilterChips, FiltersPanel, pickCount, useFilterCatalogue } from './FiltersPanel';
import { insideLink } from './GlobalSearch';

const SELF = '[data-level-search]';
const KIT_BAR = '[data-smart-search],[data-list],[data-list-hint]';
const HIDE = 'data-ls-hide';
const visible = (e: Element) => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
const inputCls = 'h-[30px] w-full rounded-[8px] border border-[#E2E5EC] bg-white pl-8 pr-7 text-[12.5px] text-[#0F172A] outline-none placeholder:text-[#94A3B8] focus:border-[#005B96] focus:ring-2 focus:ring-[rgba(0,91,150,.18)] [&::-webkit-search-cancel-button]:hidden';
const link = 'inline-flex max-w-full cursor-pointer items-center gap-1 border-0 bg-transparent p-0 text-[11.5px] font-medium text-[#005B96] underline-offset-2 hover:underline outline-none focus-visible:underline';
const count = 'shrink-0 whitespace-nowrap text-[11.5px] tabular-nums text-[#64748B]';
const countBtn = `${count} cursor-pointer rounded border-0 bg-transparent px-0.5 py-0 underline-offset-2 hover:text-[#005B96] hover:underline outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96]`;

type Dom = { kit: boolean; foreign: HTMLInputElement | null; rows: number; slot: HTMLElement | null };
/** What the rendered page already has: a kit search bar, a plain search box of its own, a list of rows. */
function look(main: Element, level: Level): Dom {
  // a full bar has its own count / filters; a bare box merely labelled as a list (data-list around an input) is adopted,
  // and an empty list's hint (data-list-hint: "a search appears once there are rows") leaves the page to the level bar
  const full = (e: Element) => e.matches('[data-smart-search]') || !!e.querySelector('[data-smart-search],[data-list-count],[data-bar-filters]');
  const kit = Array.from(main.querySelectorAll(KIT_BAR)).some((e) => !e.closest(SELF) && visible(e) && full(e));
  const foreign = Array.from(main.querySelectorAll<HTMLInputElement>('input[type="search"],input[placeholder*="earch" i]'))
    .find((e) => { const bar = e.closest(KIT_BAR); return !e.closest(SELF) && !(bar && full(bar)) && !e.closest('[role="dialog"],td,th') && visible(e); }) ?? null;
  // a page may offer a spot in its own header row for the bar (data-level-slot)
  return { kit, foreign, rows: listRows(main, level.rows).length, slot: main.querySelector<HTMLElement>('[data-level-slot]') };
}
/** The rows of the page's list: the level's selector, or the body rows of the largest table on screen. */
function listRows(main: Element, sel?: string): HTMLElement[] {
  if (sel) return Array.from(main.querySelectorAll<HTMLElement>(sel));
  let best: HTMLElement[] = [];
  main.querySelectorAll('table').forEach((t) => {
    if (t.closest(`${SELF},[role="dialog"]`) || !visible(t)) return;
    const rows = Array.from(t.tBodies).flatMap((b) => Array.from(b.rows)).filter((r) => r.cells.length > 1);
    if (rows.length > best.length) best = rows;
  });
  return best;
}

export function LevelSearchHost({ children }: { children: ReactNode }) {
  return <Suspense fallback={children}><Host>{children}</Host></Suspense>;
}

function Host({ children }: { children: ReactNode }) {
  const pathname = usePathname() ?? '';
  const sp = useSearchParams();
  const key = sp?.toString() ?? '';
  const found = useMemo(() => findLevel(pathname, new URLSearchParams(key)), [pathname, key]);
  const level = found?.level && !found.level.own ? found.level : null;
  const wrap = useRef<HTMLDivElement>(null);
  const [dom, setDom] = useState<Dom | null>(null);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    setDom(null);
    const main = wrap.current?.closest('main');
    if (!level || !main) return;
    let t = 0;
    const run = () => {
      const d = look(main, level);
      setDom((cur) => (cur && cur.kit === d.kit && cur.foreign === d.foreign && cur.rows === d.rows && cur.slot === d.slot ? cur : d));
      setTick((n) => n + 1);
    };
    const later = () => { window.clearTimeout(t); t = window.setTimeout(run, 300); };
    t = window.setTimeout(run, level.mode ? 0 : 700);      // an undecided page gets a moment to render its own bar
    const mo = new MutationObserver(later);
    mo.observe(main, { childList: true, subtree: true });
    return () => { window.clearTimeout(t); mo.disconnect(); };
  }, [level]);

  // records: the level says so, or the page shows no list; rows / adopt: the page lists rows
  const mode = level?.pf && dom ? 'records' : !level || !dom || dom.kit ? null
    : level.mode ?? (dom.foreign ? 'adopt' : dom.rows >= 2 || !level.types ? 'rows' : 'records');   // a level that names its mode keeps it (no flip when a box appears later)   // a page with no record type still gets a bar over its rows (0 of 0 when empty)
  const base = found && level?.base ? level.base(found.m) : '';
  // a page whose cards cannot apply the applied search says so on every tile (a pf page marks its own tiles)
  const unfiltered = !!mode && !!level && !level.pf && !!new URLSearchParams(key).get('ls.a');
  const slot = dom?.slot?.isConnected ? dom.slot : null;
  const bar = mode && level ? (
        <div data-level-search={level.id} data-level-mode={mode} data-level-module={level.module} data-level-sub={level.sub} role="search" aria-label={`Search ${level.scope}`} className={`relative z-[30] shrink-0 ${slot ? 'min-w-0 flex-1' : 'mb-2'}`}>
          {mode === 'records' && facetBar(level) ? <PageSmartBar key={level.id} level={level} /> : mode === 'records' ? <RecordsBar key={level.id} level={level} base={base} /> : <RowsBar key={`${level.id}|${mode}`} level={level} foreign={mode === 'adopt' ? dom!.foreign : null} tick={tick} />}
        </div>
  ) : null;
  return (
    <div ref={wrap} className={mode ? 'flex h-full min-h-0 flex-col' : 'contents'}>
      <style>{`[${HIDE}]{display:none !important}::highlight(${HL}){background:#FDE68A;color:inherit}[data-ls-unfiltered] [data-tile]{position:relative}[data-ls-unfiltered] [data-tile]::after{content:'not filtered by search';position:absolute;top:6px;right:50%;transform:translateX(50%);z-index:3;padding:0 8px;border:1px dashed #CBD5E1;border-radius:999px;background:#fff;font-size:10.5px;font-weight:500;line-height:18px;color:#64748B;pointer-events:none;white-space:nowrap}`}</style>
      {bar && (slot ? createPortal(bar, slot) : bar)}
      <div className={mode ? 'min-h-0 flex-1' : 'contents'} data-ls-unfiltered={unfiltered || undefined}>{children}</div>
    </div>
  );
}

function Everywhere({ text, picks, from, dropped }: { text: string; picks?: Picks; from: string; dropped?: string[] }) {
  if (text.trim().length < 2) return null;
  return (
    <button type="button" data-search-everywhere className={link} title="Search this text in every module, with the filters that apply there"
      onClick={() => openEverywhere({ q: plainText(text), picks: { types: [], f: picks?.f ?? {} }, dropped, from })}>
      <Globe size={12} aria-hidden /><span className="truncate">Search everywhere for “{text.trim()}”</span>
    </button>
  );
}

/** Debounced text bound to ?ls.q (typing replaces the history entry). */
function useLsText(url: ReturnType<typeof useUrlFilters>): [string, (v: string) => void, string] {
  const q = url.text('q');
  const [text, setText] = useState(q);
  useEffect(() => { setText(q); }, [q]);
  useEffect(() => {
    if (text === q) return;
    const t = window.setTimeout(() => url.set('q', text || null, q ? 'replace' : 'push'), 200);   // a new search is a history step; editing it is not
    return () => window.clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [text]);
  return [text, setText, q];
}

const HL = 'ls-search';
type HighlightCtor = new (...r: Range[]) => unknown;
/** Marks the words of the applied search on the page (CSS Custom Highlight API: no DOM change, so React is untouched). */
function useHighlight(box: RefObject<HTMLElement>, text: string) {
  useEffect(() => {
    const g = globalThis as unknown as { CSS?: { highlights?: Map<string, unknown> }; Highlight?: HighlightCtor };
    const reg = g.CSS?.highlights, Hl = g.Highlight;
    const main = box.current?.closest('main');
    const words = text.toLowerCase().split(/\s+/).filter((w) => w.length >= 2);
    if (!reg || !Hl || !main || !words.length) { reg?.delete(HL); return; }
    let t = 0;
    const run = () => {
      const ranges: Range[] = [];
      const walk = document.createTreeWalker(main, NodeFilter.SHOW_TEXT, { acceptNode: (n) => (n.parentElement?.closest(`${SELF},script,style,[${HIDE}]`) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT) });
      for (let n = walk.nextNode(); n && ranges.length < 3000; n = walk.nextNode()) {
        const s = (n.nodeValue ?? '').toLowerCase();
        for (const w of words) for (let i = s.indexOf(w); i >= 0; i = s.indexOf(w, i + w.length)) { const r = document.createRange(); r.setStart(n, i); r.setEnd(n, i + w.length); ranges.push(r); }
      }
      reg.set(HL, new Hl(...ranges));
    };
    run();
    const mo = new MutationObserver(() => { window.clearTimeout(t); t = window.setTimeout(run, 300); });
    mo.observe(main, { childList: true, subtree: true, characterData: true });
    return () => { mo.disconnect(); window.clearTimeout(t); reg.delete(HL); };
  }, [box, text]);
}

const chipCls = 'inline-flex max-w-full items-center gap-1 rounded-full border border-[#C9DCEA] bg-[#EFF5FA] py-[2px] pl-2.5 pr-1 text-[11.5px] font-medium text-[#014A81]';
/** The applied page search as a removable chip. */
function SearchChip({ text, onRemove }: { text: string; onRemove: () => void }) {
  if (!text) return null;
  return (
    <span className={chipCls} data-chip="search" data-search-applied={text}><span className="truncate">Search: {text}</span>
      <button type="button" aria-label="Remove the search" onClick={onRemove} className="grid h-4 w-4 cursor-pointer place-items-center rounded-full border-0 bg-transparent text-[#014A81] hover:bg-[#D5E4F0]"><X size={11} /></button></span>
  );
}

/** A dashboard's count: the records its cards count, under the page filter. It is the page entity's own fetch,
 *  so the number IS the total of the drawer it opens. */
const PAGE_NOUN: Record<string, string> = { findings: 'open vulnerabilities', riskAssets: 'scored assets' };
const nounOf = (e: string) => PAGE_NOUN[e] ?? getEntity(e)?.plural ?? 'records';
async function pageCount(entity: string, f: Filters): Promise<number> {
  const def = getEntity(entity);
  return def ? (await def.fetch(f, { skip: 0, limit: 1 })).total : 0;
}

/** The page bar of a dashboard whose records have no global-search filters (hosts, CIS rules, reports…): the kit's
 *  SmartSearch over the page entity's own facets, bound to the page filter (?pf.*) every card follows. */
function PageSmartBar({ level }: { level: Level }) {
  const e = level.pf!;
  const [s, setS] = useUrlSmartSearch('pf');
  const page = useUrlFilters('pf');
  const drill = useDrill();
  const box = useRef<HTMLDivElement>(null);
  useHighlight(box, page.text('q'));
  const f = { ...level.pfBase, ...page.filters };
  const n = useQuery({ queryKey: ['idash', 'level-page', e, f], placeholderData: keepPreviousData, staleTime: 20_000, retry: 1, queryFn: () => pageCount(e, f) });
  const all = useQuery({ queryKey: ['idash', 'level-page', e, 'all'], staleTime: 60_000, retry: 1, queryFn: () => pageCount(e, { ...level.pfBase }) });
  return (
    <div ref={box} className="flex min-w-0 flex-col gap-1.5">
      <SmartSearch entity={e as EntityKey} value={s} onChange={setS} chips={false} placeholder={`Search ${level.scope}…`} className="min-w-0">
        {!level.noCount && <button type="button" className={countBtn} aria-live="polite" data-level-count={n.data ?? ''} data-level-total={all.data ?? ''} data-level-drill="drawer" data-level-page={e}
          onClick={() => drill.open({ entity: e, filters: f })} title={`Open the ${(n.data ?? 0).toLocaleString()} ${nounOf(e)} the cards count`}>
          {n.data != null ? <><b className="font-semibold text-[#0F172A]">{n.data.toLocaleString()}</b>{page.active && all.data != null ? ` of ${all.data.toLocaleString()}` : ''}</> : '…'} {nounOf(e)}
        </button>}
      </SmartSearch>
      {level.chips && <PageChips entity={e as EntityKey} label="Every card filtered by" />}
    </div>
  );
}

// ---------------------------------------------------------------- records: the module's records, from the search engine

const PAGE = 50;
// types the engine finds by name only (backend global_search/data.py SIMPLE + the Help Desk): no Explore list, so the grouped search lists them
const PALETTE_ONLY = ['cis_rules', 'reports', 'users', 'departments', 'teams', 'tickets'];
type Tile = { el: HTMLElement; title: string };

function RecordsBar({ level, base }: { level: Level; base: string }) {
  const router = useRouter();
  const url = useUrlFilters('ls');
  const [text, setText, q] = useLsText(url);
  const cat = useFilterCatalogue().data;
  const types = level.types ?? [];
  const page = useUrlFilters('pf');
  const pfE = level.pf;
  // a dashboard: the Filters are the page cross-filter (?pf.*) every card follows; elsewhere they narrow the bar's results (?ls.f.*)
  const picks = useMemo<Picks>(() => ({
    types: url.list('t').filter((t) => types.includes(t)),
    f: pfE ? carry(pfE, page.filters, (k) => k).f : Object.fromEntries(Object.entries(url.filters).filter(([k]) => k.startsWith('f.')).map(([k, v]) => [k.slice(2), v])),
  }), [url, types, pfE, page.filters]);
  const setPicks = (p: Picks) => {
    if (!pfE) { url.replaceAll({ ...(q ? { q } : {}), ...(url.filters.a ? { a: url.filters.a } : {}), ...(p.types.length ? { t: p.types.join(',') } : {}), ...Object.fromEntries(Object.entries(p.f).map(([k, v]) => [`f.${k}`, v])) }); return; }
    const next = registerFilters(pfE, p.f, cat).filters;
    updateUrl((u) => {
      const cur = readNs(u, 'pf');
      for (const k of carriedKeys(pfE)) delete cur[k];
      writeNs(u, 'pf', { ...cur, ...next });
      if (p.types.length) u.set('ls.t', p.types.join(',')); else u.delete('ls.t');
    }, 'push');
  };
  const [panel, setPanel] = useState(false);
  const [open, setOpen] = useState(true);
  const [limit, setLimit] = useState(PAGE);
  const box = useRef<HTMLDivElement>(null);
  // Enter applies the text to the page: the cards' filter on a dashboard (?pf.q), else the page's applied search (?ls.a)
  const applied = pfE ? page.text('q') : url.text('a');
  const input = useRef<HTMLInputElement>(null);
  const skipOpen = useRef<string | null>(null);     // Enter closes the quick-jump list; the URL change it makes must not reopen it
  const applyText = (raw: string) => {
    const t = raw.trim();
    if (t !== q.trim()) skipOpen.current = t;
    updateUrl((u) => {
      const k = pfE ? 'pf.q' : 'ls.a';
      if (t) { u.set(k, t); u.set('ls.q', t); } else { u.delete(k); u.delete('ls.q'); }
    }, 'push');
    if (!t) setText('');
    setOpen(false); setPanel(false);
  };
  useHighlight(input, applied);
  const pageF = useMemo(() => ({ ...level.pfBase, ...page.filters }), [level.pfBase, page.filters]);
  const pageN = useQuery({ queryKey: ['idash', 'level-page', pfE, pageF], enabled: !!pfE, placeholderData: keepPreviousData, staleTime: 20_000, retry: 1, queryFn: () => pageCount(pfE!, pageF) });
  const pageAll = useQuery({ queryKey: ['idash', 'level-page', pfE, 'all'], enabled: !!pfE, staleTime: 60_000, retry: 1, queryFn: () => pageCount(pfE!, { ...level.pfBase }) });

  const quals = qualifiers(picks.f, cat);
  const typed = q.trim();
  const active = typed.length >= 2 || !!quals || picks.types.length > 0;
  const one = (picks.types.length === 1 ? picks.types : types.length === 1 ? types : null)?.filter((t) => !PALETTE_ONLY.includes(t))[0];      // one record type = a full, paged list
  const scopeTypes = picks.types.length ? picks.types : types;
  const query = [typed.length >= 2 ? typed : '', quals].filter(Boolean).join(' ');
  const list = useQuery({
    queryKey: ['idash', 'level', level.id, base, one, query, limit], enabled: active && !!one, placeholderData: keepPreviousData, retry: false, staleTime: 20_000,
    queryFn: ({ signal }) => explore({ q: `type:${one} ${base} ${query}`.trim(), limit, extras: false }, signal),
  });
  const groups = useQuery({
    queryKey: ['idash', 'level-g', level.id, scopeTypes.join(), query], enabled: active && !one && query.length >= 2, placeholderData: keepPreviousData, retry: false, staleTime: 20_000,
    queryFn: ({ signal }) => globalSearch(query, scopeTypes.join(','), signal, 8),
  });
  const all = useQuery({     // M of "N of M": the same basis without the text and the filters
    queryKey: ['idash', 'level-all', level.id, base, one], enabled: !!one && !!base, staleTime: 60_000, retry: false,
    queryFn: ({ signal }) => explore({ q: `type:${one} ${base}`, limit: 1, extras: false }, signal),
  });
  const total = base && one ? all.data?.total : cat ? scopeTypes.reduce((n, t) => n + (cat.types.find((x) => x.key === t)?.total ?? 0), 0) : undefined;
  const res = one ? list : groups;
  const sections: { key: string; label: string; total: number; hits: Hit[] }[] = !active ? [] : one
    ? (list.data ? [{ key: one, label: cat?.types.find((t) => t.key === one)?.heading ?? list.data.counting, total: list.data.total, hits: list.data.rows }] : [])
    : (groups.data?.groups ?? []).map((g) => ({ key: g.key, label: cat?.types.find((t) => t.key === g.key)?.heading ?? g.label, total: g.total, hits: g.hits }));
  const n = active && res.data ? sections.reduce((s, x) => s + x.total, 0) : undefined;
  // the number is a control: one record type -> the drill drawer with the same Explore query (drawer total = this number);
  // several types -> the grouped matches under the bar
  const drill = useDrill();
  // the scope (type, pinned record, picked filters) is a hidden basis; the typed words go in the drawer's search box
  const words = n != null && typed.length >= 2 ? typed : '';
  const plainWords = !/[():"<>=\\]/.test(words);                  // the drawer box takes plain words only
  const drillQuery = one ? `type:${one} ${base} ${n != null ? quals ?? '' : ''} ${plainWords ? '' : words}`.replace(/\s+/g, ' ').trim() : '';
  const openCount = () => {
    if (!drillQuery) { setOpen(true); box.current?.scrollIntoView({ block: 'nearest' }); return; }
    const noun = level.noun ?? 'records';
    drill.open({ entity: 'searchResults', filters: { query: drillQuery }, title: `${noun.charAt(0).toUpperCase()}${noun.slice(1)}${words ? ` matching "${words}"` : ''}` });
    if (words && plainWords) updateUrl((p) => p.set('d.q', words), 'replace');
  };
  const shown = sections.reduce((s, x) => s + x.hits.length, 0);

  // tiles and metrics of the page whose title matches the text: a click shows the tile and opens its records
  const [tiles, setTiles] = useState<Tile[]>([]);
  useEffect(() => {
    const main = box.current?.closest('main');
    const words = typed.toLowerCase().split(/\s+/).filter(Boolean);
    if (!main || typed.length < 2) { setTiles([]); return; }
    const seen = new Set<string>();
    setTiles(Array.from(main.querySelectorAll<HTMLElement>('[data-tile]')).map((el) => ({ el, title: (el.getAttribute('data-tile-title') || el.getAttribute('aria-label') || el.querySelector('h2,h3,h4')?.textContent || '').trim() }))
      .filter((t) => t.title && words.every((w) => t.title.toLowerCase().includes(w)) && !seen.has(t.title) && !!seen.add(t.title)).slice(0, 6));
  }, [typed]);
  const showTile = (t: Tile) => {
    setOpen(false);
    t.el.scrollIntoView({ block: 'center', behavior: 'smooth' });
    t.el.style.outline = '2px solid #005B96'; t.el.style.outlineOffset = '2px';
    window.setTimeout(() => { t.el.style.outline = ''; t.el.style.outlineOffset = ''; }, 2200);
    t.el.querySelector<HTMLElement>('[data-drill]')?.click();          // its headline number opens the records behind it
  };

  useEffect(() => {
    const away = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) { setOpen(false); setPanel(false); } };
    window.addEventListener('mousedown', away);
    return () => window.removeEventListener('mousedown', away);
  }, []);
  useEffect(() => {
    setLimit(PAGE);
    if (skipOpen.current != null && skipOpen.current === typed) { skipOpen.current = null; return; }
    setOpen(true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query, one]);
  const results = open && !panel && (active || tiles.length > 0);

  return (
    <div ref={box} className="flex min-w-0 flex-col gap-1.5" onKeyDown={(e) => { if (e.key === 'Escape' && (results || panel)) { e.stopPropagation(); setOpen(false); setPanel(false); } }}>
      <div className="flex min-w-0 items-center gap-1.5">
        <label className="relative min-w-[160px] flex-1">
          <span className="sr-only">Search {level.scope}</span>
          {res.isFetching ? <Loader2 size={14} aria-hidden className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 animate-spin text-[#005B96]" /> : <Search size={14} aria-hidden className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-[#94A3B8]" />}
          <input ref={input} type="search" value={text} onChange={(e) => setText(e.target.value)} onFocus={() => setOpen(true)} placeholder={`Search ${level.scope}…`} data-level-input className={inputCls}
            onKeyDown={(e) => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) { e.preventDefault(); applyText(text); } }}
            title={pfE ? 'Press Enter to filter every card on this page by this text; the list below is a quick jump' : 'Press Enter to apply this search to the page; the list below is a quick jump'} />
          {text && <button type="button" aria-label="Clear search" onClick={() => (applied ? applyText('') : setText(''))} className="absolute right-1.5 top-1/2 grid h-5 w-5 -translate-y-1/2 cursor-pointer place-items-center rounded border-0 bg-transparent text-[#94A3B8] hover:text-[#0F172A]"><X size={13} /></button>}
        </label>
        {!level.textOnly && <FilterButton open={panel} n={pickCount(picks)} onClick={() => setPanel((o) => !o)} />}
        {level.textOnly || level.noCount ? null : pfE ? (
          <button type="button" className={countBtn} aria-live="polite" data-level-count={pageN.data ?? ''} data-level-total={pageAll.data ?? ''} data-level-drill="drawer" data-level-page={pfE}
            onClick={() => drill.open({ entity: pfE, filters: pageF, title: `${nounOf(pfE)[0].toUpperCase()}${nounOf(pfE).slice(1)}${page.active ? ' under the page search and filters' : ''}` })}
            title={`Open the ${(pageN.data ?? 0).toLocaleString()} ${nounOf(pfE)} the cards count${page.active ? ', under the page search and filters' : ''}`}>
            {pageN.data != null ? <><b className="font-semibold text-[#0F172A]">{pageN.data.toLocaleString()}</b>{page.active && pageAll.data != null ? ` of ${pageAll.data.toLocaleString()}` : ''}</> : '…'} {nounOf(pfE)}
          </button>
        ) : (
        <button type="button" className={countBtn} aria-live="polite" data-level-count={n ?? total ?? ''} data-level-total={total ?? ''} data-level-rows={shown}
          data-level-drill={drillQuery ? 'drawer' : 'list'} onClick={openCount}
          title={drillQuery ? `Open the ${(n ?? total ?? 0).toLocaleString()} ${level.noun ?? 'records'} in a drawer` : 'Show the matches below the bar, grouped by record type'}>
          {n != null ? <><b className="font-semibold text-[#0F172A]">{n.toLocaleString()}</b>{total != null ? ` of ${total.toLocaleString()}` : ''}</> : total != null ? <b className="font-semibold text-[#0F172A]">{total.toLocaleString()}</b> : '…'} {level.noun ?? 'records'}
        </button>
        )}
      </div>
      {((pfE ? picks.types.length > 0 || (!!level.chips && page.active) : pickCount(picks) > 0 || !!applied) || (typed.length >= 2 && typed !== applied) || (!pfE && typed.length >= 2)) && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          {pfE ? (
            <>
              {/* the page filter's own chips ("Search: …", "Severity: …") float at the top of the page (FilterChips floating) */}
              {picks.types.length > 0 && <FilterChips cat={cat} picks={{ types: picks.types, f: {} }} onChange={(p) => setPicks({ ...picks, types: p.types })} />}
              {level.chips && <PageChips entity={pfE as EntityKey} label="Every card filtered by" />}
            </>
          ) : (
            <>
              <SearchChip text={applied} onRemove={() => applyText('')} />
              <FilterChips cat={cat} picks={picks} onChange={setPicks} />
            </>
          )}
          {typed.length >= 2 && typed !== applied && <span className="text-[11px] text-[#94A3B8]" data-enter-hint>Press Enter to {pfE ? 'filter the cards by' : 'apply'} “{typed}”</span>}
          <Everywhere text={text} picks={picks} from={level.scope} />
        </div>
      )}
      {panel && <FiltersPanel cat={cat} picks={picks} onChange={setPicks} typeKeys={types} only={pfE ? reachingKeys(pfE) : undefined} className="absolute left-0 right-0 top-full z-[40] mt-1 max-h-[52vh] rounded-[12px] border border-[#E2E5EC] bg-white p-3 shadow-[0_14px_36px_-10px_rgba(15,23,42,.30)]" />}
      {results && (
        <div data-level-results className="absolute left-0 right-0 top-full z-[40] mt-1 max-h-[58vh] overflow-y-auto rounded-[12px] border border-[#E2E5EC] bg-white py-1 text-[12.5px] text-[#0F172A] shadow-[0_14px_36px_-10px_rgba(15,23,42,.30)]">
          {res.isError && <p role="alert" className="m-0 px-3 py-2 text-[#B45309]">{searchError(res.error)}</p>}
          {tiles.length > 0 && (
            <div data-level-tiles={tiles.length}>
              <p className="m-0 px-3 pb-1 pt-1.5 text-[11.5px] font-semibold text-[#334155]">Tiles on this page — <b className="tabular-nums">{tiles.length}</b></p>
              {tiles.map((t) => (
                <button key={t.title} type="button" onClick={() => showTile(t)} data-level-tile={t.title} title="Show this tile and open the records behind its number"
                  className="flex min-h-[30px] w-full cursor-pointer items-center gap-2.5 border-0 bg-transparent px-3 py-1 text-left hover:bg-[#EFF5FA] outline-none focus-visible:bg-[#EFF5FA]"><LayoutGrid size={13} className="shrink-0 text-[#64748B]" aria-hidden /><span className="truncate font-medium">{t.title}</span></button>
              ))}
            </div>
          )}
          {sections.map((s) => {
            const inside = insideLink(s.key, typed.length >= 2 ? typed : '', picks, cat);
            return (
              <div key={s.key} data-level-group={s.key} data-group-total={s.total}>
                <p className="m-0 flex items-center gap-2.5 px-3 pb-1 pt-1.5 text-[11.5px] font-semibold text-[#334155]">
                  <span>{s.label} — <b className="tabular-nums text-[#0F172A]">{s.total.toLocaleString()}</b></span><span className="ml-auto" />
                  {inside && !base && <button type="button" className={link} data-open-register={inside.href} onClick={() => router.push(inside.href)}
                    title={`Open all ${s.total.toLocaleString()} in ${inside.name}, with this search${inside.dropped.length ? `. Not applied there: ${inside.dropped.join(', ')}` : ''}`}>Open all in {inside.name}</button>}
                </p>
                {s.hits.map((h) => (
                  <button key={`${s.key}:${h.id}`} type="button" onClick={() => router.push(h.href)} data-level-row={h.id}
                    className="flex min-h-[34px] w-full cursor-pointer items-center gap-2.5 border-0 bg-transparent px-3 py-1 text-left hover:bg-[#EFF5FA] outline-none focus-visible:bg-[#EFF5FA]">
                    <span aria-hidden className="h-2 w-2 shrink-0 rounded-full" style={{ background: h.sev ? SEV[sevOf(h.sev)].c : '#CBD5E1' }} />
                    <span className="min-w-0 flex-1"><span className="block truncate font-medium">{h.title}</span>{h.subtitle && <span className="block truncate text-[11px] text-[#64748B]">{h.subtitle}</span>}</span>
                  </button>
                ))}
                {one && s.hits.length < s.total && <div className="px-3 py-1.5"><button type="button" className={link} onClick={() => setLimit((x) => x + PAGE * 4)} data-level-more>Show more ({s.hits.length.toLocaleString()} of {s.total.toLocaleString()} shown)</button></div>}
              </div>
            );
          })}
          {active && res.data && !sections.length && !tiles.length && <p className="m-0 px-3 py-2 text-[#64748B]" data-level-empty>Nothing in {level.scope} matches. <button type="button" className={link} onClick={() => { setText(''); setPicks({ types: [], f: {} }); }}>Clear search and filters</button></p>}
          {active && !one && query.length < 2 && <p className="m-0 px-3 py-2 text-[#64748B]">Type at least two letters, or pick a filter.</p>}
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- rows / adopt: the rows listed on the page

const slug = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');
type Col = { i: number; key: string; label: string; values: string[] };

function RowsBar({ level, foreign, tick }: { level: Level; foreign: HTMLInputElement | null; tick: number }) {
  const url = useUrlFilters('ls');
  const [own, setOwn, q] = useLsText(url);
  const [theirs, setTheirs] = useState(foreign?.value || q);   // start from ?ls.q, or the first sync below would erase it before it reaches the box
  const [menu, setMenu] = useState(false);
  const [cols, setCols] = useState<Col[]>([]);
  const [n, setN] = useState<[number, number]>([0, 0]);
  const box = useRef<HTMLDivElement>(null);
  const most = useRef(0);
  const picked = useMemo(() => Object.fromEntries(Object.entries(url.filters).filter(([k]) => k.startsWith('c.')).map(([k, v]) => [k.slice(2), v.split('|')])) as Record<string, string[]>, [url.filters]);
  const text = foreign ? theirs : q;
  useHighlight(box, text.trim());
  const typeInto = (v: string) => {   // the page's own box: React sees a real input event
    if (!foreign) return;
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(foreign, v);
    foreign.dispatchEvent(new Event('input', { bubbles: true }));
  };
  const clearSearch = () => { if (foreign) typeInto(''); else { setOwn(''); url.set('q', null, 'push'); } };

  // adopt: follow the page's own box; a link that carries ?ls.q types it there (React sees a real input event)
  useEffect(() => {
    if (!foreign) return;
    const on = () => setTheirs(foreign.value);
    foreign.addEventListener('input', on);
    if (q && foreign.value !== q) typeInto(q);
    on();
    return () => foreign.removeEventListener('input', on);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [foreign]);
  // the page's box -> ?ls.q once typing pauses (a URL change mid-typing made the register drop keystrokes); Enter writes at once
  useEffect(() => {
    if (!foreign) return;
    const write = () => { written.current = theirs; url.set('q', theirs || null, q ? 'replace' : 'push'); };
    const t = window.setTimeout(write, 700);
    const onEnter = (e: KeyboardEvent) => { if (e.key === 'Enter') { window.clearTimeout(t); write(); } };
    foreign.addEventListener('keydown', onEnter);
    return () => { window.clearTimeout(t); foreign.removeEventListener('keydown', onEnter); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [theirs, foreign]);
  // Back / Forward: the box follows the URL
  const written = useRef<string | null>(null);
  useEffect(() => { if (foreign && q !== written.current && q !== foreign.value) typeInto(q); written.current = null; /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [q]);

  const apply = useCallback(() => {
    const main = box.current?.closest('main');
    if (!main) return;
    const rows = listRows(main, level.rows);
    const head = rows[0]?.closest('table')?.tHead?.rows[0];
    const next: Col[] = [];
    Array.from(head?.cells ?? []).forEach((th, i) => {
      const label = (th.textContent ?? '').trim();
      const values = Array.from(new Set(rows.map((r) => (r.children[i]?.textContent ?? '').trim()).filter((v) => v && v.length <= 40)));
      if (label && values.length >= 2 && values.length <= 12 && values.length < rows.length) next.push({ i, key: slug(label), label, values: values.sort((a, b) => a.localeCompare(b, undefined, { numeric: true })) });
    });
    setCols((cur) => (JSON.stringify(cur) === JSON.stringify(next) ? cur : next));
    const words = foreign ? [] : q.toLowerCase().split(/\s+/).filter(Boolean);       // adopt: the page filters by its own text
    let left = 0;
    for (const r of rows) {
      const hay = words.length ? (r.textContent ?? '').toLowerCase() : '';
      const ok = words.every((w) => hay.includes(w)) && next.every((c) => !picked[c.key]?.length || picked[c.key].includes((r.children[c.i]?.textContent ?? '').trim()));
      if (ok) { r.removeAttribute(HIDE); left += 1; } else r.setAttribute(HIDE, '');
    }
    const active = !!text.trim() || Object.keys(picked).length > 0;
    if (!active) most.current = rows.length; else most.current = Math.max(most.current, rows.length);
    setN((cur) => (cur[0] === left && cur[1] === most.current ? cur : [left, most.current]));
  }, [level.rows, foreign, q, picked, text]);
  useEffect(() => { apply(); }, [apply, tick]);
  // page-local list: the count scrolls to the rows it counts and flashes them
  const showRows = () => {
    const main = box.current?.closest('main');
    const first = main ? listRows(main, level.rows).find((r) => !r.hasAttribute(HIDE)) : undefined;
    const el = (first?.closest('table') as HTMLElement | null) ?? first ?? foreign;
    if (!el) return;
    el.scrollIntoView({ behavior: 'smooth', block: 'center' });
    el.style.outline = '2px solid #005B96'; el.style.outlineOffset = '2px';
    window.setTimeout(() => { el.style.outline = ''; el.style.outlineOffset = ''; }, 1600);
  };
  useEffect(() => () => { document.querySelectorAll(`[${HIDE}]`).forEach((r) => r.removeAttribute(HIDE)); }, []);
  useEffect(() => {
    const away = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) setMenu(false); };
    window.addEventListener('mousedown', away);
    return () => window.removeEventListener('mousedown', away);
  }, []);

  const flip = (c: Col, v: string) => { const cur = picked[c.key] ?? []; const nx = cur.includes(v) ? cur.filter((x) => x !== v) : [...cur, v]; url.set(`c.${c.key}`, nx.length ? nx.join('|') : null); };
  const nPicked = Object.keys(picked).length;
  const chip = 'inline-flex max-w-full items-center gap-1 rounded-full border border-[#C9DCEA] bg-[#EFF5FA] py-[2px] pl-2.5 pr-1 text-[11.5px] font-medium text-[#014A81]';
  return (
    <div ref={box} className="flex min-w-0 flex-col gap-1.5">
      <div className="flex min-w-0 items-center gap-1.5">
        {foreign ? (
          <span className="min-w-0 flex-1 truncate text-[11.5px] text-[#64748B]" data-level-adopted>The search box below searches <b className="font-semibold text-[#334155]">{level.scope}</b>.</span>
        ) : (
          <label className="relative min-w-[160px] flex-1">
            <span className="sr-only">Search {level.scope}</span>
            <Search size={14} aria-hidden className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-[#94A3B8]" />
            <input type="search" value={own} onChange={(e) => setOwn(e.target.value)} placeholder={`Search ${level.scope}…`} data-level-input className={inputCls}
              onKeyDown={(e) => {
                if (e.key === 'Escape' && own) { e.stopPropagation(); setOwn(''); }
                if (e.key === 'Enter' && !e.nativeEvent.isComposing) { e.preventDefault(); url.set('q', own.trim() || null, q ? 'replace' : 'push'); }   // apply now (typing applies after a pause)
              }} title="The rows below filter as you type; Enter applies it at once" />
            {own && <button type="button" aria-label="Clear search" onClick={() => setOwn('')} className="absolute right-1.5 top-1/2 grid h-5 w-5 -translate-y-1/2 cursor-pointer place-items-center rounded border-0 bg-transparent text-[#94A3B8] hover:text-[#0F172A]"><X size={13} /></button>}
          </label>
        )}
        <span className="relative shrink-0">
          <FilterButton open={menu} n={nPicked} onClick={() => setMenu((o) => !o)} />
          {menu && (
            <div role="dialog" aria-label="Filter the rows" data-level-colfilters className="absolute right-0 top-[calc(100%+6px)] z-[40] max-h-[52vh] w-[340px] max-w-[calc(100vw-32px)] overflow-y-auto rounded-[12px] border border-[#E2E5EC] bg-white p-2 text-[12px] shadow-[0_14px_36px_-10px_rgba(15,23,42,.30)]">
              {!cols.length && <p className="m-0 px-1.5 py-1 text-[#64748B]">No column of this list holds a small set of values to filter on. Use the search text.</p>}
              {cols.map((c) => (
                <div key={c.key} className="pb-1.5" data-col={c.key}>
                  <p className="m-0 px-1.5 pb-0.5 pt-1 text-[10.5px] font-semibold uppercase tracking-[.05em] text-[#64748B]">{c.label}</p>
                  {c.values.map((v) => { const on = !!picked[c.key]?.includes(v); return (
                    <button key={v} type="button" role="menuitemcheckbox" aria-checked={on} onClick={() => flip(c, v)} data-col-value={v}
                      className="flex w-full cursor-pointer items-center gap-2 rounded-[7px] border-0 bg-transparent px-1.5 py-[4px] text-left text-[12px] text-[#0F172A] hover:bg-[#F2F6FA] outline-none focus-visible:bg-[#EAF2F8]">
                      <span className={`grid h-[15px] w-[15px] shrink-0 place-items-center rounded-[4px] border ${on ? 'border-[#005B96] bg-[#005B96] text-white' : 'border-[#CBD5E1] bg-white'}`}>{on && <Check size={11} />}</span><span className="truncate">{v}</span>
                    </button>
                  ); })}
                </div>
              ))}
            </div>
          )}
        </span>
        <button type="button" className={countBtn} aria-live="polite" data-level-count={n[0]} data-level-total={n[1]} data-level-drill="list" onClick={showRows}
          title="These rows are listed on this page (no record type to open in a drawer): click to scroll to them">
          <b className="font-semibold text-[#0F172A]">{n[0].toLocaleString()}</b> of {n[1].toLocaleString()} rows
        </button>
      </div>
      {(nPicked > 0 || text.trim().length >= 1) && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <SearchChip text={text.trim()} onRemove={clearSearch} />
          {nPicked > 0 && (
            <span className="flex min-w-0 flex-wrap items-center gap-1.5" data-filter-chips>
              {Object.entries(picked).map(([k, vs]) => (
                <span key={k} className={chip} data-chip={k}><span className="truncate">{cols.find((c) => c.key === k)?.label ?? k}: {vs.join(', ')}</span>
                  <button type="button" aria-label="Remove filter" onClick={() => url.set(`c.${k}`, null)} className="grid h-4 w-4 cursor-pointer place-items-center rounded-full border-0 bg-transparent text-[#014A81] hover:bg-[#D5E4F0]"><X size={11} /></button></span>
              ))}
              <button type="button" onClick={() => url.replaceAll(q ? { q } : {})} className="cursor-pointer border-0 bg-transparent px-1 text-[11.5px] font-medium text-[#64748B] hover:text-[#0F172A] hover:underline">Clear all</button>
            </span>
          )}
          {level.types && text.trim().length >= 2 && (
            <button type="button" className={link} data-search-module onClick={() => openEverywhere({ q: plainText(text), picks: { types: level.types!, f: {} }, from: level.scope })}
              title={`Search every record of ${level.module}, not only the rows listed here`}>Search all of {level.module} for “{text.trim()}”</button>
          )}
          <Everywhere text={text} from={level.scope} dropped={Object.keys(picked).map((k) => cols.find((c) => c.key === k)?.label ?? k)} />
        </div>
      )}
    </div>
  );
}
