'use client';

/**
 * Customisation — what a viewer changed on a page, kept per user and per page.
 *
 *   tiles[tileId]   per-tile settings: chart form, sort, top-N, legend, values, renamed title
 *   seq / size / hidden   the page layout: tile order per row group, width step, hidden tiles
 *
 * The working copy lives in localStorage (instant, survives reload). Named views, "my default" and
 * shareable links are stored through the kit's saved views (/ui/saved-views) by <PageTools>.
 * The layout is applied as generated CSS keyed by `data-tile-id`, so React never fights it and every
 * export (which copies computed styles) reflects it exactly.
 */
import { usePathname } from 'next/navigation';
import { useCallback, useSyncExternalStore } from 'react';

export type Form = 'stack' | 'donut' | 'bar' | 'table' | 'number' | 'rows';
export type Size = 'S' | 'M' | 'L' | 'XL' | 'F';
export const SIZES: { key: Size; label: string; frac: number }[] = [
  { key: 'S', label: 'Small (¼)', frac: 1 / 4 }, { key: 'M', label: 'Medium (⅓)', frac: 1 / 3 }, { key: 'L', label: 'Large (½)', frac: 1 / 2 },
  { key: 'XL', label: 'Wide (⅔)', frac: 2 / 3 }, { key: 'F', label: 'Full width', frac: 1 },
];
export type TilePrefs = { form?: Form; sort?: 'value' | 'name'; top?: number; legend?: boolean; values?: boolean; title?: string };
export type Custom = { tiles?: Record<string, TilePrefs>; seq?: Record<string, string[]>; size?: Record<string, Size>; hidden?: string[] };

export const EMPTY: Custom = {};
const NONE: TilePrefs = {};
const prune = <T extends object>(o: T): T => Object.fromEntries(Object.entries(o).filter(([, v]) => v != null && v !== '' && !(Array.isArray(v) && !v.length) && !(typeof v === 'object' && !Array.isArray(v) && !Object.keys(v as object).length))) as T;
/** Canonical form: no empty settings, so "nothing customised" is always `{}`. */
export function tidy(c: Custom): Custom {
  const tiles = prune(Object.fromEntries(Object.entries(c.tiles ?? {}).map(([k, v]) => [k, prune(v)]))) as Record<string, TilePrefs>;
  return prune({ tiles, seq: prune(c.seq ?? {}), size: prune(c.size ?? {}), hidden: c.hidden ?? [] });
}
export const isCustom = (c: Custom) => Object.keys(tidy(c)).length > 0;
export const tileIsCustom = (c: Custom, id: string) => !!(c.tiles?.[id] && Object.keys(prune(c.tiles[id])).length) || !!c.size?.[id];

/* ---------- store: one working copy per page path ---------- */
const who = () => {
  try {
    const sub = JSON.parse(atob((localStorage.getItem('token') ?? '').split('.')[1] ?? ''))?.sub ?? '';
    return `${localStorage.getItem('tenant_slug') ?? ''}:${sub}`;
  } catch { return ''; }
};
const keyOf = (path: string) => `idash.custom.v1:${who()}:${path}`;
const cache = new Map<string, Custom>();
const subs = new Set<() => void>();
const emit = () => subs.forEach((f) => f());

export const customStore = {
  subscribe: (f: () => void) => { subs.add(f); return () => { subs.delete(f); }; },
  get(path: string): Custom {
    const hit = cache.get(path);
    if (hit) return hit;
    let c: Custom = EMPTY;
    try { const raw = localStorage.getItem(keyOf(path)); if (raw) c = tidy(JSON.parse(raw)); } catch { /* private mode / bad JSON */ }
    cache.set(path, c);
    return c;
  },
  /** true when this browser holds a working copy for the page (even an empty one after a reset). */
  has(path: string): boolean { try { return localStorage.getItem(keyOf(path)) != null; } catch { return false; } },
  set(path: string, next: Custom | ((c: Custom) => Custom)) {
    const c = tidy(typeof next === 'function' ? next(customStore.get(path)) : next);
    cache.set(path, c);
    try { localStorage.setItem(keyOf(path), JSON.stringify(c)); } catch { /* private mode */ }
    emit();
  },
};

/** One customisation per page KIND: /assets/60 and /assets/61 share '/assets/:id'. */
export const pageKey = (path: string) => path.replace(/\/(\d+|[0-9a-f]{8}-[0-9a-f-]{27,})(?=\/|$)/gi, '/:id') || '/';

