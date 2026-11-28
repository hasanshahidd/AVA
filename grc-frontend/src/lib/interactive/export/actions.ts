/**
 * Every download / print the kit offers, as plain functions. Each one runs as a job (progress, Cancel,
 * reason + Retry — see jobs.ts) and works on a Source: "what a tile or a drill level stands for".
 *
 *   picture(kind, el, …)        PNG file or clipboard — the element exactly as on screen (2x)
 *   dataFile('csv'|'xlsx', …)   ALL rows on the tile's own basis, with the header block
 *   pdfFile(…) / printOut(…)    PDF file (exact pictures + every row) / the print dialog (vector)
 *   pagePicture / pagePdf / pagePrint / pageWorkbook      the whole page
 */
import type { EntityDef } from '../entities/types';
import type { Filters } from '../filters';
import { printDoc, stageDoc, type Block, type PrintDoc } from '@/components/interactive/ExportStage';
import { tilesStore } from './custom';
import { NO_RECORDS, fileName, stampText, tableToCsv, tablesToXlsx, type DataTable } from './files';
import { freeze } from './freeze';
import { runJob, type JobCtl } from './jobs';
import { composePdf, fitScale, type Orientation, type Strip } from './paginate';
import { canvasBlob, copyBlob, downloadBlob, rasterize } from './raster';
import { fetchAllRows, filtersText, groupsTable, metaBlock, recordsTable, shownOnTile, type Ctx, type RowQuery } from './rows';

export type Source = {
  title: string;
  entity?: EntityDef; filters: Filters; query?: RowQuery;
  /** Group-by key of the drill panel, when it shows the pivot. */
  group?: string; groupLabel?: string;
  /** Breadcrumb of the drill-down: ['Performance', 'Critical findings', '8–30 days old']. */
  path?: string[];
  /** The element on screen (tile card or drill panel). */
  el?: HTMLElement | null;
};

/* ---------- page facts ---------- */
const frames = (n = 2) => new Promise<void>((res) => { const step = (i: number) => (i ? requestAnimationFrame(() => step(i - 1)) : res()); step(n); });
export const mainEl = () => document.querySelector<HTMLElement>('.cw-dashboard main') ?? document.querySelector<HTMLElement>('main');
export const drawerEl = () => document.querySelector<HTMLElement>('[data-drill-drawer]');
export function pageFacts() {
  const seg = window.location.pathname.split('/').filter(Boolean);
  const head = document.querySelector('.cw-dashboard header > div:first-child');
  const named = head?.querySelector('span.font-bold, span.font-semibold, a.font-semibold')?.textContent?.trim()
    || document.querySelector('main h1')?.textContent?.split(/\s[—–-]\s/)[0]?.trim();
  const fallback = (seg[seg.length - 1] ?? 'page').replace(/-/g, ' ').replace(/^./, (c) => c.toUpperCase());
  let tenant = '';
  try { tenant = localStorage.getItem('tenant_name') ?? ''; } catch { /* storage off */ }
  const pf = Array.from(new URLSearchParams(window.location.search)).filter(([k]) => k.startsWith('pf.')).map(([k, v]) => `${k.slice(3)}: ${v}`).join(' · ');
  return { title: named || fallback, slug: seg.join('-') || 'home', tenant, font: getComputedStyle(document.body).fontFamily, pageFilters: pf };
}
const ctxOf = (s: Source): Ctx => {
  const p = pageFacts();
  return { tenant: p.tenant, page: p.title, path: s.path, q: s.query?.q, extra: s.groupLabel ? [['Grouped by', s.groupLabel]] : undefined };
};
const filterLine = (s: Source) => {
  const f = filtersText(s.entity, s.filters);
  return [s.path?.length ? s.path.join(' > ') : '', f === 'None' ? '' : f, s.query?.q ? `search “${s.query.q}”` : '', s.groupLabel ? `grouped by ${s.groupLabel.toLowerCase()}` : ''].filter(Boolean).join(' · ');
};
const caption = (title: string, detail?: string) => {
  const p = pageFacts();
  return [`CAIVA · ${p.tenant || 'tenant'} · ${stampText()}`, [title, detail].filter(Boolean).join(' — ')];
};
const footOf = () => { const p = pageFacts(); return `CAIVA · ${p.tenant || 'tenant'} · ${p.title}`; };

