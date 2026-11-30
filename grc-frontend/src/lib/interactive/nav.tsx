'use client';

/**
 * Navigation model: Back always returns the user to exactly where they were. docs/interactive/NAVIGATION.md
 *
 *   const [tab, setTab] = useUrlState('tab', 'overview', TABS);   // view state in the URL; a switch is a history entry
 *   const back = useBackTarget('/assets?tab=inventory', 'Inventory register');
 *   <BackLink fallback="/assets?tab=inventory" fallbackLabel="Inventory register" />   (components/interactive/BackLink)
 *
 * How it works (installed once, on import, in the browser):
 *   - every history entry carries { __navIdx, __navKey, __navFrom, __navDepth } (navPure.ts), written by a thin
 *     wrapper around history.pushState / replaceState, so it covers Next's router and the kit's updateUrl alike;
 *   - __navFrom is the full URL of the page the user came from, so a record page knows its real origin without
 *     every link having to say it. A link opened in a NEW tab has no history: for those, a modifier / middle /
 *     right press on any in-app link adds `from=<current URL>` to its href;
 *   - the scroll position of every scrolling region inside <main> and of the drill drawer is recorded per
 *     history entry and put back after Back / Forward / reload, once the data is there.
 */
import { useCallback, useMemo, useSyncExternalStore } from 'react';
import { useRouter, useSearchParams } from 'next/navigation';
import { getEntity, titleFor } from './entities';
import { parseStack } from './filters';
import { drillOf, FROM_PARAM, nextState, pageLabel, safeFrom, withFrom, type NavState } from './navPure';
import { updateUrl, type HistoryMode } from './useUrlFilters';

export { FROM_PARAM, pageLabel, safeFrom, withFrom } from './navPure';

/* ------------------------------------------------------------------ history bookkeeping */
const EMPTY: NavState = {};
let snap: NavState = EMPTY;
const listeners = new Set<() => void>();
const read = (): NavState => {
  const s = (typeof window !== 'undefined' ? window.history.state : null) as NavState | null;
  return s && typeof s === 'object' ? s : EMPTY;
};
const sync = () => {
  const s = read();
  if (s.__navIdx === snap.__navIdx && s.__navKey === snap.__navKey && s.__navFrom === snap.__navFrom && s.__navDepth === snap.__navDepth) return;
  snap = { __navIdx: s.__navIdx, __navKey: s.__navKey, __navFrom: s.__navFrom, __navDepth: s.__navDepth };
  listeners.forEach((l) => l());
};
const here = () => `${window.location.pathname}${window.location.search}`;
const newKey = () => Math.random().toString(36).slice(2, 10);
const keyNow = () => read().__navKey ?? 'entry0';

/* ------------------------------------------------------------------ scroll per history entry */
type Pos = Record<string, [number, number]>;
// RESTORE_MS: a pane that renders after slow data (dev) still gets its scroll back; any user input ends it sooner
const STORE = 'idash.nav.scroll', MAX_ENTRIES = 60, RESTORE_MS = 15000, RESTORE_CAP_MS = 60000, SETTLE_MS = 700;
let positions: Map<string, Pos> | null = null;
let restoreTimer: number | null = null, saveTimer: number | null = null;
let restoring = new Set<string>();   // the regions a running restore is putting back

