'use client';

/**
 * Global search: the field in the header and the command palette behind it.
 *
 *   Ctrl/⌘+K (or `/` when no page search takes it) opens · ↑/↓ move · Enter opens · Ctrl+Enter new tab ·
 *   → steps into a result's relations (←/→ move, Enter opens) · Tab moves through the controls (focus stays
 *   inside the dialog) · Esc closes. The page behind is dimmed and blurred; a click outside closes.
 *
 * "Filters" is the plain-language way to narrow: what to search (record types) and severity, status, asset
 * type, criticality, department, owner, OS, internal/external, exploitable/KEV, first/last seen — all from the
 * tenant's own data with counts (FiltersPanel). The picks become qualifiers for the same parser; typing
 * qualifiers by hand stays possible behind "Advanced".
 *
 * One request (GET /search/global) returns every module the user may view, grouped with totals; each
 * hit carries its relations as counts. Help Desk tickets come from the Help Desk's own list API.
 * Product pages come from the sidebar links, so the palette offers exactly the pages the user can open.
 * Guide: docs/interactive/SEARCH.md
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { usePathname, useRouter } from 'next/navigation';
import { keepPreviousData, useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowRight, Bookmark, Clock, Compass, CornerDownLeft, Loader2, Search, Star, X } from 'lucide-react';
import { getEntity } from '@/components/interactive';
import { GLOBAL_SEARCH_EVENT, Mark } from '@/components/interactive';
import { savedViewsApi } from '@/lib/interactive/api';
import { exploreHref, globalSearch, searchError, searchSchema, searchTickets, warmSearch, type Hit, type Relation } from '@/lib/interactive/search-api';
import { SEV, sevOf } from '@/lib/interactive/tokens';
import { NO_PICKS, leftOut, qualifiers, registerFilters, type EverywhereDetail, type FilterCatalogue, type Picks } from '@/lib/interactive/searchFilters';
import { FilterButton, FilterChips, FiltersPanel, pickCount, useFilterCatalogue } from './FiltersPanel';
import { RelationChips, useOpenRelation } from './RelationChips';

const RECENT_KEY = 'idash.gsearch.recent';
const SAVED_SCOPE = 'global-search';
const IN_RE = /(^|\s)in:(\S+)/i;
const IN_ALIASES: Record<string, string[]> = {
  findings: ['vulnerabilities', 'vulns', 'vulnerability'], assets: ['inventory', 'systems'], hosts: ['discovery', 'hosts', 'devices'],
  packages: ['software'], pentest_runs: ['pentest', 'pentests'], cis_rules: ['cis', 'benchmarks'], tickets: ['helpdesk', 'tickets'],
  ai_items: ['ai', 'ai tools', 'aitools'],
};
/** "Search inside": the module page whose own search bar takes the text (and the filters it can apply). A page
 *  without a kit gives `href` (its search box's URL param); the global filters are not carried there. */
const INSIDE: Record<string, { kit?: string; name: string; reg?: 'findings' | 'assets'; href?: (q: string) => string }> = {
  ai_items: { name: 'Inventory > AI', href: (q) => `/assets?tab=ai${q ? `&c.aireg.q=${encodeURIComponent(q)}` : ''}` },
  assets: { kit: 'assets', name: 'Inventory', reg: 'assets' }, findings: { kit: 'findings', name: 'Vulnerabilities', reg: 'findings' }, cves: { kit: 'findings', name: 'Vulnerabilities' },
  advisories: { kit: 'advisories', name: 'Advisories' }, hosts: { kit: 'hosts', name: 'Discovery' }, agents: { kit: 'agents', name: 'Agents' },
  pentest_runs: { kit: 'pentestRuns', name: 'AI Pentest' }, pentest_findings: { kit: 'pentestFindings', name: 'AI Pentest' },
  cis_rules: { kit: 'cisRules', name: 'the CIS library' }, users: { kit: 'users', name: 'Users' }, reports: { kit: 'reports', name: 'Reports' },
};
export function insideLink(type: string, text: string, picks: Picks, cat: FilterCatalogue | undefined): { href: string; name: string; dropped: string[] } | null {
  const m = INSIDE[type], kit = m?.kit ? getEntity(m.kit) : undefined;
  if (m?.href) return { href: m.href(text), name: m.name, dropped: Object.keys(picks.f).map((k) => cat?.filters.find((d) => d.key === k)?.label ?? k) };
  if (!m || !kit?.implemented) return null;
  const r = m.reg ? registerFilters(m.reg, picks.f, cat) : { filters: {}, dropped: Object.keys(picks.f).map((k) => cat?.filters.find((d) => d.key === k)?.label ?? k) };
  const kitHref = kit.toRegisterUrl(r.filters, { q: text || undefined });
  // ?ls.q also reaches a page whose box is not URL-bound (the module strip types it there, e.g. the vulnerability register)
  const href = kitHref && text ? `${kitHref}${kitHref.includes('?') ? '&' : '?'}ls.q=${encodeURIComponent(text)}` : kitHref;
  return href ? { href, name: m.name, dropped: r.dropped } : null;
}

