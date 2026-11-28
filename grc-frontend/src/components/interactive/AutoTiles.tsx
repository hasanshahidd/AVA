'use client';

/**
 * <AutoTiles> — the kit's safety net, mounted once by ExportHost: EVERY card on EVERY page is a tile.
 *
 *   1. a card a page did not mark — any rounded, framed, filled panel, whatever class or inline style
 *      draws it — is tagged `data-tile`, so it is in the page image / PDF / print, the layout editor and
 *      the workbook;
 *   2. a tile without its own <TileMenu> gets the "⋯" in its top-right corner (image, data as shown,
 *      PDF, print, customize, hide).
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
import { TileMenu } from './TileMenu';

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
[data-auto-menu="hover"]{opacity:0}
[data-tile]:hover>[data-auto-menu],[data-auto-menu]:focus-within{opacity:1;box-shadow:0 1px 4px rgba(15,23,42,.2)}
@media print{[data-auto-menu]{display:none}}
`;

type Slot = { el: HTMLElement; holder: HTMLElement; title: string };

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
      main.querySelectorAll<HTMLElement>('[data-tile]').forEach((el) => {
        if (held.has(el) || !TAGS.has(el.tagName) || el.closest('[data-no-tile]') || !big(el, MENU_W, MENU_H)) return;
        if (Array.from(el.querySelectorAll('[data-tile-menu]')).some((m) => m.closest('[data-tile]') === el)) return;
        const holder = document.createElement('span');
        // the corner is free (card padding): the "⋯" rests there, faint. Something is drawn in the corner (a table
        // header, a button) or the card is off screen: the "⋯" shows on hover / keyboard focus only, so it never covers content.
        const r = el.getBoundingClientRect();
        const at = r.top >= 0 && r.top + 26 <= window.innerHeight ? document.elementFromPoint(r.right - 15, r.top + 15) : null;
        const free = !!at && (at === el || (el.contains(at) && !at.closest('button,a,input,select,th,td,[role="button"]')
          && !Array.from(at.childNodes).some((n) => n.nodeType === 3 && (n.textContent ?? '').trim())));
        holder.setAttribute('data-auto-menu', free ? '' : 'hover');
        holder.setAttribute('data-no-export', '');
        el.appendChild(holder);
        el.setAttribute('data-auto-menu-host', '');
        held.set(el, { el, holder, title: tileTitle(el) });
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
    mo.observe(main, { childList: true, subtree: true });
    window.addEventListener('resize', soon);
    return () => {
      mo.disconnect(); window.removeEventListener('resize', soon); if (timer) window.clearTimeout(timer); late.forEach((t) => window.clearTimeout(t));
      held.forEach((s, el) => { s.holder.remove(); el.removeAttribute('data-auto-menu-host'); });
      setSlots([]);
    };
  }, [path]);

  return <>{slots.map((s) => createPortal(<TileMenu title={s.title} />, s.holder, s.el.getAttribute('data-tile-id') ?? s.title))}</>;
}