const load = () => {
  if (positions) return positions;
  positions = new Map();
  try { for (const [k, v] of JSON.parse(sessionStorage.getItem(STORE) ?? '[]') as [string, Pos][]) positions.set(k, v); } catch { /* private mode / bad JSON */ }
  return positions;
};
const save = () => {
  if (saveTimer != null) return;
  saveTimer = window.setTimeout(() => {
    saveTimer = null;
    const all = Array.from(load().entries()).slice(-MAX_ENTRIES);
    try { sessionStorage.setItem(STORE, JSON.stringify(all)); } catch { /* quota / private mode: positions stay in memory */ }
  }, 250);
};
const mainEl = () => document.querySelector('.cw-dashboard main') ?? document.querySelector('main');
/** A stable name for a scrolling region: the drawer body, <main>, or its child-index path under <main>. */
function idOf(el: Element): string | null {
  if (el.hasAttribute('data-drill-body')) return 'drawer';
  const main = mainEl();
  if (!main || !main.contains(el)) return null;
  const parts: number[] = [];
  for (let n: Element = el; n !== main; n = n.parentElement as Element) parts.push(Array.prototype.indexOf.call(n.parentElement!.children, n));
  return `m${parts.reverse().map((i) => `/${i}`).join('')}`;
}
function elOf(id: string): Element | null {
  if (id === 'drawer') return document.querySelector('[data-drill-body]');
  let n: Element | null = mainEl();
  for (const i of id.split('/').slice(1)) n = n?.children[Number(i)] ?? null;
  return n;
}
function record(e: Event) {
  const el = e.target;
  if (!(el instanceof Element)) return;
  const id = idOf(el);
  if (!id || (restoreTimer != null && restoring.has(id))) return;   // a region being put back is not recorded meanwhile
  const map = load(), key = keyNow();
  // content that shrank (a re-render, data refetch) clamps the region to its bottom: not a user scroll, keep the position
  const prev = map.get(key)?.[id];
  if (prev && el.scrollTop < prev[0] && el.scrollTop >= el.scrollHeight - el.clientHeight - 1) return;
  const cur = { ...(map.get(key) ?? {}), [id]: [el.scrollTop, el.scrollLeft] as [number, number] };
  map.delete(key); map.set(key, cur);   // re-insert: most recently used last
  save();
}
function stopRestore() {
  if (restoreTimer != null) { window.clearInterval(restoreTimer); restoreTimer = null; }
  document.documentElement.removeAttribute('data-nav-restoring');   // tests wait on it
}
/** Put the entry's scroll positions back, waiting for the content to be tall enough (data still loading). */
function restore() {
  stopRestore();
  const want = load().get(keyNow());
  if (!want || !Object.keys(want).length) return;
  restoring = new Set(Object.keys(want));
  const t0 = Date.now();
  let settledAt = 0;
  document.documentElement.setAttribute('data-nav-restoring', '');
  let waited = 0, last = Date.now();
  restoreTimer = window.setInterval(() => {
    // the clock does not run while a drawer is still loading its rows (slow data), up to a hard cap
    const now = Date.now();
    if (!document.querySelector('[data-drill-total][data-loading]')) waited += now - last;
    last = now;
    const late = waited > RESTORE_MS || now - t0 > RESTORE_CAP_MS;
    let all = true;
    for (const [id, [top, left]] of Object.entries(want)) {
      const el = elOf(id);
      if (!el || (!late && el.scrollHeight - el.clientHeight < top - 1)) { all = false; continue; }
      if (Math.abs(el.scrollTop - top) > 1 || Math.abs(el.scrollLeft - left) > 1) { el.scrollTop = top; el.scrollLeft = left; settledAt = 0; }
    }
    if (all && !settledAt) settledAt = Date.now();
    // keep holding the position for a moment: a list that re-renders after a refetch would reset it
    if (late || (all && Date.now() - settledAt > SETTLE_MS)) stopRestore();
  }, 100);
}