type Item =
  | { kind: 'hit'; id: string; hit: Hit }
  | { kind: 'link'; id: string; label: string; sub?: string; href: string; icon: 'page' | 'explore' }
  | { kind: 'text'; id: string; label: string; text: string; icon: 'recent' | 'saved'; savedId?: number; picks?: Picks };
type Section = { key: string; label: string; total?: number; allHref?: string; items: Item[]; type?: boolean };

const readRecent = (): string[] => {
  try { return (JSON.parse(localStorage.getItem(RECENT_KEY) || '[]') as string[]).filter((x) => typeof x === 'string').slice(0, 6); } catch { return []; }
};
const pushRecent = (text: string) => {
  const t = text.trim();
  if (t.length < 2) return;
  try { localStorage.setItem(RECENT_KEY, JSON.stringify([t, ...readRecent().filter((x) => x !== t)].slice(0, 6))); } catch { /* private mode: no history */ }
};
/** The pages the user can open = the links the sidebar rendered for them. */
const sidebarPages = (): { name: string; href: string }[] => {
  const seen = new Set<string>();
  return Array.from(document.querySelectorAll<HTMLAnchorElement>('aside a[href^="/"], nav a[href^="/"]'))
    .map((a) => ({ name: (a.textContent || a.getAttribute('aria-label') || a.title || '').trim(), href: a.getAttribute('href') || '' }))
    .filter((p) => p.name && p.href && !seen.has(p.href) && !!seen.add(p.href));
};
/** The plain words of a query (no qualifiers) — what gets highlighted in titles. */
const plainWords = (q: string) => q.split(/\s+/).filter((w) => w && !/^-?[a-z_]+(:|=|<|>|!=)/i.test(w)).join(' ');

/** The search field shown in the header on every page. Opens the palette. */
/**
 * The module-wise search bar: on a module's pages the header shows "in <module>" next to the global field.
 * It opens the same palette already scoped to that module (the scope chips / Tab / `in:<module>` still change it).
 * [path prefix, scope key of the palette, label]; the first match wins.
 */
const MODULES: [string, string, string][] = [
  ['/vulnerabilities', 'findings', 'Vulnerabilities'], ['/advisories', 'advisories', 'Advisories'], ['/asset-discovery', 'hosts', 'Discovery'],
  ['/assets', 'assets', 'Inventory'], ['/risk-posture', 'assets', 'Assets'], ['/licenses', 'packages', 'Software'], ['/compliance-plugins', 'cis_rules', 'CIS rules'],
  ['/pentest', 'pentest_runs', 'AI Pentest'], ['/reports', 'reports', 'Reports'], ['/admin/agents', 'agents', 'Agents'], ['/admin/users', 'users', 'Users'],
  ['/admin/teams', 'teams', 'Teams'], ['/admin/departments', 'departments', 'Departments'], ['/helpdesk', 'tickets', 'Help Desk'],
];

export default function GlobalSearch() {
  const [open, setOpen] = useState(false);
  const [preset, setPreset] = useState<EverywhereDetail | null>(null);
  const [seq, setSeq] = useState(0);
  const pathname = usePathname() ?? '';
  const mod = MODULES.find(([p]) => pathname === p || pathname.startsWith(`${p}/`));
  const mac = typeof navigator !== 'undefined' && /mac/i.test(navigator.platform);
  useEffect(() => {
    // detail.scope (optional) opens the palette inside one module
    // detail.q opens the palette with that text already searched in every module ("Search everywhere" from a value)
    const onEvent = (e: Event) => {
      e.preventDefault();
      const d = (e as CustomEvent<EverywhereDetail | null>).detail;
      setPreset(d ?? null); setSeq((n) => n + 1);
      setOpen((o) => (d?.q || d?.scope || d?.picks ? true : !o));
    };
    const onSlash = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null;
      if (e.key !== '/' || e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey) return;      // a page search took it
      if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable)) return;
      e.preventDefault();
      setOpen(true);
    };
    window.addEventListener(GLOBAL_SEARCH_EVENT, onEvent);
    window.addEventListener('keydown', onSlash);
    return () => { window.removeEventListener(GLOBAL_SEARCH_EVENT, onEvent); window.removeEventListener('keydown', onSlash); };
  }, []);
  return (
    <>
      <button
        type="button" onClick={() => setOpen(true)} data-global-search aria-haspopup="dialog" aria-keyshortcuts="Control+K"
        aria-label="Search everything (Ctrl+K)" title="Search every module (Ctrl+K)"
        className="hidden h-8 w-60 cursor-pointer items-center gap-2 rounded-md border border-[var(--color-border)] bg-[var(--color-surface)] px-2.5 text-left text-xs text-[var(--color-text-muted)] outline-none transition-colors hover:border-[#005B96] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#005B96] md:flex"
      >
        <Search size={13} aria-hidden />
        <span className="min-w-0 flex-1 truncate">Search everything…</span>
        <kbd className="rounded border border-[#E2E5EC] bg-[#F6F7FB] px-1 text-[10px] leading-[15px] text-[#64748B]">{mac ? '⌘K' : 'Ctrl K'}</kbd>
      </button>
      {mod && (
        <button type="button" onClick={() => { setPreset({ scope: mod[1] }); setOpen(true); }} data-module-search={mod[1]} aria-haspopup="dialog"
          aria-label={`Search only ${mod[2]}`} title={`Search only ${mod[2]} (the module of this page)`}
          className="ml-1.5 hidden h-8 shrink-0 cursor-pointer items-center gap-1.5 whitespace-nowrap rounded-md border border-[var(--color-border)] bg-[var(--color-surface)] px-2 text-xs text-[var(--color-text-muted)] outline-none transition-colors hover:border-[#005B96] hover:text-[#005B96] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#005B96] xl:inline-flex">
          <Search size={12} aria-hidden />in {mod[2]}
        </button>
      )}
      {open && createPortal(<Palette key={seq} preset={preset} onClose={() => { setOpen(false); setPreset(null); }} />, document.body)}
    </>
  );
}

