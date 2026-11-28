/**
 * freeze(el) — an exact, self-contained copy of what is on screen.
 *
 * The node is cloned and every element gets its COMPUTED style written inline (plus rules for
 * ::before / ::after / ::placeholder), so the copy no longer depends on the app's stylesheets, media
 * queries, CSS variables or parents. Scroll positions, form values, canvases and stuck table headers
 * are carried over. The same frozen copy feeds every export:
 *   - PNG / clipboard / PDF file: drawn through an SVG <foreignObject> (raster.ts)
 *   - print / vector PDF: mounted in a shadow root so paper media queries cannot reflow it (print.tsx)
 * That is why a download always looks like the screen, including a personalised tile or layout.
 *
 * Size is kept down by writing a property only when it differs from the browser default for that tag
 * or from the parent's value (the second test keeps inherited properties correct without a list).
 */
const HTML_NS = 'http://www.w3.org/1999/xhtml';
const SVG_NS = 'http://www.w3.org/2000/svg';
// Not needed for a still picture, or duplicated by a physical property that is also listed.
const SKIP = /^(animation|transition|cursor$|will-change$|inset-|(min-|max-)?(block|inline)-size$|(margin|padding|border|scroll-margin|scroll-padding)-(block|inline)|scroll-|overscroll|view-t|anchor|timeline|contain-intrinsic|container|content-visibility|pointer-events$|user-select$|-webkit-user|-webkit-tap|app-region|interactivity|field-sizing|caret|resize$|break-|page|orphans$|widows$)/;
/** Elements that must never be cut by a page break (tiles, cards, table rows, list rows). */
export const KEEP = '[data-tile],[data-print-keep],section,article,tr,li,nav>a';
const DROP = new Set(['script', 'style', 'link', 'noscript', 'template', 'iframe']);

// A width whose computed value is 0 while its style is `none` (so the "default" reads 0px) but whose real
// initial value is `medium`: once the style is copied, the width must be copied too or a 3px line appears.
const ALWAYS = /^(border-(top|right|bottom|left)-width|outline-width|column-rule-width)$/;
let PROPS: string[] | null = null;
const props = () => (PROPS ??= Array.from(getComputedStyle(document.documentElement)).filter((p) => !p.startsWith('--') && !SKIP.test(p)));

let frame: HTMLIFrameElement | null = null;
const DEF = new Map<string, string[]>();
/** Browser-default computed values for a tag, read in a clean standards-mode iframe (no app CSS). */
function defaultsOf(el: Element, P: string[]): string[] {
  // an <a> only gets the link defaults (underline, link colour) when it has an href
  const link = el.localName === 'a' && el.hasAttribute('href');
  const type = el.localName === 'input' ? `:${el.getAttribute('type') ?? ''}` : link ? ':link' : '';
  const key = `${el.namespaceURI === HTML_NS ? '' : el.namespaceURI}|${el.localName}${type}`;
  const hit = DEF.get(key);
  if (hit) return hit;
  if (!frame?.isConnected) {
    frame = document.createElement('iframe');
    frame.setAttribute('aria-hidden', 'true');
    frame.tabIndex = -1;
    frame.style.cssText = 'position:fixed;left:-9999px;top:0;width:10px;height:10px;border:0;visibility:hidden';
    document.body.appendChild(frame);
    const d = frame.contentDocument!;
    d.open(); d.write('<!doctype html><html><body><div id="b" style="display:none"><svg id="s"></svg></div></body></html>'); d.close();
  }
  const doc = frame.contentDocument!;
  const probe = doc.createElementNS(el.namespaceURI ?? HTML_NS, el.localName);
  if (link) probe.setAttribute('href', '#');
  else if (type) probe.setAttribute('type', el.getAttribute('type') ?? '');
  (el.namespaceURI === SVG_NS && el.localName !== 'svg' ? doc.getElementById('s')! : doc.getElementById('b')!).appendChild(probe);
  const cs = doc.defaultView!.getComputedStyle(probe);
  const out = P.map((p) => cs.getPropertyValue(p));
  probe.remove();
  DEF.set(key, out);
  return out;
}

const zoomOf = (el: Element | null): number => (el ? ((el as unknown as { currentCSSZoom?: number }).currentCSSZoom ?? 1) : 1);

export type Frozen = {
  /** The frozen clone. Mount it inside a wrapper carrying `zoom` (see mountFrozen). */
  el: HTMLElement;
  /** Rules for pseudo-elements, to put in a <style> next to the clone. */
  css: string;
  /** Size on screen, in CSS pixels. */
  width: number; height: number;
  /** Effective CSS zoom of the original's parent (the Performance page runs at 0.8). */
  zoom: number;
  /** Vertical spans (top, bottom — screen pixels from the top of the copy) that must stay on one sheet. */
  keeps: [number, number][];
  background: string;
};