/* ------------------------------------------------------------------ install (once per document) */
function install() {
  const w = window as unknown as { __idashNav?: boolean };
  if (w.__idashNav) return;
  w.__idashNav = true;
  const h = window.history;
  const wrap = (kind: 'push' | 'replace') => {
    const orig = h[kind === 'push' ? 'pushState' : 'replaceState'];
    return function (this: History, data: unknown, unused: string, url?: string | URL | null) {
      const cur = read(), from = here();
      const next = url == null ? from : (() => { try { const u = new URL(String(url), window.location.href); return `${u.pathname}${u.search}`; } catch { return from; } })();
      const st = nextState(kind, cur, from, next, newKey());
      const samePage = kind === 'push' && st.__navDepth > 0;
      if (samePage) {   // same page (drawer, tab, filter): the page keeps its scroll; a new drawer level starts at its top
        const { drawer: _drawer, ...page } = load().get(keyNow()) ?? {};
        if (Object.keys(page).length) { load().set(st.__navKey, page); save(); }
      }
      const out = orig.call(this, { ...(data && typeof data === 'object' ? data : {}), ...st }, unused, url);
      // and puts it back if a re-render clamped it (e.g. the drawer closing after a Back that restored it while shorter)
      if (samePage) queueMicrotask(restore);
      // not synchronously: Next calls pushState inside a useInsertionEffect, where a React update is dropped
      queueMicrotask(sync);
      return out;
    };
  };
  h.pushState = wrap('push');
  h.replaceState = wrap('replace');
  window.addEventListener('popstate', () => { sync(); restore(); }, true);
  document.addEventListener('scroll', record, true);
  for (const ev of ['wheel', 'touchstart', 'keydown', 'pointerdown'] as const) window.addEventListener(ev, stopRestore, { capture: true, passive: true });

  // A link that is about to open in a new tab (Ctrl / Shift / middle / right press, or the keyboard) gets the origin in its href.
  const addFrom = (target: EventTarget | null, newTab: (a: HTMLAnchorElement) => boolean) => {
    const a = (target as Element | null)?.closest?.('a[href]') as HTMLAnchorElement | null;
    if (!a || a.closest('.cw-dashboard > aside') || !newTab(a)) return;
    if (a.origin !== window.location.origin || a.pathname === window.location.pathname || a.hasAttribute('download')) return;
    const href = `${a.pathname}${a.search}${a.hash}`, withOrigin = withFrom(href, here());
    if (withOrigin !== href) a.setAttribute('href', withOrigin);
  };
  // _blank: always a new tab
  document.addEventListener('mousedown', (e) => addFrom(e.target, (a) => e.button === 1 || e.button === 2 || e.ctrlKey || e.metaKey || e.shiftKey || a.target === '_blank'), true);
  // the same from the keyboard: Ctrl / Shift + Enter, or Enter on a _blank link; the context-menu key opens "open in new tab"
  document.addEventListener('keydown', (e) => {
    if (e.key === 'ContextMenu' || (e.key === 'F10' && e.shiftKey)) return addFrom(e.target, () => true);
    if (e.key === 'Enter') addFrom(e.target, (a) => e.ctrlKey || e.metaKey || e.shiftKey || a.target === '_blank');
  }, true);

  // A plain in-app <a href> (not a Next <Link>) would reload the whole document: the new page then has no history
  // state and its Back link cannot know the origin. Nothing else handled the click: make it a client navigation.
  // on window, not document: React's own listeners sit on document (the app router's root), and they must run first
  // (a Next <Link> or a Back link has called preventDefault by then)
  window.addEventListener('click', (e) => followLink(e, e.target as Element | null));

  // a fresh document has no state: give its entry its own key, or every fresh load would share (and restore) one
  if (!read().__navKey) h.replaceState(h.state, '');
  sync();
  restore();   // a reload keeps history.state, so the entry's scroll comes back too
}
if (typeof window !== 'undefined') install();

/* ------------------------------------------------------------------ hooks */
const subscribe = (l: () => void) => { listeners.add(l); return () => { listeners.delete(l); }; };
/** The kit's bookkeeping for the current history entry. */
export function useNavState(): NavState {
  return useSyncExternalStore(subscribe, () => snap, () => EMPTY);
}

/**
 * One piece of view state (tab, pane, mode, selected id) kept in the query string.
 * A change is a history entry (`'push'`), so Back steps back through it; pass `'replace'` for typing.
 * `valid` guards against a stale or hand-edited value. The default is not written until the user picks it.
 */
export function useUrlState<T extends string>(key: string, def: T, valid?: readonly T[], mode: HistoryMode = 'push'): [T, (v: T | null, m?: HistoryMode) => void] {
  const sp = useSearchParams();
  const raw = sp?.get(key) ?? null;
  const value = raw != null && raw !== '' && (!valid || (valid as readonly string[]).includes(raw)) ? (raw as T) : def;
  const set = useCallback((v: T | null, m: HistoryMode = mode) => updateUrl((p) => { if (v == null || v === '') p.delete(key); else p.set(key, v); }, m), [key, mode]);
  return [value, set];
}

const isLanding = (url: string) => url === '/' || url.startsWith('/login') || url.startsWith('/register');

export type BackTarget = {
  /** where Back leads (the real origin, else the logical parent): always a usable href */
  href: string;
  /** the origin in words: ["Inventory overview", "Hosts · External"] */
  crumbs: string[];
  label: string;
  /** true when Back is history.go(-n) (state, drawer and scroll come back exactly) */
  viaHistory: boolean;
  go: () => void;
  /** for <a href={href} onClick={onClick}>: plain click = go(); Ctrl / middle click keeps the browser's behaviour */
  onClick: (e: { preventDefault: () => void; ctrlKey?: boolean; metaKey?: boolean; shiftKey?: boolean; button?: number }) => void;
};

/**
 * Where "Back" goes from this page.
 *   1. the user came from another in-app page in this tab  -> history.go() to that exact entry;
 *   2. the page was opened directly with `from=` (new tab) -> that URL (it reproduces the view, drawer included);
 *   3. otherwise                                           -> the logical parent you pass.
 */