function Palette({ onClose, preset }: { onClose: () => void; preset: EverywhereDetail | null }) {
  const initialQ = preset?.q ?? '';
  const router = useRouter();
  const pathname = usePathname();
  const qc = useQueryClient();
  const [q, setQ] = useState(initialQ);
  const [debounced, setDebounced] = useState(initialQ);
  const [picks, setPicks] = useState<Picks>(() => ({ types: preset?.picks?.types ?? (preset?.scope ? [preset.scope] : []), f: preset?.picks?.f ?? {} }));
  const [panel, setPanel] = useState(false);
  const [advanced, setAdvanced] = useState(false);
  const [carried, setCarried] = useState(preset?.dropped?.length ? preset : null);
  const dialog = useRef<HTMLDivElement>(null);
  const back = useRef<Element | null>(null);
  const [active, setActive] = useState(0);
  const [relFocus, setRelFocus] = useState(-1);
  const [recent, setRecent] = useState<string[]>([]);
  const [pages, setPages] = useState<{ name: string; href: string }[]>([]);
  const input = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const opened = useRef(pathname);

  useEffect(() => {
    back.current = document.activeElement;                       // focus returns to where the user was
    setRecent(readRecent()); setPages(sidebarPages()); input.current?.focus(); warmSearch();
    return () => { (back.current as HTMLElement | null)?.focus?.(); };
  }, []);
  useEffect(() => { if (pathname !== opened.current) onClose(); }, [pathname, onClose]);
  useEffect(() => { const t = setTimeout(() => setDebounced(q.replace(IN_RE, ' ').trim()), 160); return () => clearTimeout(t); }, [q]);
  const cat = useFilterCatalogue().data;
  const quals = qualifiers(picks.f, cat);
  const full = [debounced, quals].filter(Boolean).join(' ');             // what the parser gets: the typed text + the picked filters
  const ready = full.length >= 2;
  const plain = plainWords(debounced);
  const textOnly = debounced.length >= 2 && !quals && plain === debounced.replace(/\s+/g, ' ');
  const scope = picks.types.filter((t) => t !== 'tickets').join(',') || null;
  const wants = (t: string) => !picks.types.length || picks.types.includes(t);
  const onlyTickets = picks.types.length === 1 && picks.types[0] === 'tickets';

  const schema = useQuery({ queryKey: ['idash', 'search-schema'], queryFn: searchSchema, staleTime: 5 * 60_000 });
  const res = useQuery({
    queryKey: ['idash', 'gsearch', full, scope], enabled: ready && !onlyTickets, staleTime: 20_000, placeholderData: keepPreviousData, retry: false,
    queryFn: ({ signal }) => globalSearch(full, scope, signal),
  });
  const tickets = useQuery({
    queryKey: ['idash', 'gsearch-tickets', debounced], enabled: textOnly && wants('tickets'), staleTime: 20_000, retry: false,
    queryFn: ({ signal }) => searchTickets(debounced, signal),
  });
  const saved = useQuery({ queryKey: ['idash', 'saved-views', SAVED_SCOPE], queryFn: () => savedViewsApi.list(SAVED_SCOPE), staleTime: 30_000 });

  // `in:vulnerabilities`, `in:assets`, `in:tickets` typed in the bar = "What to search" (Advanced)
  const typedIn = q.match(IN_RE)?.[2]?.toLowerCase();
  useEffect(() => {
    if (!typedIn || !cat) return;
    const norm = (s: string) => s.toLowerCase().replace(/[\s_-]/g, '');
    const hit = cat.types.find((t) => [t.key, t.name, ...(IN_ALIASES[t.key] ?? [])].some((n) => norm(n) === norm(typedIn) || norm(n) === `${norm(typedIn)}s`));
    if (hit) setPicks((p) => ({ ...p, types: [hit.key] }));
  }, [typedIn, cat]);
  const hints = useMemo(() => {
    const out: string[] = [];
    for (const e of schema.data?.entities ?? []) for (const f of e.fields) if (f.hint && !out.includes(f.hint)) out.push(f.hint);
    return out.slice(0, 18);
  }, [schema.data]);

  const sections = useMemo<Section[]>(() => {
    if (!ready) {
      const out: Section[] = [];
      if (recent.length) out.push({ key: 'recent', label: 'Recent searches', items: recent.map((t, i) => ({ kind: 'text', id: `r${i}`, label: t, text: t, icon: 'recent' })) });
      if (saved.data?.length) out.push({ key: 'saved', label: 'Saved searches', items: saved.data.map((v) => ({ kind: 'text', id: `s${v.id}`, label: v.name, text: String((v.payload as { q?: unknown }).q ?? v.name), picks: (v.payload as { picks?: Picks }).picks, icon: 'saved', savedId: v.is_mine ? v.id : undefined })) });
      return out;
    }
    const out: Section[] = (onlyTickets ? [] : res.data?.groups ?? []).map((g) => ({
      key: g.key, label: cat?.types.find((t) => t.key === g.key)?.heading ?? g.label, total: g.total, allHref: g.q ? exploreHref(g.q) : undefined, type: true,
      items: g.hits.map((h) => ({ kind: 'hit', id: `${g.key}:${h.id}`, hit: h })),
    }));
    // Help Desk tickets are their own module: inside another module's scope they are not listed
    if (tickets.data?.length && textOnly && wants('tickets')) {
      out.push({ key: 'tickets', label: 'Help Desk tickets', total: tickets.data.length, allHref: '/helpdesk/tickets', type: true, items: tickets.data.slice(0, 6).map((t) => ({
        kind: 'hit', id: `tickets:${t.name}`,
        hit: { type: 'tickets', id: t.name, title: t.subject || `Ticket ${t.name}`, subtitle: [`#${t.name}`, t.process, t.status, t.priority].filter(Boolean).join(' · '), href: `/helpdesk/tickets/${encodeURIComponent(t.name)}`, relations: [] },
      })) });
    }
    if (!picks.types.length && textOnly) {
      const words = plain.toLowerCase().split(' ');
      const go = pages.filter((p) => words.every((w) => p.name.toLowerCase().includes(w))).slice(0, 5);
      if (go.length) out.push({ key: 'pages', label: 'Go to', items: go.map((p) => ({ kind: 'link', id: `p${p.href}`, label: p.name, sub: p.href, href: p.href, icon: 'page' })) });
    }
    // the scope chosen here travels to Explore: a scoped search opens Explore on that module's query
    const scoped = picks.types.length === 1 ? res.data?.groups.find((g) => g.key === picks.types[0])?.q : null;
    const exploreQ = scoped ?? full;
    if (!onlyTickets && (picks.types.length !== 1 || scoped)) out.push({ key: 'explore', label: 'Relate these records to other modules', items: [{ kind: 'link', id: 'explore', label: 'Open this search in Explore', sub: 'Same text and filters: relate modules, group, export', href: exploreHref(exploreQ), icon: 'explore' }] });
    return out;
  }, [ready, recent, saved.data, res.data, tickets.data, picks.types, onlyTickets, textOnly, plain, pages, full, cat]);
  const words = useMemo(() => Object.fromEntries((res.data?.groups ?? []).map((g) => [g.key, g.words])) as Record<string, string | undefined>, [res.data]);
  const flat = useMemo(() => sections.flatMap((s) => s.items), [sections]);
  const cur = flat[Math.min(active, flat.length - 1)];

  const [moved, setMoved] = useState(false);       // the arrow keys picked a result: Enter opens it; otherwise Enter opens the full list
  useEffect(() => { setActive(0); setRelFocus(-1); setMoved(false); }, [full, scope]);
  /** Enter with nothing picked: the module register when the search is scoped to one module, else Explore with every result. */
  const fullList = (): string | null => {
    if (!ready || onlyTickets) return null;
    if (picks.types.length === 1) {
      const inside = insideLink(picks.types[0], plain, picks, cat);
      if (inside && !inside.dropped.length) return inside.href;
      const g = res.data?.groups.find((x) => x.key === picks.types[0]);
      if (g?.q) return exploreHref(g.q);
    }
    return exploreHref(full);
  };
  useEffect(() => { list.current?.querySelector('[data-active="1"]')?.scrollIntoView({ block: 'nearest' }); }, [active, sections]);

  const go = useCallback((href: string, newTab = false) => {
    pushRecent(q);
    if (newTab) { window.open(href, '_blank', 'noopener'); return; }
    onClose();
    router.push(href);
  }, [q, onClose, router]);
  const openRelation = useOpenRelation(() => { pushRecent(q); onClose(); });
  const choose = (it: Item | undefined, newTab = false) => {
    if (!it) return;
    if (it.kind === 'text') { setQ(it.text); if (it.picks) setPicks(it.picks); input.current?.focus(); } else go(it.kind === 'hit' ? it.hit.href : it.href, newTab);
  };
  const curRels: Relation[] = cur?.kind === 'hit' ? cur.hit.relations.filter((r) => r.count > 0) : [];

  const onKey = (e: KeyboardEvent) => {
    const el = input.current, t = e.target as HTMLElement | null;
    const inControl = !!t && t !== el && (t.tagName === 'INPUT' || t.tagName === 'SELECT' || t.tagName === 'TEXTAREA');
    const onButton = !!t && t.tagName === 'BUTTON' && !!dialog.current?.contains(t);
    const atEnd = !!el && el.selectionStart === el.value.length && el.selectionEnd === el.value.length;
    if (e.key === 'Escape') { e.stopPropagation(); e.preventDefault(); if (panel) { setPanel(false); el?.focus(); } else onClose(); return; }
    if (e.key === 'Tab') {                                               // focus never leaves the dialog
      const f = Array.from(dialog.current?.querySelectorAll<HTMLElement>('input, select, button:not([tabindex="-1"]), a[href]') ?? []).filter((x) => !x.hasAttribute('disabled') && x.offsetParent !== null);
      if (!f.length) return;
      const i = f.indexOf(document.activeElement as HTMLElement);
      e.preventDefault();
      f[(i + (e.shiftKey ? f.length - 1 : 1) + (i < 0 && e.shiftKey ? 1 : 0)) % f.length].focus();
      return;
    }
    if (inControl) return;                                               // a date or "More" list in Filters keeps its own keys
    if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey && document.activeElement !== el && e.key !== ' ') el?.focus();   // typing always lands in the box
    if (onButton && (e.key === 'Enter' || e.key === ' ')) return;        // a focused button is pressed, not the result
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault(); setRelFocus(-1); setMoved(true);
      if (flat.length) setActive((a) => (Math.min(a, flat.length - 1) + (e.key === 'ArrowDown' ? 1 : flat.length - 1)) % flat.length);
    } else if (e.key === 'ArrowRight' && (relFocus >= 0 || atEnd) && curRels.length) {
      e.preventDefault(); setRelFocus((r) => Math.min(r + 1, curRels.length - 1));
    } else if (e.key === 'ArrowLeft' && relFocus >= 0) {
      e.preventDefault(); setRelFocus((r) => r - 1);
    } else if (e.key === 'Enter') {
      e.preventDefault();
      const all = !moved && relFocus < 0 && document.activeElement === el ? fullList() : null;
      if (all) go(all, e.ctrlKey || e.metaKey);
      else if (relFocus >= 0 && curRels[relFocus]) openRelation(curRels[relFocus]);
      else choose(cur, e.ctrlKey || e.metaKey);
    }
  };

  const isSaved = !!saved.data?.some((v) => (v.payload as { q?: unknown }).q === debounced && JSON.stringify((v.payload as { picks?: Picks }).picks ?? NO_PICKS) === JSON.stringify(picks));
  // Keys are read on the window while the palette is open: a click on a chip, the star or a delete button
  // moves the focus off the input (or onto a control that then disappears) and must not kill the keyboard.
  const keyRef = useRef(onKey);
  keyRef.current = onKey;
  useEffect(() => {
    const h = (e: KeyboardEvent) => { if (!e.isComposing) keyRef.current(e); };
    window.addEventListener('keydown', h, true);
    return () => window.removeEventListener('keydown', h, true);
  }, []);
  const save = async () => {
    input.current?.focus();
    if (isSaved) return;
    const words = cat?.filters.filter((d) => picks.f[d.key]).map((d) => d.label).join(', ');
    await savedViewsApi.create({ scope: SAVED_SCOPE, name: [debounced, words && `(${words})`].filter(Boolean).join(' ').slice(0, 120) || 'Filtered search', payload: { q: debounced, picks } });
    qc.invalidateQueries({ queryKey: ['idash', 'saved-views', SAVED_SCOPE] });
  };
  const unsave = async (id: number) => { await savedViewsApi.remove(id); qc.invalidateQueries({ queryKey: ['idash', 'saved-views', SAVED_SCOPE] }); };
  const busy = ready && (res.isFetching || tickets.isFetching);
  const nothing = ready && !busy && !res.isError && sections.every((s) => s.key === 'explore');
  // record types a picked filter cannot reach are left out of the results: say which, and why
  const out = cat ? Array.from(new Set(cat.filters.filter((d) => picks.f[d.key]).flatMap((d) => leftOut(d, cat, picks.types).map((t) => t.name)))) : [];
  const counts = ready ? Object.fromEntries([...(res.data?.groups ?? []).map((g) => [g.key, g.total]), ['tickets', tickets.data?.length]]) as Record<string, number | undefined> : undefined;
  const showOnly = (key: string) => { setPicks((p) => ({ ...p, types: [key] })); input.current?.focus(); };

  return (
    <div className="fixed inset-0 z-[120] flex justify-center bg-[rgba(15,23,42,.42)] px-4 pt-[7vh]" style={{ backdropFilter: 'blur(6px)', WebkitBackdropFilter: 'blur(6px)' }}
      onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }} data-global-palette>
      <div ref={dialog} role="dialog" aria-modal="true" aria-label="Search everything"
        className="flex h-fit max-h-[84vh] w-full max-w-[860px] flex-col overflow-hidden rounded-[14px] border border-[#E2E5EC] bg-white text-[12.5px] text-[#0F172A] shadow-[0_30px_80px_-20px_rgba(15,23,42,.45)]">
        <div className="flex shrink-0 items-center gap-2 border-b border-[#F1F3F7] px-3.5">
          {busy ? <Loader2 size={16} className="shrink-0 animate-spin text-[#005B96]" aria-hidden /> : <Search size={16} className="shrink-0 text-[#64748B]" aria-hidden />}
          <input ref={input} value={q} onChange={(e) => setQ(e.target.value)} spellCheck={false} autoComplete="off" maxLength={600}
            role="combobox" aria-expanded aria-controls="gsearch-list" aria-activedescendant={cur ? `gs-${cur.id}` : undefined} aria-label="Search every module"
            placeholder="Search assets, vulnerabilities, software, hosts, advisories, tickets…"
            className="h-[46px] min-w-0 flex-1 border-0 bg-transparent text-[14px] text-[#0F172A] outline-none placeholder:text-[#94A3B8]" />
          {ready && (
            <button type="button" onClick={save} aria-pressed={isSaved} tabIndex={-1} title={isSaved ? 'Saved' : 'Save this search'} aria-label={isSaved ? 'Search is saved' : 'Save this search'} data-save-search
              className={`grid h-7 w-7 shrink-0 cursor-pointer place-items-center rounded-md border-0 bg-transparent hover:bg-[#F2F6FA] ${isSaved ? 'text-[#B45309]' : 'text-[#64748B] hover:text-[#005B96]'}`}>
              <Star size={15} fill={isSaved ? 'currentColor' : 'none'} />
            </button>
          )}
          <kbd className="shrink-0 rounded border border-[#E2E5EC] bg-[#F6F7FB] px-1.5 text-[10px] leading-[16px] text-[#64748B]">Esc</kbd>
        </div>

        <div className="flex shrink-0 flex-wrap items-center gap-1.5 border-b border-[#F1F3F7] px-3 py-1.5" data-palette-toolbar>
          <FilterButton open={panel} n={pickCount(picks)} onClick={() => setPanel((o) => !o)} />
          <FilterChips cat={cat} picks={picks} onChange={setPicks} />
          {!pickCount(picks) && <span className="text-[11.5px] text-[#94A3B8]">Searching everything. Use Filters to choose what to search and narrow it.</span>}
          <button type="button" onClick={() => setAdvanced((o) => !o)} aria-expanded={advanced} data-advanced
            className="ml-auto cursor-pointer border-0 bg-transparent p-0 text-[11.5px] font-medium text-[#64748B] underline-offset-2 hover:text-[#005B96] hover:underline">Advanced</button>
        </div>
        {panel && <FiltersPanel cat={cat} picks={picks} onChange={setPicks} counts={counts} className="max-h-[44vh] shrink-0 border-b border-[#F1F3F7] bg-[#FCFDFE] px-3 py-2" />}
        {carried && (
          <p className="m-0 flex shrink-0 items-center gap-2 border-b border-[#F1F3F7] bg-[#FFFBEB] px-3 py-1.5 text-[11.5px] text-[#92400E]" data-carried>
            <span className="min-w-0 flex-1">From {carried.from ?? 'the page search'}: {carried.dropped!.join(', ')} {carried.dropped!.length === 1 ? 'is a filter' : 'are filters'} of that list only and {carried.dropped!.length === 1 ? 'is' : 'are'} not applied here.</span>
            <button type="button" aria-label="Dismiss" onClick={() => setCarried(null)} className="grid h-5 w-5 shrink-0 cursor-pointer place-items-center rounded border-0 bg-transparent text-[#92400E] hover:bg-[#FEF3C7]"><X size={12} /></button>
          </p>
        )}
        {advanced && (
          <div className="shrink-0 border-b border-[#F1F3F7] px-3 pb-2 pt-2" data-hints>
            <p className="m-0 pb-1.5 text-[11.5px] leading-[1.5] text-[#64748B]">
              You can also type a filter by hand as <b>name:value</b>. Click an example to add it to the search box. A CVE id, an IP address or network
              (10.0.4. · 10.0.4.0/24) and a MAC address are recognised on their own.
            </p>
            <div className="flex flex-wrap gap-1.5">
              {hints.map((h) => (
                <button key={h} type="button" tabIndex={-1} onClick={() => { setQ((v) => (v ? `${v.trim()} ${h}` : h)); input.current?.focus(); }}
                  className="cursor-pointer rounded-md border border-[#E2E5EC] bg-[#F6F7FB] px-1.5 py-[3px] font-mono text-[11.5px] text-[#334155] hover:border-[#005B96] hover:bg-[#EFF5FA]">{h}</button>
              ))}
            </div>
            <p className="m-0 pt-2 text-[11.5px] leading-[1.5] text-[#64748B]">
              Combine them: <code className="rounded bg-[#F6F7FB] px-1">os:&quot;Windows 11&quot; pkg:openssl&lt;3.0.8 sev:critical kev:yes</code> (Windows 11 assets with an old OpenSSL and a critical, known-exploited vulnerability)
              {' '}· <code className="rounded bg-[#F6F7FB] px-1">type:asset no:agents</code> (assets without an agent). The full reference is in Explore.
            </p>
          </div>
        )}

        <div ref={list} id="gsearch-list" role="listbox" aria-label="Results" className="min-h-0 flex-1 overflow-y-auto px-1.5 py-1.5">
          {res.isError && ready && <p role="alert" className="m-0 px-3 py-3 text-[#B45309]">{searchError(res.error)} <button type="button" className="cursor-pointer border-0 bg-transparent p-0 font-semibold text-[#005B96] underline" onClick={() => res.refetch()}>Retry</button></p>}
          {ready && !!res.data?.detected.length && (
            <p className="m-0 px-3 pb-1 pt-1.5 text-[11.5px] text-[#64748B]" data-detected>Recognised: {res.data.detected.map((d) => <span key={d.key + d.value} className="mr-1.5 rounded bg-[#EFF5FA] px-1 text-[#005B96]">{({ cve: 'CVE', ip: 'IP address', mac: 'MAC address' } as Record<string, string>)[d.key] ?? d.key} {d.value}</span>)}</p>
          )}
          {sections.map((s) => (
            <div key={s.key} data-group={s.key} data-group-total={s.total}>
              <div className="flex items-center gap-2.5 px-3 pb-1 pt-2 text-[11.5px] font-semibold text-[#334155]" data-group-head>
                <span title={words[s.key]}>{s.label}{s.total != null && <span className="font-normal text-[#64748B]"> — <b className="tabular-nums text-[#0F172A]">{s.total.toLocaleString()}</b></span>}</span>
                <span className="ml-auto" />
                {s.type && picks.types.join() !== s.key && (
                  <button type="button" tabIndex={-1} onClick={() => showOnly(s.key)} data-show-only={s.key} title={`Search only ${s.label.toLowerCase()}`} className={ghostBtn}>Show only these</button>
                )}
                {s.type && (() => { const l = insideLink(s.key, debounced, picks, cat); return l && (
                  <button type="button" tabIndex={-1} onClick={() => go(l.href)} data-search-inside={s.key} data-inside-href={l.href}
                    title={`Open ${l.name} with this search in its own search bar${l.dropped.length ? `. Not applied there: ${l.dropped.join(', ')}` : ''}`} className={ghostBtn}>Search inside {l.name}</button>
                ); })()}
                {s.allHref && s.total != null && s.total > s.items.length && (
                  <button type="button" tabIndex={-1} onClick={() => go(s.allHref!)} className={ghostBtn}>See all {s.total.toLocaleString()}</button>
                )}
              </div>
              {s.items.map((it) => (
                <Row key={it.id} it={it} on={(moved || !fullList()) && cur?.id === it.id} q={plain} relFocus={cur?.id === it.id ? relFocus : -1}
                  onHover={() => { setActive(flat.indexOf(it)); setRelFocus(-1); setMoved(true); }} onChoose={(newTab) => choose(it, newTab)} onRelation={openRelation} onUnsave={unsave} />
              ))}
            </div>
          ))}
          {nothing && <p className="m-0 px-3 py-3 text-[#64748B]" data-empty>No record matches{debounced ? <> “{debounced}”</> : null}{pickCount(picks) ? ' with these filters' : ''}. {pickCount(picks) > 0 && <button type="button" className="cursor-pointer border-0 bg-transparent p-0 font-semibold text-[#005B96] underline" onClick={() => setPicks(NO_PICKS)}>Clear the filters</button>}</p>}
          {ready && out.length > 0 && (
            <p className="m-0 px-3 pb-1 pt-2 text-[11px] text-[#94A3B8]" data-skipped>Left out, because a filter you picked does not apply to them: {out.join(', ')}.</p>
          )}
          {!ready && !sections.length && <p className="m-0 px-3 py-3 text-[12px] leading-[1.5] text-[#64748B]" data-start>Type a name, an IP address, a CVE, a software or service name, a user… Results come from every module, grouped by what they are. Use <b>Filters</b> to choose what to search and to narrow by severity, department, owner, operating system and more.</p>}
        </div>

        <div className="flex shrink-0 items-center gap-3 border-t border-[#F1F3F7] bg-[#FAFBFC] px-3.5 py-1.5 text-[11px] text-[#64748B]">
          <span><Key>↑</Key><Key>↓</Key> pick a result</span><span data-enter-hint><Key><CornerDownLeft size={10} /></Key> {fullList() && !moved ? (picks.types.length === 1 ? 'open all in the module' : 'open all results in Explore') : 'open'}</span><span><Key>Ctrl</Key><Key><CornerDownLeft size={10} /></Key> new tab</span>
          <span><Key>→</Key> related records</span><span><Key>Esc</Key> close</span>
          {ready && res.data && <span className="ml-auto tabular-nums" data-took={res.data.took_ms}>{res.data.took_ms} ms</span>}
        </div>
      </div>
    </div>
  );
}