export type FreezeOpts = {
  /** Whole content instead of the scrolled window: height follows the content, nothing is clipped. */
  full?: boolean;
  /** For paper: containers of tiles may grow so a tile can move to the next sheet without overlap. */
  flow?: boolean;
};

export function freeze(src: HTMLElement, o: FreezeOpts = {}): Frozen {
  const P = props();
  // create the defaults sandbox BEFORE cloning: it is appended to <body>, and a copy of <body> taken first
  // would have one child fewer than the original it is walked against
  const spanDef = defaultsOf(document.createElement('span'), P);
  const iTransform = P.indexOf('transform');
  const always = P.map((p) => ALWAYS.test(p));
  const iWrap = P.indexOf('text-wrap-mode');
  const range = document.createRange();
  const clone = src.cloneNode(true) as HTMLElement;
  const css: string[] = [];
  const drop: Element[] = [];
  const swap: [Element, Element][] = [];
  const rootRect = src.getBoundingClientRect();
  const keeps: [number, number][] = [];
  const holdsKeep = new Set<Element>();
  src.querySelectorAll(KEEP).forEach((k) => {
    const r = k.getBoundingClientRect();
    if (r.height > 0) keeps.push([r.top - rootRect.top + (o.full ? src.scrollTop * zoomOf(src) : 0), r.bottom - rootRect.top + (o.full ? src.scrollTop * zoomOf(src) : 0)]);
  });
  // Only the containers of TILES may grow on paper. A scrolling list inside a tile keeps its window
  // (as on screen) — its full data goes out as rows — so nothing can spill over the tile below it.
  src.querySelectorAll('[data-tile],[data-print-keep]').forEach((k) => {
    for (let a = k.parentElement; a && a !== src.parentElement && !holdsKeep.has(a); a = a.parentElement) holdsKeep.add(a);
  });
  let n = 0;

  const walk = (a: Element, b: Element | undefined, parent: string[] | null, shift: { x: number; y: number } | null) => {
    if (!b) return;
    if (DROP.has(a.localName) || a.hasAttribute('data-no-export')) { drop.push(b); return; }
    const cs = getComputedStyle(a);
    if (cs.display === 'none') { drop.push(b); return; }
    const vals = P.map((p) => cs.getPropertyValue(p));
    const def = defaultsOf(a, P);
    const out: string[] = [];
    for (let i = 0; i < P.length; i++) if (!parent || always[i] || vals[i] !== def[i] || vals[i] !== parent[i]) out.push(`${P[i]}:${vals[i]}`);

    // carry the scroll position of the parent, and keep a stuck table header where it is on screen
    const moves: string[] = [];
    if (shift) moves.push(`translate(${-shift.x}px,${-shift.y}px)`);
    if (parent && cs.position === 'sticky' && (a.localName === 'th' || a.localName === 'td') && a.parentElement) {
      const d = (a.getBoundingClientRect().top - a.parentElement.getBoundingClientRect().top) / zoomOf(a);
      if (Math.abs(d) > 0.5) moves.push(`translateY(${d}px)`);
    }
    if (moves.length) out.push(`transform:${moves.join(' ')}${vals[iTransform] && vals[iTransform] !== 'none' ? ` ${vals[iTransform]}` : ''}`);
    // Text that sits on one line on screen must stay on one line: at another scale (paper, 2x) glyph
    // widths round differently and a label that just fitted would otherwise wrap inside its fixed box.
    if (parent && vals[iWrap] === 'wrap') {
      let bottom: number | null = null, one = false;
      for (let n = a.firstChild; n; n = n.nextSibling) {
        if (n.nodeType !== 3 || !n.nodeValue?.trim()) continue;
        range.selectNode(n);
        const rects = range.getClientRects();
        one = rects.length > 0;
        for (let i = 0; i < rects.length && one; i++) { if (bottom == null) bottom = rects[i].bottom; else if (Math.abs(rects[i].bottom - bottom) > 2) one = false; }
        if (!one) break;
      }
      if (one) out.push('white-space:nowrap');
    }
    // a label that fits on screen must not gain an ellipsis from a sub-pixel difference at another scale
    if (parent && cs.textOverflow === 'ellipsis' && a.scrollWidth <= a.clientWidth) out.push('text-overflow:clip');
    // a still picture has no scrollbars: the scroll position is already carried by the translate above
    if (/(auto|scroll)/.test(cs.overflowX + cs.overflowY)) out.push('overflow:hidden');
    if (o.flow && parent) {
      if (a.matches(KEEP)) out.push('break-inside:avoid', 'page-break-inside:avoid');
      else if (holdsKeep.has(a)) out.push('height:auto', 'max-height:none', 'overflow:visible');
    }
    b.removeAttribute('class');
    b.setAttribute('style', out.join(';'));

    for (const ps of ['::before', '::after']) {
      const pcs = getComputedStyle(a, ps);
      const content = pcs.getPropertyValue('content');
      if (!content || content === 'none' || content === 'normal') continue;
      const rule: string[] = [];
      for (let i = 0; i < P.length; i++) { const v = pcs.getPropertyValue(P[i]); if (always[i] || v !== vals[i] || v !== spanDef[i]) rule.push(`${P[i]}:${v}`); }
      const cls = `fz${n++}`;
      css.push(`.${cls}${ps}{${rule.join(';')}}`);
      b.classList.add(cls);
    }
    if (a instanceof HTMLInputElement) {
      if (a.type === 'checkbox' || a.type === 'radio') { if (a.checked) b.setAttribute('checked', ''); else b.removeAttribute('checked'); }
      else if (a.type !== 'password' && a.type !== 'file') b.setAttribute('value', a.value);
    } else if (a instanceof HTMLTextAreaElement) b.textContent = a.value;
    else if (a instanceof HTMLOptionElement) { if (a.selected) b.setAttribute('selected', ''); else b.removeAttribute('selected'); }
    else if (a instanceof HTMLImageElement) { b.setAttribute('src', a.currentSrc || a.src); b.removeAttribute('srcset'); b.removeAttribute('loading'); }
    else if (a instanceof HTMLAnchorElement && a.href) b.setAttribute('href', a.href);
    else if (a instanceof HTMLCanvasElement) {
      try { const img = document.createElement('img'); img.src = a.toDataURL(); img.setAttribute('style', out.join(';')); swap.push([b, img]); } catch { /* tainted canvas: left empty */ }
    }
    if ((a instanceof HTMLInputElement || a instanceof HTMLTextAreaElement) && !a.value && a.placeholder) {
      const pcs = getComputedStyle(a, '::placeholder');
      const cls = `fz${n++}`;
      css.push(`.${cls}::placeholder{color:${pcs.color};opacity:${pcs.opacity};font-style:${pcs.fontStyle}}`);
      b.classList.add(cls);
    }

    const scrolled = (a !== src || !(o.full || o.flow)) && (a.scrollTop || a.scrollLeft) ? { x: a.scrollLeft, y: a.scrollTop } : null;
    const ac = a.children, bc = b.children;
    for (let i = 0; i < ac.length; i++) walk(ac[i], bc[i], vals, scrolled);
  };
  walk(src, clone, null, null);
  drop.forEach((e) => e.remove());
  swap.forEach(([from, to]) => from.replaceWith(to));

  // The copy stands on its own: no margin, no fixed/absolute placement, no fade from a busy parent.
  const root = ['margin:0', 'top:auto', 'left:auto', 'right:auto', 'bottom:auto', 'float:none', 'max-width:none', 'transform:none'];
  const pos = getComputedStyle(src).position;
  root.push(`position:${pos === 'static' ? 'static' : 'relative'}`);
  if (o.full || o.flow) root.push('height:auto', 'max-height:none', 'overflow:visible');
  clone.setAttribute('style', `${clone.getAttribute('style')};${root.join(';')}`);

  let bg = 'rgb(255, 255, 255)';
  // the colour BEHIND the copy (the page canvas around a card); for a whole page, its own
  for (let a: Element | null = o.full ? src : (src.parentElement ?? src); a; a = a.parentElement) {
    const c = getComputedStyle(a).backgroundColor;
    if (c && c !== 'transparent' && !/rgba\(.*,\s*0\)$/.test(c)) { bg = c; break; }
  }
  const own = zoomOf(src);
  return {
    el: clone, css: css.join(''), zoom: zoomOf(src.parentElement), keeps, background: bg,
    width: rootRect.width,
    height: o.full ? Math.max(rootRect.height, src.scrollHeight * own) : rootRect.height,
  };
}

/** A wrapper holding the frozen copy at the same on-screen scale as the original. */
export function mountFrozen(f: Frozen, doc: Document = document): HTMLElement {
  const wrap = doc.createElement('div');
  wrap.setAttribute('style', `zoom:${f.zoom};display:block`);
  if (f.css) { const st = doc.createElement('style'); st.textContent = f.css; wrap.appendChild(st); }
  wrap.appendChild(f.el);
  return wrap;
}