export function useBackTarget(fallbackHref: string, fallbackLabel?: string): BackTarget {
  const st = useNavState();
  const sp = useSearchParams();
  const router = useRouter();
  const param = sp?.get(FROM_PARAM) ?? null;
  return useMemo(() => {
    const hist = safeFrom(st.__navFrom);
    const viaHistory = !!hist && !isLanding(hist) && (st.__navIdx ?? 0) > (st.__navDepth ?? 0);
    const fromParam = safeFrom(param);
    const origin = viaHistory ? hist : fromParam && !isLanding(fromParam) ? fromParam : null;
    const href = origin ?? fallbackHref;
    const crumbs = origin
      ? [pageLabel(origin), ...parseStack(drillOf(origin)).map((t) => t.title ?? titleFor(getEntity(t.entity), t.filters))]
      : [fallbackLabel ?? pageLabel(fallbackHref)];
    const go = () => { if (viaHistory) window.history.go(-((st.__navDepth ?? 0) + 1)); else router.push(href); };
    return {
      href, crumbs, label: crumbs.join(' › '), viaHistory, go,
      onClick: (e) => { if (e.ctrlKey || e.metaKey || e.shiftKey || (e.button ?? 0) !== 0) return; e.preventDefault(); go(); },
    };
  }, [st, param, router, fallbackHref, fallbackLabel]);
}

/* ------------------------------------------------------------------ navigate without a hook */
let routerRef: { push: (href: string) => void } | null = null;
/** Mounted once by <InteractiveRoot>: lets non-React code (menu items, helpers) navigate inside the app. */
export function NavBridge() {
  const router = useRouter();
  routerRef = router;
  return null;
}
/**
 * Go to an in-app URL from anywhere, as a client-side navigation: the page being left stays in history with its
 * state, so Back returns to it as it was. Use this instead of `window.location.href = …` (a full reload).
 */
export function navigate(href: string) {
  if (routerRef && href.startsWith('/') && !href.startsWith('//')) routerRef.push(href);
  else window.location.assign(href);
}

/** The in-app path a plain left click on this link should go to client-side, or null (new tab, file, other site, anchor). */
function spaHref(a: HTMLAnchorElement | null): string | null {
  if (!a || (a.target && a.target !== '_self') || a.hasAttribute('download') || a.origin !== window.location.origin) return null;
  if (a.pathname.startsWith('/api/') || /\.[a-z0-9]{2,5}$/i.test(a.pathname)) return null;   // files and API downloads
  if (a.pathname === window.location.pathname && a.search === window.location.search && a.hash) return null;   // in-page anchor
  return `${a.pathname}${a.search}${a.hash}`;
}
type LinkEvent = { defaultPrevented: boolean; button: number; ctrlKey: boolean; metaKey: boolean; shiftKey: boolean; altKey: boolean; preventDefault: () => void };
function followLink(e: LinkEvent, from: Element | null) {
  if (e.defaultPrevented || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey || !routerRef) return;
  const href = spaHref((from?.closest?.('a[href]') as HTMLAnchorElement | null) ?? null);
  if (!href) return;
  e.preventDefault();
  routerRef.push(href);
}
/**
 * onClick for an <a href> inside a clickable row/card that must not trigger the row: stops the row AND keeps the
 * navigation client-side (a stopped click never reaches the kit's document listener, so it would reload the page).
 */
export function stopLink(e: LinkEvent & { stopPropagation: () => void; currentTarget: EventTarget }) {
  e.stopPropagation();
  followLink(e, e.currentTarget as Element);
}

type ClickLike = { ctrlKey?: boolean; metaKey?: boolean; shiftKey?: boolean; button?: number };
/** True for a click that asks for a new tab (Ctrl / ⌘ / Shift / middle button). */
export const wantsNewTab = (e?: ClickLike | null) => !!e && (!!e.ctrlKey || !!e.metaKey || !!e.shiftKey || e.button === 1);
/**
 * Open a record from a row that is not a real link (a table row, a menu item): a plain click navigates inside
 * the app; a new-tab click opens a tab whose URL carries `from=` so its Back link still knows the origin.
 */
export function openHref(href: string, e?: ClickLike | null) {
  if (wantsNewTab(e)) window.open(withFrom(href, here()), '_blank', 'noopener');
  else navigate(href);
}
