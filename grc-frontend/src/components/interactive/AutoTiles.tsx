'use client';

/**
 * <AutoTiles> — the kit's safety net, mounted once by ExportHost: EVERY card on EVERY page is a tile.
 *
 *   1. a card a page did not mark — any rounded, framed, filled panel, whatever class or inline style
 *      draws it — is tagged `data-tile`, so it is in the page image / PDF / print, the layout editor and
 *      the workbook;
 *   2. a tile without its own <TileMenu> gets the "⋯" in its top-right corner (image, data as shown,
 *      PDF, print, customize, hide);
 *   3. EVERY tile, whatever its size, has those tools: a small tile (a KPI tile, a one-line strip) has no
 *      resting "⋯" (it would cover its content) - its "⋯" appears on hover and on keyboard focus, and a
 *      right-click anywhere on any tile opens the same menu at the pointer. A small tile's menu also knows
 *      the records behind its headline number (its largest drill), so "View as table" and CSV / Excel with
 *      all rows are there too. Inside a tile a drill element or a chart mark keeps its own right-click menu.
 *
 * A page that knows the records behind a card still writes `data-tile` + <TileMenu entity=…> itself
 * (KIT.md §10): that adds "View as table" and "all rows" to the same menu, and this component leaves it alone.
 * Opt out with `data-no-tile` on the card or an ancestor.
 *
 * The "⋯" is an absolutely positioned child appended to the card (layout-neutral) and rendered through a
 * portal; nothing React owns is changed. shortcut: a card is recognised by its look (computed radius,
 * frame, fill, size), so a flat, frameless block needs `data-tile` written on it by the page.
 */
import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { usePathname } from 'next/navigation';
import { tileTitle } from '@/lib/interactive/export/custom';
import { parseTarget } from '@/lib/interactive/filters';
import type { EntityKey } from '@/lib/interactive/entities';
import { TILE_MENU_EVENT, TileMenu } from './TileMenu';

const TAGS = new Set(['DIV', 'SECTION', 'ARTICLE', 'ASIDE', 'LI']);
const RADIUS = 8;                     // px: the product's cards are 10–14, chips and inputs are smaller or not this big
/** never a tile: overlays, forms, anything interactive as a whole, table internals */
const SKIP = '[role="dialog"],[aria-modal="true"],[data-drill-drawer],[data-idash-menu],[data-no-export],[data-no-tile],[data-auto-menu],form,table,button,a,label,nav,[role="menu"],[role="listbox"]';
const TILE_W = 180, TILE_H = 70;      // smaller than this is a chip or a toolbar, not a card
const MENU_W = 220, MENU_H = 96;      // a tile this size has room for its own "⋯"
const MAX_REPEAT = 12;                // more same-parent cards than this is a list of records, not a dashboard

export const AUTO_TILE_CSS = `
:where([data-auto-menu-host]){position:relative}
[data-auto-menu]{position:absolute;top:4px;right:4px;z-index:3;margin:0!important;border:0!important;border-radius:999px;background:rgba(255,255,255,.92);opacity:.6;transition:opacity .15s}
[data-auto-menu="hover"],[data-auto-menu="focus"]{opacity:0}
[data-auto-menu][data-auto-pos="br"]{top:auto;bottom:4px}
[data-auto-menu="focus"]{pointer-events:none}
[data-auto-menu="focus"]:focus-within{pointer-events:auto}
[data-tile]:hover>[data-auto-menu]:not([data-auto-menu="focus"]),[data-auto-menu]:focus-within{opacity:1;box-shadow:0 1px 4px rgba(15,23,42,.2)}
@media print{[data-auto-menu]{display:none}}
`;

/** `drill` = the encoded target of a small tile's headline number (its record list), when it has one */
type Slot = { el: HTMLElement; holder: HTMLElement; title: string; drill?: string; key: string };
let slotSeq = 0;   // React key of a slot: two cards can share a title ("Card") and have no data-tile-id yet at first render

/** The records behind a small tile: the target of its headline number = the drill drawn in the largest type. */
function headline(el: HTMLElement): string | undefined {
  let best: string | undefined, size = 0;
  el.querySelectorAll<HTMLElement>('[data-drill-target][data-drill-count]').forEach((d) => {
    const s = parseFloat(getComputedStyle(d).fontSize) || 0;
    if (s > size) { size = s; best = d.getAttribute('data-drill-target') ?? undefined; }
  });
  return best;
}
/** Never the tile menu: these keep the browser's or their own right-click (a drill / chart mark opens its drill menu). */
const OWN_MENU = 'a[href],input,textarea,select,[contenteditable="true"],[data-drill],[data-no-tile],[data-idash-menu],.recharts-bar-rectangle,.recharts-pie-sector,.recharts-dot,.recharts-active-dot';

const big = (el: HTMLElement, w: number, h: number) => { const r = el.getBoundingClientRect(); return r.width >= w && r.height >= h; };