/* ---------- pictures ---------- */
async function shoot(el: HTMLElement, o: { full?: boolean; pad?: number; footer?: string[]; scale?: number } = {}) {
  await frames(2);   // let the menu that started this close first
  try { await document.fonts.ready; } catch { /* older browsers */ }
  return rasterize(freeze(el, { full: o.full }), { pad: o.pad, footer: o.footer, scale: o.scale, fontFamily: pageFacts().font });
}
// `canvas` is a promise on purpose: for 'copy' the clipboard write must start inside the click (see copyBlob)
async function deliver(kind: 'png' | 'copy', canvas: Promise<HTMLCanvasElement>, name: string) {
  const blob = canvas.then((c) => canvasBlob(c));
  if (kind === 'copy') { await copyBlob(blob); return 'Copied — paste it into an email or a slide'; }
  downloadBlob(name, await blob);
  return `Saved ${name}`;
}

/** A tile or the drill panel as a picture: exactly as shown, plus the caption line. */
export function picture(kind: 'png' | 'copy', s: Source) {
  const p = pageFacts();
  return runJob(`${s.title} — ${kind === 'copy' ? 'copy image' : 'image'}`, () => {
    const el = s.el;
    if (!el?.isConnected) return Promise.reject(new Error('That view is no longer on screen.'));
    return deliver(kind, shoot(el, { pad: el.hasAttribute('data-drill-drawer') ? 0 : 14, footer: caption(s.title, filterLine(s)) }), fileName(p.slug, s.title, 'png'));
  });
}

/** The page: 'view' = exactly what is on screen now (with an open drill-down), 'full' = its whole length. */
export function pagePicture(kind: 'png' | 'copy', mode: 'view' | 'full') {
  const p = pageFacts();
  return runJob(mode === 'view' ? 'Exactly what I see — image' : 'Page — image', () => {
    const main = mainEl();
    if (!main) return Promise.reject(new Error('This page has no content area to capture.'));
    if (mode === 'full') return deliver(kind, shoot(main, { full: true, footer: caption(p.title, p.pageFilters) }), fileName(p.slug, 'page', 'png'));
    const r = main.getBoundingClientRect();
    const seen = shoot(document.body, {}).then((all) => {
      const k = all.width / window.innerWidth;
      const cut = document.createElement('canvas');
      cut.width = Math.round(r.width * k); cut.height = Math.round(r.height * k);
      cut.getContext('2d')!.drawImage(all, Math.round(r.left * k), Math.round(r.top * k), cut.width, cut.height, 0, 0, cut.width, cut.height);
      return cut;
    });
    return deliver(kind, seen, fileName(p.slug, 'as-seen', 'png'));
  });
}

/* ---------- data ---------- */
async function tablesOf(s: Source, ctl: JobCtl, o: { shown?: boolean } = {}): Promise<{ tables: DataTable[]; total: number | null }> {
  const ctx = ctxOf(s);
  const tables: DataTable[] = [];
  let total: number | null = null;
  if (s.entity?.implemented) {
    const got = await fetchAllRows(s.entity, s.filters, s.query, ctl);
    total = got.total;
    tables.push(recordsTable(s.entity, got.rows, got.total, s.title, s.filters, ctx));
    if (s.group && s.entity.groups) {
      const groups = await s.entity.groups(s.filters, s.group, { q: s.query?.q, matchOn: s.query?.matchOn });
      tables.push(groupsTable(s.entity, groups, s.groupLabel ?? s.group, `${s.title} — by ${(s.groupLabel ?? s.group).toLowerCase()}`, s.filters, ctx));
    }
  }
  if ((o.shown || !tables.length) && s.el?.isConnected && !s.el.hasAttribute('data-drill-drawer')) {
    tables.push(shownOnTile(s.el, tables.length ? `${s.title} — as shown` : s.title, { ...ctx, extra: [['Source', 'Values as shown on the tile']] }));
  }
  if (!tables.length) tables.push({ title: s.title, meta: metaBlock(s.entity, s.filters, '0', ctx), headers: ['Records'], rows: [], empty: NO_RECORDS });
  return { tables, total };
}
const savedText = (name: string, total: number | null, t: DataTable) =>
  (t.rows.length ? `Saved ${t.rows.length.toLocaleString()} rows${total != null && t.rows.length < total ? ` of ${total.toLocaleString()}` : ''} — ${name}` : `No records for these filters — the file says so (${name})`);