export function useCustom(): { path: string; custom: Custom; update: (f: (c: Custom) => Custom) => void } {
  const path = pageKey(usePathname() ?? '/');
  const custom = useSyncExternalStore(customStore.subscribe, () => customStore.get(path), () => EMPTY);
  const update = useCallback((f: (c: Custom) => Custom) => customStore.set(path, f), [path]);
  return { path, custom, update };
}
export const prefsOf = (c: Custom, id: string | null): TilePrefs => (id && c.tiles?.[id]) || NONE;
export const setTilePrefs = (c: Custom, id: string, p: Partial<TilePrefs>): Custom => ({ ...c, tiles: { ...c.tiles, [id]: { ...c.tiles?.[id], ...p } } });
export const resetTile = (c: Custom, id: string): Custom => {
  const tiles = { ...c.tiles }; delete tiles[id];
  const size = { ...c.size }; delete size[id];
  return { ...c, tiles, size, hidden: (c.hidden ?? []).filter((h) => h !== id) };
};

/* ---------- ephemeral UI state: layout edit mode, the open tile panel ---------- */
export type Ui = { editing: boolean; panel: { tileId: string; x: number; y: number } | null };
let ui: Ui = { editing: false, panel: null };
const uiSubs = new Set<() => void>();
export const uiStore = {
  subscribe: (f: () => void) => { uiSubs.add(f); return () => { uiSubs.delete(f); }; },
  get: () => ui,
  set: (p: Partial<Ui>) => { ui = { ...ui, ...p }; uiSubs.forEach((f) => f()); },
};
const UI0: Ui = { editing: false, panel: null };
export const useUi = () => useSyncExternalStore(uiStore.subscribe, uiStore.get, () => UI0);

/* ---------- tiles on the page ---------- */
export type TileInfo = { id: string; title: string; el: HTMLElement; group: string; movable: boolean };
const slug = (s: string) => s.toLowerCase().normalize('NFKD').replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 60) || 'tile';
const headingOf = (tile: HTMLElement) => tile.querySelector<HTMLElement>('[data-tile-title],h2,h3,h4');
/** The tile's own (uncustomised) title. */
export function tileTitle(tile: HTMLElement): string {
  const h = headingOf(tile);
  return (tile.getAttribute('data-tile-title') || tile.getAttribute('aria-label') || h?.getAttribute('data-title-orig') || h?.textContent || 'Tile').trim();
}
/** Stable id of a tile on its page: a slug of its title (numbered when two tiles share one). */
export function ensureTileId(tile: HTMLElement): string {
  const have = tile.getAttribute('data-tile-id');
  if (have) return have;
  const base = slug(tileTitle(tile));
  let id = base;
  for (let i = 2; document.querySelector(`[data-tile-id="${id}"]`); i++) id = `${base}-${i}`;
  tile.setAttribute('data-tile-id', id);
  return id;
}

let tiles: TileInfo[] = [];
const tileSubs = new Set<() => void>();
export const tilesStore = {
  subscribe: (f: () => void) => { tileSubs.add(f); return () => { tileSubs.delete(f); }; },
  get: () => tiles,
};
const NO_TILES: TileInfo[] = [];
export const useTiles = () => useSyncExternalStore(tilesStore.subscribe, tilesStore.get, () => NO_TILES);

const sel = (id: string) => `[data-tile-id="${id}"]`;
const childKey = (el: Element, nth: number) => (el.hasAttribute('data-tile') ? el.getAttribute('data-tile-id')! : `#${nth}`);

/** The order of a group's children after applying a stored sequence (unknown children keep their place). */
export function orderKeys(dom: string[], seq: string[] | undefined): string[] {
  if (!seq?.length) return dom;
  const out = seq.filter((k) => dom.includes(k));
  dom.forEach((k, i) => {
    if (out.includes(k)) return;
    const prev = dom.slice(0, i).reverse().find((p) => out.includes(p));
    out.splice(prev ? out.indexOf(prev) + 1 : 0, 0, k);
  });
  return out;
}

/**
 * Find the tiles under `root`, give each an id and a group (its row container), apply renamed titles,
 * and return the layout CSS for `custom`. Called by <TileRuntime> whenever the page or the settings change.
 */