// Looked at: not drawn as a card. Verdicts are cached (sizes are not), but only once the page's styles are in:
// a route's stylesheet can arrive after its first paint, and a card judged before that would stay "plain" for good.
const plain = new WeakSet<Element>();
let stylesIn = false;
function drawnAsCard(el: HTMLElement): boolean {
  if (plain.has(el)) return false;
  const cs = getComputedStyle(el);
  const framed = ((parseFloat(cs.borderTopWidth) || 0) >= 1 && cs.borderTopStyle !== 'none') || (!!cs.boxShadow && cs.boxShadow !== 'none');
  const filled = cs.backgroundColor !== 'rgba(0, 0, 0, 0)' && cs.backgroundColor !== 'transparent' || cs.backgroundImage !== 'none';
  const ok = (parseFloat(cs.borderTopLeftRadius) || 0) >= RADIUS && framed && filled && cs.position !== 'absolute' && cs.position !== 'fixed';
  if (!ok && stylesIn) plain.add(el);
  return ok;
}

/** Tag the cards nobody marked. Returns nothing; the tiles are read back from the DOM. */
function tagCards(main: HTMLElement) {
  // a card tagged while the page was still loading may turn out to be a wrapper once its inner cards render
  main.querySelectorAll<HTMLElement>('[data-auto-tile]').forEach((el) => {
    const inner = Array.from(el.querySelectorAll<HTMLElement>('div,section,article,aside,li')).filter((o) => o.offsetWidth >= MENU_W && o.offsetHeight >= MENU_H && drawnAsCard(o) && !o.closest(SKIP));
    if (inner.length >= 2) for (const a of ['data-tile', 'data-auto-tile', 'data-tile-id', 'data-tile-title']) el.removeAttribute(a);
  });
  const cands = Array.from(main.querySelectorAll<HTMLElement>('div,section,article,aside,li')).filter((el) =>
    !el.hasAttribute('data-tile') && el.offsetWidth >= TILE_W && el.offsetHeight >= TILE_H && drawnAsCard(el)
    && !el.closest(SKIP) && !el.parentElement?.closest('[data-tile]'));           // not an overlay, not part of a tile already
  const perParent = new Map<Element, number>();
  for (const el of cands) perParent.set(el.parentElement!, (perParent.get(el.parentElement!) ?? 0) + 1);
  const roomy = cands.filter((el) => el.offsetWidth >= MENU_W && el.offsetHeight >= MENU_H);
  const tagged: HTMLElement[] = [];
  for (const el of cands) {                                                         // document order: an outer card is met before its inner ones
    if (tagged.some((t) => t.contains(el))) continue;                               // inside a card tagged just now
    if ((perParent.get(el.parentElement!) ?? 0) > MAX_REPEAT) continue;            // a list of record cards
    // a layout wrapper (it holds marked tiles, or two or more full cards): its inner cards are the tiles
    if (el.querySelector('[data-tile]') || roomy.filter((o) => o !== el && el.contains(o)).length >= 2) continue;
    tagged.push(el);
    el.setAttribute('data-tile', '');
    el.setAttribute('data-auto-tile', '');
    if (!el.getAttribute('aria-label') && !el.querySelector('h2,h3,h4,[data-tile-title]')) {
      // the first emphasised text that reads as words (a bare number is a value, not a name)
      const t = Array.from(el.querySelectorAll('h1,h5,h6,b,strong,[class*="font-semibold"],[class*="font-bold"],[class*="font-medium"],[style*="font-weight"]'))
        .map((x) => (x.textContent ?? '').replace(/\s+/g, ' ').trim()).find((x) => /[A-Za-z]{3}/.test(x) && x.length <= 80);
      el.setAttribute('data-tile-title', (t || 'Card').slice(0, 60));
    }
  }
}

