'use client';

/**
 * Drill state — the stack of drill targets shown in the Drill Drawer, kept in the URL (`?drill=`).
 *
 *   const drill = useDrill();
 *   drill.open({ entity: 'findings', filters: { severity: 'critical' } })   // new stack (a tile click)
 *   drill.push(target)       // one level deeper (a row / group inside the drawer)
 *   drill.back()             // up one level        drill.goTo(i)   // breadcrumb jump
 *   drill.close()            // drawer shut         drill.replaceTop(target)   // edit filters in place
 *   drill.stack / drill.top
 *
 * Every open/push/back/close is a history entry, so browser Back/Forward walk the same path and a
 * copied URL reopens the same drawer. The drawer's own search / sort / group-by ride along under `d.*`
 * and are reset whenever the stack changes.
 */
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react';
import { usePathname, useSearchParams } from 'next/navigation';
import { clean, encodeStack, encodeTarget, parseStack, qs, writeNs, type DrillTarget } from './filters';
import { updateUrl, type HistoryMode } from './useUrlFilters';

export const DRILL_PARAM = 'drill';
export const DRAWER_NS = 'd';

type DrillApi = {
  stack: DrillTarget[]; top: DrillTarget | null;
  open: (t: DrillTarget) => void; push: (t: DrillTarget) => void; back: () => void; close: () => void;
  goTo: (index: number) => void; replaceTop: (t: DrillTarget) => void;
  /** Absolute URL of the current page with this target open — "Copy link". */
  linkFor: (t: DrillTarget) => string;
};
const Ctx = createContext<DrillApi | null>(null);

function writeStack(stack: DrillTarget[], mode: HistoryMode, keepDrawerState = false) {
  updateUrl((p) => {
    if (stack.length) p.set(DRILL_PARAM, encodeStack(stack)); else p.delete(DRILL_PARAM);
    if (!keepDrawerState) writeNs(p, DRAWER_NS, {});
  }, mode);
}

/**
 * Up to a shallower level of the drawer (its back arrow, a breadcrumb). When the previous history entry IS that
 * level on this page, it is a real Back: the level comes back with its own search, page, group-by and scroll.
 * Otherwise (opened by a link, or reached another way) it is a new entry. Closing (✕) always pushes, so Back reopens.
 */
function upTo(stack: DrillTarget[]) {
  const prev = (window.history.state as { __navPrev?: string } | null)?.__navPrev;
  if (stack.length && prev) {
    const q = prev.indexOf('?'), path = q >= 0 ? prev.slice(0, q) : prev;
    if (path === window.location.pathname && (new URLSearchParams(q >= 0 ? prev.slice(q + 1) : '').get(DRILL_PARAM) ?? '') === encodeStack(stack)) { window.history.back(); return; }
  }
  writeStack(stack, 'push');
}

/* "Where I was": the card a drawer was last opened from, per page, outlined once the drawer is closed. */
const LAST_KEY = 'idash.nav.lastCard';
const readLast = (): Record<string, string> => { try { return JSON.parse(sessionStorage.getItem(LAST_KEY) ?? '{}'); } catch { return {}; } };
const saveLast = (path: string, key: string) => { try { sessionStorage.setItem(LAST_KEY, JSON.stringify({ ...readLast(), [path]: key })); } catch { /* private mode: marker kept in memory only */ } };

export function DrillProvider({ children }: { children: ReactNode }) {
  const sp = useSearchParams();
  const raw = sp?.get(DRILL_PARAM) ?? '';
  const stack = useMemo(() => parseStack(raw), [raw]);

  const norm = (t: DrillTarget): DrillTarget => ({ entity: t.entity, filters: clean(t.filters), ...(t.title ? { title: t.title } : {}) });
  const pathname = usePathname() ?? '';
  const [last, setLast] = useState<string | null>(null);
  useEffect(() => { setLast(readLast()[pathname] ?? null); }, [pathname]);
  const open = useCallback((t: DrillTarget) => {
    const key = encodeTarget({ entity: t.entity, filters: clean(t.filters) });
    saveLast(window.location.pathname, key); setLast(key);
    writeStack([norm(t)], 'push');
  }, []);
  const push = useCallback((t: DrillTarget) => writeStack([...parseStack(new URLSearchParams(window.location.search).get(DRILL_PARAM)), norm(t)], 'push'), []);
  const goTo = useCallback((i: number) => upTo(parseStack(new URLSearchParams(window.location.search).get(DRILL_PARAM)).slice(0, i + 1)), []);
  const back = useCallback(() => upTo(parseStack(new URLSearchParams(window.location.search).get(DRILL_PARAM)).slice(0, -1)), []);
  const close = useCallback(() => writeStack([], 'push'), []);
  const replaceTop = useCallback((t: DrillTarget) => {
    const cur = parseStack(new URLSearchParams(window.location.search).get(DRILL_PARAM));
    writeStack([...cur.slice(0, -1), norm(t)], 'replace', true);
  }, []);
  const linkFor = useCallback((t: DrillTarget) => {
    const p = new URLSearchParams(window.location.search);
    p.set(DRILL_PARAM, encodeStack([norm(t)]));
    writeNs(p, DRAWER_NS, {});
    return `${window.location.origin}${window.location.pathname}${qs(p)}`;
  }, []);

  const api = useMemo<DrillApi>(() => ({ stack, top: stack[stack.length - 1] ?? null, open, push, back, close, goTo, replaceTop, linkFor }),
    [stack, open, push, back, close, goTo, replaceTop, linkFor]);
  // a style rule, not a DOM write: it also marks a card that renders after its data arrives
  const mark = last && !stack.length && typeof CSS !== 'undefined'
    ? `main [data-drill-target="${CSS.escape(last)}"]{box-shadow:0 0 0 2px rgba(0,91,150,.45);border-radius:6px}` : '';
  return <Ctx.Provider value={api}>{mark ? <style data-drill-last>{mark}</style> : null}{children}</Ctx.Provider>;
}

export function useDrill(): DrillApi {
  const v = useContext(Ctx);
  if (!v) throw new Error('useDrill must be used inside <InteractiveRoot> (mounted in the dashboard layout).');
  return v;
}