/** CSV (the records, or the group pivot with `groups`) or Excel (records + pivot + "as shown"). */
export function dataFile(kind: 'csv' | 'xlsx', s: Source, o: { groups?: boolean } = {}) {
  const p = pageFacts();
  return runJob(`${s.title} — ${kind === 'csv' ? 'CSV' : 'Excel'}`, async (ctl) => {
    const { tables, total } = await tablesOf(s, ctl, { shown: kind === 'xlsx' });
    ctl.check();
    const name = fileName(p.slug, s.title, kind);
    if (kind === 'csv') {
      const t = (o.groups && tables.find((x) => x.title.includes(' — by '))) || tables[0];
      downloadBlob(name, new Blob(['﻿', tableToCsv(t)], { type: 'text/csv;charset=utf-8' }));
      return savedText(name, total, t);
    }
    ctl.progress(tables[0].rows.length, tables[0].rows.length, 'Building the workbook');
    downloadBlob(name, await tablesToXlsx(tables));
    return savedText(name, total, tables[0]);
  });
}

/** One workbook for the page: one sheet per visible tile (its records, or its values when it has no record list). */
export function pageWorkbook(sources: (el: HTMLElement) => Source | undefined) {
  const p = pageFacts();
  return runJob(`${p.title} — all tiles (Excel)`, async (ctl) => {
    const tiles = tilesStore.get().filter((t) => t.el.isConnected && t.el.getClientRects().length);
    if (!tiles.length) throw new Error('This page has no tiles to export.');
    const tables: DataTable[] = [];
    for (let i = 0; i < tiles.length; i++) {
      ctl.progress(i, tiles.length, `Tile ${i + 1} of ${tiles.length}: ${tiles[i].title}`);
      const src = sources(tiles[i].el) ?? { title: tiles[i].title, filters: {}, el: tiles[i].el };
      // progress inside a tile would fight the tile counter, so only Cancel is passed down
      tables.push((await tablesOf({ ...src, el: tiles[i].el }, { ...ctl, progress: () => ctl.check() })).tables[0]);
    }
    const name = fileName(p.slug, 'all-tiles', 'xlsx');
    downloadBlob(name, await tablesToXlsx(tables));
    return `Saved ${tables.length} sheets — ${name}`;
  });
}

/** A drill path as one workbook: a "Drill path" sheet, then every level with all its rows. */
export function pathWorkbook(levels: Source[]) {
  const p = pageFacts();
  return runJob('Drill path — Excel pack', async (ctl) => {
    const tables: DataTable[] = [];
    const index: DataTable = { title: 'Drill path', meta: [['Page', p.title], ['Generated', `${stampText()} · ${p.tenant} · CAIVA`]], headers: ['Level', 'View', 'Filters', 'Total'], rows: [] };
    for (let i = 0; i < levels.length; i++) {
      ctl.progress(i, levels.length, `Level ${i + 1} of ${levels.length}`);
      const got = await tablesOf(levels[i], { ...ctl, progress: () => ctl.check() });
      tables.push(...got.tables);
      index.rows.push([i + 1, levels[i].title, filtersText(levels[i].entity, levels[i].filters), got.total]);
    }
    const name = fileName(p.slug, 'drill-path', 'xlsx');
    downloadBlob(name, await tablesToXlsx([index, ...tables]));
    return `Saved ${levels.length} levels — ${name}`;
  });
}

/* ---------- PDF file and print ---------- */
type Part = { shot: HTMLElement; full?: boolean; newPage?: boolean; heading?: string } | { rows: Source; newPage?: boolean };
const RASTER_CHUNK = 90;   // table rows per rasterised strip (keeps every canvas well under the size cap)

