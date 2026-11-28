'use client';

/**
 * Global search: the field in the header and the command palette behind it.
 *
 *   Ctrl/⌘+K (or `/` when no page search takes it) opens · ↑/↓ move · Enter opens · Ctrl+Enter new tab ·
 *   Tab cycles the module scope · → steps into a result's relations (←/→ move, Enter opens) · Esc closes.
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
import { GLOBAL_SEARCH_EVENT, Mark } from '@/components/interactive';
import { savedViewsApi } from '@/lib/interactive/api';
import { exploreHref, globalSearch, searchError, searchSchema, searchTickets, warmSearch, type Hit, type Relation } from '@/lib/interactive/search-api';
import { SEV, sevOf } from '@/lib/interactive/tokens';
import { RelationChips, useOpenRelation } from './RelationChips';

const RECENT_KEY = 'idash.gsearch.recent';
const SAVED_SCOPE = 'global-search';
const IN_RE = /(^|\s)in:(\S+)/i;
const IN_ALIASES: Record<string, string[]> = {
  findings: ['vulnerabilities', 'vulns', 'vulnerability'], assets: ['inventory', 'systems'], hosts: ['discovery', 'hosts', 'devices'],
  packages: ['software'], pentest_runs: ['pentest', 'pentests'], cis_rules: ['cis', 'benchmarks'], tickets: ['helpdesk', 'tickets'],
};
const SIMPLE_SCOPES: [string, string][] = [['cis_rules', 'CIS rules'], ['reports', 'Reports'], ['users', 'Users'], ['departments', 'Departments'], ['teams', 'Teams'], ['tickets', 'Tickets']];

type Item =
  | { kind: 'hit'; id: string; hit: Hit }
  | { kind: 'link'; id: string; label: string; sub?: string; href: string; icon: 'page' | 'explore' }
  | { kind: 'text'; id: string; label: string; text: string; icon: 'recent' | 'saved'; savedId?: number };
type Section = { key: string; label: string; total?: number; allHref?: string; items: Item[] };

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
  const [preset, setPreset] = useState<string | null>(null);
  const [presetQ, setPresetQ] = useState('');
  const pathname = usePathname() ?? '';
  const mod = MODULES.find(([p]) => pathname === p || pathname.startsWith(`${p}/`));
  const mac = typeof navigator !== 'undefined' && /mac/i.test(navigator.platform);
  useEffect(() => {
    // detail.scope (optional) opens the palette inside one module
    // detail.q opens the palette with that text already searched in every module ("Search everywhere" from a value)
    const onEvent = (e: Event) => {
      e.preventDefault();
      const d = (e as CustomEvent<{ scope?: string; q?: string } | null>).detail;
      setPreset(d?.scope ?? null); setPresetQ(d?.q ?? '');
      setOpen((o) => (d?.q || d?.scope ? true : !o));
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
        <button type="button" onClick={() => { setPreset(mod[1]); setOpen(true); }} data-module-search={mod[1]} aria-haspopup="dialog"
          aria-label={`Search only ${mod[2]}`} title={`Search only ${mod[2]} (the module of this page)`}
          className="ml-1.5 hidden h-8 shrink-0 cursor-pointer items-center gap-1.5 whitespace-nowrap rounded-md border border-[var(--color-border)] bg-[var(--color-surface)] px-2 text-xs text-[var(--color-text-muted)] outline-none transition-colors hover:border-[#005B96] hover:text-[#005B96] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#005B96] xl:inline-flex">
          <Search size={12} aria-hidden />in {mod[2]}
        </button>
      )}
      {open && createPortal(<Palette key={`${preset}|${presetQ}`} initialScope={preset} initialQ={presetQ} onClose={() => { setOpen(false); setPreset(null); setPresetQ(''); }} />, document.body)}
    </>
  );
}

function Palette({ onClose, initialScope = null, initialQ = '' }: { onClose: () => void; initialScope?: string | null; initialQ?: string }) {
  const router = useRouter();
  const pathname = usePathname();
  const qc = useQueryClient();
  const [q, setQ] = useState(initialQ);
  const [debounced, setDebounced] = useState(initialQ);
  const [scope, setScope] = useState<string | null>(initialScope);
  const [active, setActive] = useState(0);
  const [relFocus, setRelFocus] = useState(-1);
  const [recent, setRecent] = useState<string[]>([]);
  const [pages, setPages] = useState<{ name: string; href: string }[]>([]);
  const input = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const opened = useRef(pathname);

  useEffect(() => { setRecent(readRecent()); setPages(sidebarPages()); input.current?.focus(); warmSearch(); }, []);
  useEffect(() => { if (pathname !== opened.current) onClose(); }, [pathname, onClose]);
  useEffect(() => { const t = setTimeout(() => setDebounced(q.replace(IN_RE, ' ').trim()), 160); return () => clearTimeout(t); }, [q]);
  const ready = debounced.length >= 2;
  const plain = plainWords(debounced);
  const textOnly = ready && plain === debounced.replace(/\s+/g, ' ');

  const schema = useQuery({ queryKey: ['idash', 'search-schema'], queryFn: searchSchema, staleTime: 5 * 60_000 });
  const res = useQuery({
    queryKey: ['idash', 'gsearch', debounced, scope], enabled: ready && scope !== 'tickets', staleTime: 20_000, placeholderData: keepPreviousData, retry: false,
    queryFn: ({ signal }) => globalSearch(debounced, scope, signal),
  });
  const tickets = useQuery({
    queryKey: ['idash', 'gsearch-tickets', debounced], enabled: textOnly && (!scope || scope === 'tickets'), staleTime: 20_000, retry: false,
    queryFn: ({ signal }) => searchTickets(debounced, signal),
  });
  const saved = useQuery({ queryKey: ['idash', 'saved-views', SAVED_SCOPE], queryFn: () => savedViewsApi.list(SAVED_SCOPE), staleTime: 30_000 });

  const scopes = useMemo<[string | null, string][]>(() => {
    const ents = schema.data?.entities ?? [];
    const mods = (schema.data?.palette ?? []).map((k): [string, string] => [k, ents.find((e) => e.key === k)?.plural ?? k]);
    return [[null, 'All'], ...mods, ...SIMPLE_SCOPES];
  }, [schema.data]);
  // `in:vulnerabilities`, `in:assets`, `in:tickets` typed in the bar = the module scope (same as the chips / Tab)
  const typedIn = q.match(IN_RE)?.[2]?.toLowerCase();
  useEffect(() => {
    if (!typedIn) return;
    const norm = (s: string) => s.toLowerCase().replace(/[\s_-]/g, '');
    const hit = scopes.find(([k, label]) => k && [k, label, ...(IN_ALIASES[k] ?? [])].some((n) => norm(n) === norm(typedIn) || norm(n) === `${norm(typedIn)}s`));
    if (hit) setScope(hit[0]);
  }, [typedIn, scopes]);
  const hints = useMemo(() => {
    const out: string[] = [];
    for (const e of schema.data?.entities ?? []) for (const f of e.fields) if (f.hint && !out.includes(f.hint)) out.push(f.hint);
    return out.slice(0, 18);
  }, [schema.data]);

  const sections = useMemo<Section[]>(() => {
    if (!ready) {
      const out: Section[] = [];
      if (recent.length) out.push({ key: 'recent', label: 'Recent searches', items: recent.map((t, i) => ({ kind: 'text', id: `r${i}`, label: t, text: t, icon: 'recent' })) });
      if (saved.data?.length) out.push({ key: 'saved', label: 'Saved searches', items: saved.data.map((v) => ({ kind: 'text', id: `s${v.id}`, label: v.name, text: String((v.payload as { q?: unknown }).q ?? v.name), icon: 'saved', savedId: v.is_mine ? v.id : undefined })) });
      return out;
    }
    const out: Section[] = (scope === 'tickets' ? [] : res.data?.groups ?? []).map((g) => ({
      key: g.key, label: g.label, total: g.total, allHref: g.q ? exploreHref(g.q) : undefined,
      items: g.hits.map((h) => ({ kind: 'hit', id: `${g.key}:${h.id}`, hit: h })),
    }));
    // Help Desk tickets are their own module: inside another module's scope they are not listed
    if (tickets.data?.length && (!scope || scope === 'tickets')) {
      out.push({ key: 'tickets', label: 'Help Desk tickets', total: tickets.data.length, allHref: '/helpdesk/tickets', items: tickets.data.slice(0, 6).map((t) => ({
        kind: 'hit', id: `tickets:${t.name}`,
        hit: { type: 'tickets', id: t.name, title: t.subject || `Ticket ${t.name}`, subtitle: [`#${t.name}`, t.process, t.status, t.priority].filter(Boolean).join(' · '), href: `/helpdesk/tickets/${encodeURIComponent(t.name)}`, relations: [] },
      })) });
    }
    if (!scope && textOnly) {
      const words = plain.toLowerCase().split(' ');
      const go = pages.filter((p) => words.every((w) => p.name.toLowerCase().includes(w))).slice(0, 5);
      if (go.length) out.push({ key: 'pages', label: 'Go to', items: go.map((p) => ({ kind: 'link', id: `p${p.href}`, label: p.name, sub: p.href, href: p.href, icon: 'page' })) });
    }
    // the scope chosen here travels to Explore: a scoped search opens Explore on that module's query
    const scoped = scope ? res.data?.groups.find((g) => g.key === scope)?.q : null;
    const exploreQ = scoped ?? debounced;
    if (scope !== 'tickets' && (!scope || scoped)) out.push({ key: 'explore', label: 'Cross-module', items: [{ kind: 'link', id: 'explore', label: `Open “${exploreQ}” in Explore`, sub: 'Relate modules, group, export', href: exploreHref(exploreQ), icon: 'explore' }] });
    return out;
  }, [ready, recent, saved.data, res.data, tickets.data, scope, textOnly, plain, pages, debounced]);
  const words = useMemo(() => Object.fromEntries((res.data?.groups ?? []).map((g) => [g.key, g.words])) as Record<string, string | undefined>, [res.data]);
  const flat = useMemo(() => sections.flatMap((s) => s.items), [sections]);
  const cur = flat[Math.min(active, flat.length - 1)];

  useEffect(() => { setActive(0); setRelFocus(-1); }, [debounced, scope]);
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
    if (it.kind === 'text') { setQ(it.text); input.current?.focus(); } else go(it.kind === 'hit' ? it.hit.href : it.href, newTab);
  };
  const curRels: Relation[] = cur?.kind === 'hit' ? cur.hit.relations.filter((r) => r.count > 0) : [];

  const onKey = (e: KeyboardEvent) => {
    const el = input.current;
    const atEnd = !!el && el.selectionStart === el.value.length && el.selectionEnd === el.value.length;
    if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey && document.activeElement !== el) el?.focus();   // typing always lands in the box
    if (e.key === 'Escape') { e.stopPropagation(); e.preventDefault(); onClose(); }
    else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault(); setRelFocus(-1);
      if (flat.length) setActive((a) => (Math.min(a, flat.length - 1) + (e.key === 'ArrowDown' ? 1 : flat.length - 1)) % flat.length);
    } else if (e.key === 'Tab') {
      e.preventDefault();
      const i = scopes.findIndex(([k]) => k === scope);
      setScope(scopes[(i + (e.shiftKey ? scopes.length - 1 : 1)) % scopes.length][0]);
    } else if (e.key === 'ArrowRight' && (relFocus >= 0 || atEnd) && curRels.length) {
      e.preventDefault(); setRelFocus((r) => Math.min(r + 1, curRels.length - 1));
    } else if (e.key === 'ArrowLeft' && relFocus >= 0) {
      e.preventDefault(); setRelFocus((r) => r - 1);
    } else if (e.key === 'Enter') {
      e.preventDefault();
      if (relFocus >= 0 && curRels[relFocus]) openRelation(curRels[relFocus]);
      else choose(cur, e.ctrlKey || e.metaKey);
    }
  };

  const isSaved = !!saved.data?.some((v) => (v.payload as { q?: unknown }).q === debounced);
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
    await savedViewsApi.create({ scope: SAVED_SCOPE, name: debounced.slice(0, 120), payload: { q: debounced } });
    qc.invalidateQueries({ queryKey: ['idash', 'saved-views', SAVED_SCOPE] });
  };
  const unsave = async (id: number) => { await savedViewsApi.remove(id); qc.invalidateQueries({ queryKey: ['idash', 'saved-views', SAVED_SCOPE] }); };
  const busy = ready && (res.isFetching || tickets.isFetching);
  const nothing = ready && !busy && !res.isError && sections.every((s) => s.key === 'explore');

  return (
    <div className="fixed inset-0 z-[120] flex justify-center bg-[rgba(15,23,42,.38)] px-4 pt-[9vh]" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }} data-global-palette>
      <div role="dialog" aria-modal="true" aria-label="Search everything"
        className="flex h-fit max-h-[78vh] w-full max-w-[760px] flex-col overflow-hidden rounded-[14px] border border-[#E2E5EC] bg-white text-[12.5px] text-[#0F172A] shadow-[0_30px_80px_-20px_rgba(15,23,42,.45)]">
        <div className="flex shrink-0 items-center gap-2 border-b border-[#F1F3F7] px-3.5">
          {busy ? <Loader2 size={16} className="shrink-0 animate-spin text-[#005B96]" aria-hidden /> : <Search size={16} className="shrink-0 text-[#64748B]" aria-hidden />}
          <input ref={input} value={q} onChange={(e) => setQ(e.target.value)} spellCheck={false} autoComplete="off" maxLength={600}
            role="combobox" aria-expanded aria-controls="gsearch-list" aria-activedescendant={cur ? `gs-${cur.id}` : undefined} aria-label="Search every module"
            placeholder="Search assets, findings, CVEs, packages, hosts, tickets…  or type a qualifier: cve:  ip:  pkg:  os:"
            className="h-[46px] min-w-0 flex-1 border-0 bg-transparent text-[14px] text-[#0F172A] outline-none placeholder:text-[#94A3B8]" />
          {ready && (
            <button type="button" onClick={save} aria-pressed={isSaved} tabIndex={-1} title={isSaved ? 'Saved' : 'Save this search'} aria-label={isSaved ? 'Search is saved' : 'Save this search'} data-save-search
              className={`grid h-7 w-7 shrink-0 cursor-pointer place-items-center rounded-md border-0 bg-transparent hover:bg-[#F2F6FA] ${isSaved ? 'text-[#B45309]' : 'text-[#64748B] hover:text-[#005B96]'}`}>
              <Star size={15} fill={isSaved ? 'currentColor' : 'none'} />
            </button>
          )}
          <kbd className="shrink-0 rounded border border-[#E2E5EC] bg-[#F6F7FB] px-1.5 text-[10px] leading-[16px] text-[#64748B]">Esc</kbd>
        </div>

        <div className="flex shrink-0 items-center gap-1 overflow-x-auto border-b border-[#F1F3F7] px-3 py-1.5 [scrollbar-width:none]" role="tablist" aria-label="Module scope (Tab cycles)">
          {scopes.map(([k, label]) => {
            const n = k ? (k === 'tickets' ? tickets.data?.length : res.data?.groups.find((g) => g.key === k)?.total) : undefined;
            return (
              <button key={k ?? 'all'} type="button" role="tab" aria-selected={scope === k} tabIndex={-1} onClick={() => { setScope(k); input.current?.focus(); }} data-scope={k ?? 'all'}
                className={`h-[24px] shrink-0 cursor-pointer whitespace-nowrap rounded-full border px-2.5 text-[11.5px] capitalize ${scope === k ? 'border-[#005B96] bg-[#005B96] font-semibold text-white' : 'border-[#E2E5EC] bg-white text-[#334155] hover:bg-[#F2F6FA]'}`}>
                {label}{ready && n ? <span className={`ml-1 tabular-nums ${scope === k ? 'text-white/80' : 'text-[#94A3B8]'}`}>{n.toLocaleString()}</span> : null}
              </button>
            );
          })}
        </div>

        <div ref={list} id="gsearch-list" role="listbox" aria-label="Results" className="min-h-0 flex-1 overflow-y-auto px-1.5 py-1.5">
          {res.isError && ready && <p role="alert" className="m-0 px-3 py-3 text-[#B45309]">{searchError(res.error)} <button type="button" className="cursor-pointer border-0 bg-transparent p-0 font-semibold text-[#005B96] underline" onClick={() => res.refetch()}>Retry</button></p>}
          {ready && !!res.data?.detected.length && (
            <p className="m-0 px-3 pb-1 pt-1.5 text-[11.5px] text-[#64748B]" data-detected>Read as {res.data.detected.map((d) => <code key={d.key + d.value} className="mr-1 rounded bg-[#EFF5FA] px-1 text-[#005B96]">{d.key}:{d.value}</code>)}</p>
          )}
          {sections.map((s) => (
            <div key={s.key} data-group={s.key} data-group-total={s.total}>
              <div className="flex items-center gap-2 px-3 pb-1 pt-2 text-[10.5px] font-semibold uppercase tracking-[.05em] text-[#64748B]">
                <span title={words[s.key]}>{s.label}</span>
                {s.total != null && <span className="tabular-nums text-[#94A3B8]">{s.total.toLocaleString()}</span>}
                {s.allHref && s.total != null && s.total > s.items.length && (
                  <button type="button" tabIndex={-1} onClick={() => go(s.allHref!)} className="ml-auto cursor-pointer border-0 bg-transparent p-0 text-[11px] font-semibold normal-case tracking-normal text-[#005B96] hover:underline">See all {s.total.toLocaleString()}</button>
                )}
              </div>
              {s.items.map((it) => (
                <Row key={it.id} it={it} on={cur?.id === it.id} q={plain} relFocus={cur?.id === it.id ? relFocus : -1}
                  onHover={() => { setActive(flat.indexOf(it)); setRelFocus(-1); }} onChoose={(newTab) => choose(it, newTab)} onRelation={openRelation} onUnsave={unsave} />
              ))}
            </div>
          ))}
          {nothing && <p className="m-0 px-3 py-3 text-[#64748B]" data-empty>No record matches “{debounced}”{scope ? ' in this module' : ''}. {scope && <button type="button" className="cursor-pointer border-0 bg-transparent p-0 font-semibold text-[#005B96] underline" onClick={() => setScope(null)}>Search all modules</button>}</p>}
          {ready && !!res.data?.skipped.length && !scope && (
            <p className="m-0 px-3 pb-1 pt-2 text-[11px] text-[#94A3B8]" data-skipped>Not searched (a qualifier does not apply): {res.data.skipped.map((x) => scopes.find(([k]) => k === x.key)?.[1] ?? x.key).join(', ')}</p>
          )}
          {!ready && (
            <div className="px-3 pb-2 pt-2" data-hints>
              <p className="m-0 pb-1.5 text-[10.5px] font-semibold uppercase tracking-[.05em] text-[#64748B]">Narrow with qualifiers</p>
              <div className="flex flex-wrap gap-1.5">
                {hints.map((h) => (
                  <button key={h} type="button" tabIndex={-1} onClick={() => { setQ((v) => (v ? `${v.trim()} ${h}` : h)); input.current?.focus(); }}
                    className="cursor-pointer rounded-md border border-[#E2E5EC] bg-[#F6F7FB] px-1.5 py-[3px] font-mono text-[11.5px] text-[#334155] hover:border-[#005B96] hover:bg-[#EFF5FA]">{h}</button>
                ))}
              </div>
              <p className="m-0 pt-2 text-[11.5px] leading-[1.5] text-[#64748B]">
                A CVE id, an IP or network (10.0.4. · 10.0.4.0/24) and a MAC are recognised on their own. Combine modules:
                {' '}<code className="rounded bg-[#F6F7FB] px-1">os:&quot;Windows 11&quot; pkg:openssl&lt;3.0.8 sev:critical kev:yes</code>
                {' '}· <code className="rounded bg-[#F6F7FB] px-1">type:asset no:agents</code>
                {' '}· one module: <code className="rounded bg-[#F6F7FB] px-1">in:vulnerabilities kev:yes</code> <code className="rounded bg-[#F6F7FB] px-1">in:assets</code>
              </p>
            </div>
          )}
        </div>

        <div className="flex shrink-0 items-center gap-3 border-t border-[#F1F3F7] bg-[#FAFBFC] px-3.5 py-1.5 text-[11px] text-[#64748B]">
          <span><Key>↑</Key><Key>↓</Key> move</span><span><Key><CornerDownLeft size={10} /></Key> open</span><span><Key>Ctrl</Key><Key><CornerDownLeft size={10} /></Key> new tab</span>
          <span><Key>Tab</Key> module</span><span><Key>→</Key> relations</span>
          {ready && res.data && <span className="ml-auto tabular-nums" data-took={res.data.took_ms}>{res.data.took_ms} ms</span>}
        </div>
      </div>
    </div>
  );
}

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
