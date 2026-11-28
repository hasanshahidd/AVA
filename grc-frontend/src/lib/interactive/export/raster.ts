/**
 * Frozen copy -> pixels. No library: the copy is serialised into an SVG <foreignObject>, loaded as an
 * image and drawn on a canvas at 2x (sharp in a slide). Web fonts and images are embedded as data
 * URLs first, because an SVG image may not load anything from the network.
 */
import { mountFrozen, type Frozen } from './freeze';

const blobToDataUrl = (b: Blob) => new Promise<string>((res, rej) => {
  const r = new FileReader();
  r.onload = () => res(String(r.result)); r.onerror = () => rej(r.error);
  r.readAsDataURL(b);
});
const urlCache = new Map<string, Promise<string | null>>();
const inlineUrl = (url: string) => {
  if (!urlCache.has(url)) urlCache.set(url, fetch(url, { credentials: 'same-origin' }).then((r) => (r.ok ? r.blob() : Promise.reject(new Error(String(r.status))))).then(blobToDataUrl).catch(() => null));
  return urlCache.get(url)!;
};

let fontKey = '', fontCss: Promise<string> = Promise.resolve('');
/** @font-face rules for the faces the page has actually loaded, with their files embedded. */
export function embeddedFonts(): Promise<string> {
  const norm = (s: string) => s.replace(/["']/g, '').trim().toLowerCase();
  // "U+0000-00FF, U+0131" and "U+0-FF, U+131" are the same range written two ways
  const range = (s: string) => norm(s).split(',').map((r) => r.replace(/u\+/g, '').trim().split('-').map((h) => parseInt(h, 16).toString(16)).join('-')).join(',');
  const loaded = new Set<string>();
  document.fonts.forEach((f) => { if (f.status === 'loaded') loaded.add(`${norm(f.family)}|${f.weight}|${f.style}|${range(f.unicodeRange)}`); });
  const key = Array.from(loaded).sort().join(';');
  if (key === fontKey) return fontCss;
  fontKey = key;
  const jobs: Promise<string>[] = [];
  for (const sheet of Array.from(document.styleSheets)) {
    let rules: CSSRuleList;
    try { rules = sheet.cssRules; } catch { continue; }   // cross-origin sheet
    for (const rule of Array.from(rules)) {
      if (!(rule instanceof CSSFontFaceRule)) continue;
      const s = rule.style;
      const id = `${norm(s.getPropertyValue('font-family'))}|${s.getPropertyValue('font-weight') || '400'}|${s.getPropertyValue('font-style') || 'normal'}|${range(s.getPropertyValue('unicode-range') || 'U+0-10FFFF')}`;
      const m = /url\(["']?([^"')]+)["']?\)/.exec(s.getPropertyValue('src'));
      if (!m || !loaded.has(id)) continue;
      const abs = new URL(m[1], sheet.href ?? document.baseURI).toString();
      jobs.push(inlineUrl(abs).then((data) => (data ? rule.cssText.replace(/src:[^;}]+/, `src:url(${data})`) : '')));
    }
  }
  fontCss = Promise.all(jobs).then((a) => a.join(''));
  return fontCss;
}

/** Replace every <img src> and CSS url() in the copy with a data URL. */
async function inlineImages(root: HTMLElement) {
  const jobs: Promise<void>[] = [];
  root.querySelectorAll('img').forEach((img) => {
    const src = img.getAttribute('src');
    if (src && !src.startsWith('data:')) jobs.push(inlineUrl(src).then((d) => { if (d) img.setAttribute('src', d); else img.removeAttribute('src'); }));
  });
  root.querySelectorAll<HTMLElement>('[style*="url("]').forEach((el) => {
    const style = el.getAttribute('style') ?? '';
    const urls = Array.from(style.matchAll(/url\(["']?(https?:[^"')]+)["']?\)/g)).map((m) => m[1]);
    if (urls.length) jobs.push(Promise.all(urls.map(inlineUrl)).then((data) => {
      let s = style;
      urls.forEach((u, i) => { if (data[i]) s = s.split(u).join(data[i]!); });
      el.setAttribute('style', s);
    }));
  });
  await Promise.all(jobs);
}

export const MAX_SIDE = 16000, MAX_AREA = 120_000_000;

export type RasterOpts = {
  /** Pixels per CSS pixel. Default 2. Lowered automatically for very large pictures. */
  scale?: number;
  /** Space around the copy, filled with the page background so card shadows survive. */
  pad?: number;
  /** One or two caption lines drawn under the picture ("CAIVA · tenant · date · filters"). */
  footer?: string[];
  fontFamily?: string;
};

export async function rasterize(f: Frozen, o: RasterOpts = {}): Promise<HTMLCanvasElement> {
  const pad = o.pad ?? 0;
  const foot = o.footer?.filter(Boolean) ?? [];
  const footH = foot.length ? 14 + foot.length * 15 : 0;
  const W = Math.ceil(f.width + pad * 2), H = Math.ceil(f.height + pad * 2 + footH);
  let scale = o.scale ?? 2;
  scale = Math.min(scale, MAX_SIDE / W, MAX_SIDE / H, Math.sqrt(MAX_AREA / (W * H)));

  await inlineImages(f.el);
  const fonts = await embeddedFonts();
  const doc = document.implementation.createHTMLDocument('');
  const box = doc.createElement('div');
  // translateZ: makes this box the containing block of position:fixed descendants (the drill panel)
  box.setAttribute('style', `position:relative;width:${W}px;height:${H}px;overflow:hidden;background:${f.background};transform:translateZ(0);margin:0`);
  const st = doc.createElement('style');
  st.textContent = fonts;
  box.appendChild(st);
  const holder = doc.createElement('div');
  holder.setAttribute('style', `position:absolute;left:${pad}px;top:${pad}px;width:${Math.ceil(f.width)}px;height:${Math.ceil(f.height)}px;overflow:hidden`);
  holder.appendChild(mountFrozen(f, doc));
  box.appendChild(holder);
  if (foot.length) {
    const cap = doc.createElement('div');
    cap.setAttribute('style', `position:absolute;left:${Math.max(pad, 10)}px;right:${Math.max(pad, 10)}px;bottom:${Math.max(6, pad / 2)}px;font:500 10.5px/15px ${o.fontFamily ?? 'system-ui,sans-serif'};color:#64748B;white-space:nowrap;overflow:hidden`);
    foot.forEach((line, i) => { const d = doc.createElement('div'); d.textContent = line; d.setAttribute('style', `overflow:hidden;text-overflow:ellipsis${i === 0 ? ';color:#334155;font-weight:600' : ''}`); cap.appendChild(d); });
    box.appendChild(cap);
  }
  // eslint-disable-next-line no-control-regex
  const xml = new XMLSerializer().serializeToString(box).replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F]/g, '');
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${Math.round(W * scale)}" height="${Math.round(H * scale)}" viewBox="0 0 ${W} ${H}"><foreignObject x="0" y="0" width="${W}" height="${H}">${xml}</foreignObject></svg>`;
  const img = new Image();
  img.decoding = 'sync';
  await new Promise<void>((res, rej) => {
    img.onload = () => res();
    img.onerror = () => rej(new Error('The browser could not draw this view as a picture.'));
    img.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
  });
  try { await img.decode(); } catch { /* already decoded */ }
  const canvas = document.createElement('canvas');
  canvas.width = Math.round(W * scale); canvas.height = Math.round(H * scale);
  const ctx = canvas.getContext('2d')!;
  ctx.fillStyle = f.background; ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
  return canvas;
}

export const canvasBlob = (c: HTMLCanvasElement, type = 'image/png', quality?: number) => new Promise<Blob>((res, rej) =>
  c.toBlob((b) => (b ? res(b) : rej(new Error('The picture is too large for this browser.'))), type, quality));

export function downloadBlob(filename: string, blob: Blob) {
  const url = URL.createObjectURL(blob);
  const a = Object.assign(document.createElement('a'), { href: url, download: filename });
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 4000);
}

/**
 * Put a PNG on the clipboard (paste into email or slides). Needs a secure page and a focused tab.
 * Pass the PROMISE of the picture and call this straight from the click: the browser only allows a
 * clipboard write during the user's gesture, and drawing a large view takes longer than that.
 */
export async function copyBlob(blob: Blob | Promise<Blob>) {
  if (!navigator.clipboard || typeof ClipboardItem === 'undefined') throw new Error('This browser does not allow copying pictures.');
  await navigator.clipboard.write([new ClipboardItem({ 'image/png': blob })]);
}