async function stripOf(el: HTMLElement, o: Orientation, x: { full?: boolean; newPage?: boolean; heading?: string; head?: number; continues?: boolean } = {}): Promise<Strip> {
  const f = freeze(el, { full: x.full });
  const size = { cssWidth: f.width, cssHeight: f.height, keeps: f.keeps };
  const canvas = await rasterize(f, { scale: Math.max(1, fitScale(f.width, o)), fontFamily: pageFacts().font });
  return { canvas, ...size, newPage: x.newPage, heading: x.heading, head: x.head, continues: x.continues };
}

function coverLines(s: Source, total: number | null): [string, string][] {
  return metaBlock(s.entity, s.filters, total == null ? '—' : `${total.toLocaleString()} ${total === 1 ? s.entity?.label : s.entity?.plural}`, ctxOf(s));
}

async function buildPdf(title: string, sub: string, o: Orientation, parts: Part[], ctl: JobCtl): Promise<Blob> {
  const strips: Strip[] = [];
  await frames(2);
  try { await document.fonts.ready; } catch { /* older browsers */ }
  for (const part of parts) {
    ctl.check();
    if ('shot' in part) {
      if (part.shot.isConnected) strips.push(await stripOf(part.shot, o, part));
      continue;
    }
    const s = part.rows;
    if (!s.entity?.implemented) continue;
    const got = await fetchAllRows(s.entity, s.filters, s.query, ctl);
    const groups = s.group && s.entity.groups ? await s.entity.groups(s.filters, s.group, { q: s.query?.q, matchOn: s.query?.matchOn }) : null;
    // cover + (pivot) first, then the table in chunks: each chunk is staged, frozen and drawn
    const lead: Block[] = [{ kind: 'cover', title: s.title, lines: coverLines(s, got.total) }];
    if (groups) lead.push({ kind: 'groups', heading: `By ${(s.groupLabel ?? s.group!).toLowerCase()}`, label: s.groupLabel ?? s.group!, groups });
    const st0 = await stageDoc({ title, orientation: o, blocks: lead });
    try { for (let i = 0; i < st0.blocks.length; i++) strips.push(await stripOf(st0.blocks[i], o, { newPage: i === 0 && part.newPage })); } finally { st0.release(); }
    const chunks = Math.max(1, Math.ceil(got.rows.length / RASTER_CHUNK));
    for (let c = 0; c < chunks; c += 4) {
      ctl.progress(c, chunks, `Drawing rows ${(c * RASTER_CHUNK + 1).toLocaleString()}–${Math.min(got.rows.length, (c + 4) * RASTER_CHUNK).toLocaleString()} of ${got.rows.length.toLocaleString()}`);
      const blocks: Block[] = [];
      for (let j = c; j < Math.min(chunks, c + 4); j++) blocks.push({ kind: 'table', entity: s.entity, rows: got.rows.slice(j * RASTER_CHUNK, (j + 1) * RASTER_CHUNK), q: s.query?.q });
      const st = await stageDoc({ title, orientation: o, blocks });
      try {
        for (let j = 0; j < st.blocks.length; j++) {
          ctl.check();
          const head = st.blocks[j].querySelector('[data-ip-head]')?.getBoundingClientRect().height ?? 0;
          strips.push(await stripOf(st.blocks[j], o, { head, continues: c + j > 0 }));
        }
      } finally { st.release(); }
    }
  }
  if (!strips.length) throw new Error('Nothing to put in the PDF — the view is no longer on screen.');
  const p = pageFacts();
  return composePdf(strips, { orientation: o, title, sub, foot: footOf(), date: stampText(), font: p.font }, ctl);
}

