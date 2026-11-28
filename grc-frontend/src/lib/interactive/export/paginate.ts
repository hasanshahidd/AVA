/**
 * Pictures -> PDF sheets. Each strip is a rasterised frozen copy (a page, a tile, the drill panel, or a
 * chunk of a table). Strips are laid down the sheet and cut only BETWEEN tiles / rows (never through
 * one); every sheet repeats the header (title, filters, date) and the footer (tenant, page x of y);
 * a table that continues on the next sheet repeats its column header.
 */
import { imagesToPdf } from './files';
import type { JobCtl } from './jobs';
import { canvasBlob } from './raster';

export type Orientation = 'landscape' | 'portrait';
export type Strip = {
  canvas: HTMLCanvasElement;
  /** Size of the original in CSS pixels, and the spans that must not be cut (CSS px from its top). */
  cssWidth: number; cssHeight: number; keeps: [number, number][];
  /** Height (CSS px) of a column header to repeat when the strip continues on a new sheet. */
  head?: number;
  /** This strip is the next chunk of the table right above it: its own header is dropped unless a sheet starts here. */
  continues?: boolean;
  newPage?: boolean;
  /** A heading line drawn above the strip. */
  heading?: string;
};
export type Sheet = { orientation: Orientation; title: string; sub?: string; foot?: string; date: string; font: string };

const LONG = 1860;                       // page pixels on the long edge (~160 dpi on A4: sharp text, ~150 KB a sheet)
const SHORT = Math.round(LONG * 210 / 297);
export const pageBox = (o: Orientation) => {
  const W = o === 'landscape' ? LONG : SHORT, H = o === 'landscape' ? SHORT : LONG;
  const m = 56, top = m + 80, bottom = m + 36;
  return { W, H, m, top, cw: W - m * 2, ch: H - top - bottom };
};
/** Page pixels per CSS pixel for a view this wide: fill the sheet, but never blow a small tile up past 2.4x. */
export const fitScale = (cssWidth: number, o: Orientation, max = 2.4) => Math.min(max, pageBox(o).cw / cssWidth);

type Op = { strip: Strip; k: number; from: number; to: number; y: number } | { text: string; y: number };

export async function composePdf(strips: Strip[], sheet: Sheet, ctl?: JobCtl): Promise<Blob> {
  const box = pageBox(sheet.orientation);
  const pages: Op[][] = [];
  let cur: Op[] = [], y = 0;
  const flush = () => { pages.push(cur); cur = []; y = 0; };

  for (const s of strips) {
    const k = fitScale(s.cssWidth, sheet.orientation);
    const H = s.cssHeight * k, head = (s.head ?? 0) * k;
    const cuts = Array.from(new Set(s.keeps.flatMap(([t, b]) => [t * k, b * k])))
      .filter((c) => !s.keeps.some(([t, b]) => c > t * k + 1 && c < b * k - 1)).sort((a, b) => a - b);
    if (s.newPage && (y > 0 || cur.length)) flush();
    if (s.heading) {
      if (y + 46 + Math.min(H, 160) > box.ch) flush();
      cur.push({ text: s.heading, y }); y += 46;
    }
    let pos = s.continues && y > 0 ? head : 0;
    let guard = 0;
    while (pos < H - 0.5 && guard++ < 5000) {
      const atTop = y === 0;
      if (atTop && head && pos > head - 0.5 && pos > 0) { cur.push({ strip: s, k, from: 0, to: head, y }); y += head; }
      const avail = box.ch - y, left = H - pos;
      if (left <= avail) { cur.push({ strip: s, k, from: pos, to: H, y }); y += left + 18; pos = H; break; }
      const least = pos + Math.min(avail * 0.25, 140);
      const cut = cuts.filter((c) => c > least && c <= pos + avail).pop();
      if (cut == null) {
        if (!atTop) { flush(); continue; }                   // try again from the top of a fresh sheet
        cur.push({ strip: s, k, from: pos, to: pos + avail, y }); pos += avail; flush(); continue;   // taller than a sheet: hard cut
      }
      cur.push({ strip: s, k, from: pos, to: cut, y }); pos = cut; flush();
    }
  }
  if (cur.length || !pages.length) pages.push(cur);

  const out: { jpeg: Uint8Array; w: number; h: number; pt: [number, number] }[] = [];
  const pt: [number, number] = sheet.orientation === 'landscape' ? [841.89, 595.28] : [595.28, 841.89];
  for (let i = 0; i < pages.length; i++) {
    ctl?.progress(i, pages.length, `Sheet ${i + 1} of ${pages.length}`);
    const c = document.createElement('canvas');
    c.width = box.W; c.height = box.H;
    const g = c.getContext('2d')!;
    g.fillStyle = '#fff'; g.fillRect(0, 0, box.W, box.H);
    g.textBaseline = 'alphabetic';
    const clip = (text: string, max: number) => { let t = text; while (t.length > 4 && g.measureText(t).width > max) t = `${t.slice(0, -2).trimEnd()}…`; return t; };
    // header: title · date / filters
    g.fillStyle = '#0F172A'; g.font = `600 30px ${sheet.font}`;
    g.textAlign = 'right'; g.font = `500 19px ${sheet.font}`; g.fillStyle = '#64748B';
    const dateW = g.measureText(sheet.date).width;
    g.fillText(sheet.date, box.W - box.m, box.m + 26);
    g.textAlign = 'left'; g.font = `600 30px ${sheet.font}`; g.fillStyle = '#0F172A';
    g.fillText(clip(sheet.title, box.cw - dateW - 30), box.m, box.m + 28);
    if (sheet.sub) { g.font = `400 19px ${sheet.font}`; g.fillStyle = '#475569'; g.fillText(clip(sheet.sub, box.cw), box.m, box.m + 56); }
    g.fillStyle = '#005B96'; g.fillRect(box.m, box.m + 67, box.cw, 3);
    // footer: tenant / page x of y
    g.font = `500 18px ${sheet.font}`; g.fillStyle = '#64748B';
    g.fillText(clip(sheet.foot ?? 'CAIVA', box.cw - 220), box.m, box.H - box.m);
    g.textAlign = 'right'; g.fillText(`Page ${i + 1} of ${pages.length}`, box.W - box.m, box.H - box.m); g.textAlign = 'left';
    for (const op of pages[i]) {
      if ('text' in op) { g.font = `600 24px ${sheet.font}`; g.fillStyle = '#0F172A'; g.fillText(clip(op.text, box.cw), box.m, box.top + op.y + 30); continue; }
      const r = op.strip.canvas.height / (op.strip.cssHeight * op.k);   // canvas px per page px
      g.drawImage(op.strip.canvas, 0, op.from * r, op.strip.canvas.width, (op.to - op.from) * r, box.m, box.top + op.y, op.strip.cssWidth * op.k, op.to - op.from);
    }
    out.push({ jpeg: new Uint8Array(await (await canvasBlob(c, 'image/jpeg', 0.86)).arrayBuffer()), w: box.W, h: box.H, pt });
    c.width = c.height = 0;
  }
  ctl?.progress(pages.length, pages.length, 'Writing the file');
  return imagesToPdf(out, sheet.title);
}