export function AutoTiles() {
  const path = usePathname();
  const [slots, setSlots] = useState<Slot[]>([]);

  useEffect(() => {
    const main = document.querySelector<HTMLElement>('.cw-dashboard main');
    if (!main) return;
    let timer = 0;
    const held = new Map<HTMLElement, Slot>();
    const scan = () => {
      timer = 0;
      tagCards(main);
      let changed = false;
      held.forEach((s, el) => {
        // the card left the page, or the page rendered its own menu after all
        if (!el.isConnected || !s.holder.isConnected || !el.hasAttribute('data-tile') || Array.from(el.querySelectorAll('[data-tile-menu]')).some((m) => !s.holder.contains(m) && m.closest('[data-tile]') === el)) {
          s.holder.remove(); el.removeAttribute('data-auto-menu-host'); held.delete(el); changed = true;
        }
      });
      // a small tile's headline number changed its target (a page filter): its menu follows
      held.forEach((s) => { if (s.drill !== undefined || !big(s.el, MENU_W, MENU_H)) { const d = headline(s.el); if (d !== s.drill) { held.set(s.el, { ...s, drill: d }); changed = true; } } });
      main.querySelectorAll<HTMLElement>('[data-tile]').forEach((el) => {
        if (held.has(el) || !TAGS.has(el.tagName) || el.closest('[data-no-tile]')) return;
        if (Array.from(el.querySelectorAll('[data-tile-menu]')).some((m) => m.closest('[data-tile]') === el)) return;
        const holder = document.createElement('span');
        // the corner is free (card padding): the "⋯" rests there, faint. Something is drawn in the corner (a table
        // header, a button) or the card is off screen: the "⋯" shows on hover / keyboard focus only, so it never covers content.
        const r = el.getBoundingClientRect();
        const freeAt = (x: number, y: number) => {
          const at = y >= 0 && y <= window.innerHeight ? document.elementFromPoint(x, y) : null;   // off screen: not known to be free
          return !!at && (at === el || (el.contains(at) && !at.closest('button,a,input,select,th,td,[role="button"]')
            && !Array.from(at.childNodes).some((n) => n.nodeType === 3 && (n.textContent ?? '').trim())));
        };
        // the whole 26px button box must be free, not just its centre (V4 F37: "10 fiel⋯", "1 asse⋯")
        const boxFree = (cx: number, cy: number) => [-11, 0, 11].every((dx) => [-11, 0, 11].every((dy) => freeAt(cx + dx, cy + dy)));
        const small = !big(el, MENU_W, MENU_H);
        const top = boxFree(r.right - 17, r.top + 17);
        if (!small && top) holder.setAttribute('data-auto-menu', '');
        else {
          // a small tile never carries a resting "⋯": on hover in a free corner (top right, else bottom right);
          // with both corners in use it shows on keyboard focus only, and the right-click menu serves the mouse
          const bottom = !top && boxFree(r.right - 17, r.bottom - 17);
          holder.setAttribute('data-auto-menu', top || bottom ? 'hover' : 'focus');
          if (bottom) holder.setAttribute('data-auto-pos', 'br');
        }
        holder.setAttribute('data-no-export', '');
        el.appendChild(holder);
        el.setAttribute('data-auto-menu-host', '');
        held.set(el, { el, holder, title: tileTitle(el), drill: small ? headline(el) : undefined, key: `auto-${slotSeq += 1}` });
        changed = true;
      });
      if (changed) setSlots(Array.from(held.values()));
    };
    const soon = () => { if (!timer) timer = window.setTimeout(scan, 300); };
    soon();
    // late stylesheets and late data: look again, and only then start trusting "not a card" verdicts
    stylesIn = false;
    const late = [window.setTimeout(soon, 1500), window.setTimeout(() => { soon(); window.setTimeout(() => { stylesIn = true; }, 400); }, 4000)];
    const mo = new MutationObserver(soon);
    mo.observe(main, { childList: true, subtree: true, attributes: true, attributeFilter: ['data-drill-target'] });
    window.addEventListener('resize', soon);
    // Right-click on a tile = its "⋯" menu at the pointer (every tile: its own menu or the one added above).
    // On window, after React: a drill element, a chart mark or a table row that opened its own menu has already
    // prevented the default. Shift + right-click, a link, a field or selected text keep the browser's menu.
    const onContext = (e: MouseEvent) => {
      const t = e.target as HTMLElement | null;
      if (e.defaultPrevented || e.shiftKey || !t?.closest || !main.contains(t) || t.closest(OWN_MENU)) return;
      if (String(window.getSelection() ?? '').trim()) return;
      const tile = t.closest<HTMLElement>('[data-tile]');
      const btn = tile && Array.from(tile.querySelectorAll<HTMLElement>('[data-tile-menu]')).find((m) => m.closest('[data-tile]') === tile);
      if (!tile || !btn) return;
      e.preventDefault();
      const kb = e.clientX === 0 && e.clientY === 0, r = tile.getBoundingClientRect();        // Shift+F10 / Menu key: no pointer position
      btn.dispatchEvent(new CustomEvent(TILE_MENU_EVENT, { detail: { x: kb ? r.left + 12 : e.clientX, y: kb ? r.top + 12 : e.clientY } }));
    };
    window.addEventListener('contextmenu', onContext);
    return () => {
      window.removeEventListener('contextmenu', onContext);
      mo.disconnect(); window.removeEventListener('resize', soon); if (timer) window.clearTimeout(timer); late.forEach((t) => window.clearTimeout(t));
      held.forEach((s, el) => { s.holder.remove(); el.removeAttribute('data-auto-menu-host'); });
      setSlots([]);
    };
  }, [path]);

  return <>{slots.map((s) => {
    const t = s.drill ? parseTarget(s.drill) : null;                                           // already the full target: scope "none"
    return createPortal(t ? <TileMenu title={s.title} entity={t.entity as EntityKey} filters={t.filters} scope="none" /> : <TileMenu title={s.title} />,
      s.holder, s.key);
  })}</>;
}