export function scanTiles(root: HTMLElement, custom: Custom): string {
  const css: string[] = [];
  const found = Array.from(root.querySelectorAll<HTMLElement>('[data-tile]'));
  const byParent = new Map<HTMLElement, HTMLElement[]>();
  for (const el of found) {
    ensureTileId(el);
    const p = el.parentElement!;
    byParent.set(p, [...(byParent.get(p) ?? []), el]);
  }
  const next: TileInfo[] = [];
  byParent.forEach((els, parent) => {
    const group = els[0].getAttribute('data-tile-id')!;
    parent.setAttribute('data-tile-group', group);
    const pcs = getComputedStyle(parent);
    const grid = pcs.display.includes('grid'), flex = pcs.display.includes('flex');
    const cols = grid ? pcs.gridTemplateColumns.split(/\s+(?![^(]*\))/).filter(Boolean).length || 1 : 1;
    let nth = 0;
    const kids = Array.from(parent.children).filter((k) => !k.hasAttribute('data-no-export'));
    const keys = kids.map((k) => childKey(k, k.hasAttribute('data-tile') ? 0 : ++nth));
    const seq = custom.seq?.[group];
    if (seq?.length && (grid || flex)) {
      const order = orderKeys(keys, seq);
      kids.forEach((k, i) => {
        const at = order.indexOf(keys[i]) + 1;
        css.push(k.hasAttribute('data-tile') ? `${sel(keys[i])}{order:${at}!important}` : `[data-tile-group="${group}"]>:nth-child(${Array.from(parent.children).indexOf(k) + 1}){order:${at}}`);
      });
    }
    for (const el of els) {
      const id = el.getAttribute('data-tile-id')!;
      const size = SIZES.find((s) => s.key === custom.size?.[id]);
      if (size) {
        if (grid) { const n = Math.max(1, Math.min(cols, Math.round(cols * size.frac))); css.push(`${sel(id)}{grid-column:span ${n} / span ${n}!important}`); }
        else if (flex && pcs.flexDirection.startsWith('row')) css.push(`${sel(id)}{flex:0 0 calc(${(size.frac * 100).toFixed(2)}% - ${pcs.columnGap === 'normal' ? '0px' : pcs.columnGap})!important;max-width:100%}`);
        else css.push(`${sel(id)}{width:${(size.frac * 100).toFixed(2)}%!important}`);
      }
      // renamed title: only the heading's own text node is changed, so React keeps working on it
      const prefs = prefsOf(custom, id);
      const h = headingOf(el);
      const node = h && Array.from(h.childNodes).find((n) => n.nodeType === 3 && n.nodeValue?.trim());
      if (h && node) {
        const orig = h.getAttribute('data-title-orig');
        if (prefs.title && prefs.title !== orig) {
          if (orig == null) h.setAttribute('data-title-orig', node.nodeValue ?? '');
          if (node.nodeValue !== prefs.title) node.nodeValue = prefs.title;
        } else if (orig != null && !prefs.title) { node.nodeValue = orig; h.removeAttribute('data-title-orig'); }
      }
      if (prefs.values === false) el.setAttribute('data-tile-values', 'off'); else el.removeAttribute('data-tile-values');
      if (tileIsCustom(custom, id)) el.setAttribute('data-tile-custom', ''); else el.removeAttribute('data-tile-custom');
      next.push({ id, title: tileTitle(el), el, group, movable: grid || flex });
    }
  });
  for (const id of custom.hidden ?? []) css.push(`${sel(id)}{display:none!important}`);
  const same = next.length === tiles.length && next.every((t, i) => t.id === tiles[i].id && t.el === tiles[i].el && t.title === tiles[i].title && t.group === tiles[i].group);
  if (!same) { tiles = next; tileSubs.forEach((f) => f()); }
  return css.join('\n');
}

/** Move a tile one step, or next to another tile of the same group. Returns the new customisation. */
export function moveTile(c: Custom, all: TileInfo[], id: string, to: { step: -1 | 1 } | { target: string; after: boolean }): Custom {
  const me = all.find((t) => t.id === id);
  if (!me) return c;
  const parent = me.el.parentElement!;
  let nth = 0;
  const dom = Array.from(parent.children).filter((k) => !k.hasAttribute('data-no-export')).map((k) => childKey(k, k.hasAttribute('data-tile') ? 0 : ++nth));
  const hidden = new Set(c.hidden ?? []);
  const order = orderKeys(dom, c.seq?.[me.group]).filter((k) => k !== id);
  const from = orderKeys(dom, c.seq?.[me.group]).indexOf(id);
  let at: number;
  if ('step' in to) {
    // step over hidden tiles so one press always moves the tile visibly
    at = from + to.step;
    const full = orderKeys(dom, c.seq?.[me.group]);
    while (at >= 0 && at < full.length && hidden.has(full[at])) at += to.step;
    at = Math.max(0, Math.min(order.length, at));
  } else {
    const t = order.indexOf(to.target);
    if (t < 0) return c;
    at = t + (to.after ? 1 : 0);
  }
  order.splice(at, 0, id);
  return { ...c, seq: { ...c.seq, [me.group]: order } };
}