async function buildPrint(title: string, sub: string, o: Orientation, parts: Part[], ctl: JobCtl, ink: boolean): Promise<PrintDoc> {
  const blocks: Block[] = [];
  await frames(2);
  for (const part of parts) {
    ctl.check();
    if ('shot' in part) {
      if (part.shot.isConnected) blocks.push({ kind: 'shot', frozen: freeze(part.shot, { full: part.full, flow: part.full }), newPage: part.newPage, maxScale: part.full ? 1.25 : 1.6 });
      continue;
    }
    const s = part.rows;
    if (!s.entity?.implemented) continue;
    const got = await fetchAllRows(s.entity, s.filters, s.query, ctl);
    blocks.push({ kind: 'cover', title: s.title, lines: coverLines(s, got.total) });
    if (s.group && s.entity.groups) blocks.push({ kind: 'groups', heading: `By ${(s.groupLabel ?? s.group).toLowerCase()}`, label: s.groupLabel ?? s.group, groups: await s.entity.groups(s.filters, s.group, { q: s.query?.q, matchOn: s.query?.matchOn }) });
    blocks.push({ kind: 'table', entity: s.entity, rows: got.rows, q: s.query?.q, note: got.rows.length < got.total ? `First ${got.rows.length.toLocaleString()} of ${got.total.toLocaleString()} rows.` : undefined });
    if (part.newPage && blocks.length) { const first = blocks.length - (s.group && s.entity.groups ? 3 : 2); (blocks[first] as { newPage?: boolean }).newPage = true; }
  }
  if (!blocks.length) throw new Error('Nothing to print — the view is no longer on screen.');
  return { title, sub, foot: footOf(), orientation: o, ink, blocks };
}

const partsOf = (s: Source): Part[] => [...(s.el ? [{ shot: s.el } as Part] : []), ...(s.entity?.implemented ? [{ rows: s } as Part] : [])];

/** A tile or a drill level as a PDF file: the exact picture, then every row. */
export function pdfFile(s: Source, o: Orientation) {
  const p = pageFacts();
  return runJob(`${s.title} — PDF`, async (ctl) => {
    const name = fileName(p.slug, s.title, 'pdf');
    downloadBlob(name, await buildPdf(s.title, filterLine(s), o, partsOf(s), ctl));
    return `Saved ${name}`;
  });
}
/** Print a tile or a drill level (vector; the dialog also offers "Save as PDF"). */
export function printOut(s: Source, o: Orientation, ink = false) {
  return runJob(`${s.title} — print`, async (ctl) => {
    printDoc(await buildPrint(s.title, filterLine(s), o, partsOf(s), ctl, ink));
    return 'Print dialog opened';
  });
}

/** Parts for the whole page: the page at full length, then an open drill-down (panel + all rows), then tile rows. */
function pageParts(o: { drawer?: Source | null; rows?: Source[] }): Part[] {
  const main = mainEl();
  const parts: Part[] = main ? [{ shot: main, full: true }] : [];
  if (o.drawer?.el) parts.push({ shot: o.drawer.el, newPage: true }, { rows: o.drawer });
  for (const r of o.rows ?? []) parts.push({ rows: r, newPage: true });
  return parts;
}
export function pagePdf(o: { drawer?: Source | null; rows?: Source[]; levels?: Source[] } = {}) {
  const p = pageFacts();
  return runJob(`${p.title} — PDF`, async (ctl) => {
    const name = fileName(p.slug, o.levels ? 'drill-path' : 'page', 'pdf');
    const parts = o.levels ? [...pageParts({}), ...o.levels.map((l) => ({ rows: l, newPage: true }) as Part)] : pageParts(o);
    downloadBlob(name, await buildPdf(p.title, p.pageFilters, 'landscape', parts, ctl));
    return `Saved ${name}`;
  });
}
export function pagePrint(o: { drawer?: Source | null; rows?: Source[]; ink?: boolean } = {}) {
  const p = pageFacts();
  return runJob(`${p.title} — print`, async (ctl) => {
    printDoc(await buildPrint(p.title, p.pageFilters, 'landscape', pageParts(o), ctl, !!o.ink));
    return 'Print dialog opened';
  });
}

/** Ctrl+P on a page with tiles: swap in the exact page (synchronously, inside the browser's beforeprint). */
export function printPageNow() {
  const main = mainEl();
  if (!main) return;
  const p = pageFacts();
  const blocks: Block[] = [{ kind: 'shot', frozen: freeze(main, { full: true, flow: true }), maxScale: 1.25 }];
  const d = drawerEl();
  if (d) blocks.push({ kind: 'shot', frozen: freeze(d), newPage: true, maxScale: 1.4 });
  printDoc({ title: p.title, sub: p.pageFilters, foot: footOf(), orientation: 'landscape', blocks }, true);
}