const ghostBtn = 'cursor-pointer whitespace-nowrap border-0 bg-transparent p-0 text-[11px] font-semibold text-[#005B96] hover:underline';

const Key = ({ children }: { children: React.ReactNode }) => (
  <kbd className="mr-0.5 inline-grid h-[16px] min-w-[16px] place-items-center rounded border border-[#E2E5EC] bg-white px-1 align-middle text-[10px] leading-none text-[#475569]">{children}</kbd>
);

function Row({ it, on, q, relFocus, onHover, onChoose, onRelation, onUnsave }: {
  it: Item; on: boolean; q: string; relFocus: number;
  onHover: () => void; onChoose: (newTab: boolean) => void; onRelation: (r: Relation) => void; onUnsave: (id: number) => void;
}) {
  const hit = it.kind === 'hit' ? it.hit : null;
  const Icon = it.kind === 'link' ? (it.icon === 'explore' ? Compass : ArrowRight) : it.kind === 'text' ? (it.icon === 'saved' ? Bookmark : Clock) : null;
  return (
    <div id={`gs-${it.id}`} role="option" aria-selected={on} data-active={on ? '1' : '0'} data-result={it.id} onMouseMove={on ? undefined : onHover}
      onClick={(e) => onChoose(e.ctrlKey || e.metaKey)}
      className={`flex min-h-[38px] cursor-pointer items-center gap-2.5 rounded-[8px] px-3 py-1.5 ${on ? 'bg-[#EFF5FA]' : ''}`}>
      {hit ? <span aria-hidden className="h-2 w-2 shrink-0 rounded-full" style={{ background: hit.sev ? SEV[sevOf(hit.sev)].c : '#CBD5E1' }} title={hit.sev ?? undefined} />
        : Icon && <Icon size={14} className="shrink-0 text-[#64748B]" aria-hidden />}
      <span className="min-w-0 flex-1">
        <span className="block truncate font-medium text-[#0F172A]">{hit ? <Mark text={hit.title} q={q} /> : it.kind === 'text' ? <span className="font-mono text-[12px]">{it.label}</span> : it.kind === 'link' ? it.label : null}</span>
        {(hit?.subtitle || (it.kind === 'link' && it.sub)) && <span className="block truncate text-[11px] text-[#64748B]">{hit ? <Mark text={hit.subtitle} q={q} /> : it.kind === 'link' ? it.sub : ''}</span>}
      </span>
      {hit && <RelationChips relations={hit.relations} focused={relFocus} onOpen={onRelation} className="max-w-[58%] justify-end" />}
      {it.kind === 'text' && it.savedId != null && (
        <button type="button" tabIndex={-1} aria-label={`Delete saved search ${it.label}`} title="Delete saved search" onClick={(e) => { e.stopPropagation(); onUnsave(it.savedId!); }}
          className="grid h-6 w-6 shrink-0 cursor-pointer place-items-center rounded border-0 bg-transparent text-[#94A3B8] hover:bg-[#FDECEC] hover:text-[#B91C1C]"><X size={13} /></button>
      )}
    </div>
  );
}
