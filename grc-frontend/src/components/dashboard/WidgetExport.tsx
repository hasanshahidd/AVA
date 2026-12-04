'use client';

/**
 * Export for any dashboard widget or whole dashboard — CSV, XLSX, PNG, PDF.
 *
 * - CSV / XLSX: the rows the widget is drawn from (passed in by the widget, so the file is
 *   exactly what is on screen, with the dashboard's current filters in the header / About sheet).
 * - PNG: the widget's DOM rendered through an SVG <foreignObject> onto a canvas — browser-native,
 *   no capture library. Same-origin content only (true for these dashboards).
 * - PDF: the widget (or dashboard) printed alone in a new window with the page's own stylesheets;
 *   the browser's "Save as PDF" keeps text selectable and charts vector.
 *
 * Dashboards wrap their body in <ExportScope meta={…}> so every widget inside shares the filter
 * context and registers its rows for the one-click "export whole dashboard" XLSX.
 */
import { createContext, useContext, useEffect, useId, useRef, useState, type ReactNode, type RefObject } from 'react';
import { Download, FileImage, FileSpreadsheet, FileText, Printer } from 'lucide-react';
import * as XLSX from 'xlsx';

export type Row = Record<string, unknown>;
export type ExportMeta = Record<string, string | number | null | undefined>;
type Entry = { title: string; getRows: () => Row[] };

const Ctx = createContext<{ meta: ExportMeta; reg: Map<string, Entry>; title: string } | null>(null);

export function ExportScope({ title, meta = {}, children }: { title: string; meta?: ExportMeta; children: ReactNode }) {
  const reg = useRef(new Map<string, Entry>()).current;
  return <Ctx.Provider value={{ meta, reg, title }}>{children}</Ctx.Provider>;
}

const stamp = () => {
  const d = new Date(), p = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
};
const slug = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 60) || 'export';
const metaRows = (title: string, meta: ExportMeta): [string, string][] => [
  ['Report', title], ['Generated', `${stamp()} (local time)`],
  ...Object.entries(meta).filter(([, v]) => v != null && v !== '').map(([k, v]) => [k, String(v)] as [string, string]),
];

function save(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url; a.download = filename;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

const csvCell = (v: unknown) => {
  const s = v == null ? '' : typeof v === 'object' ? JSON.stringify(v) : String(v);
  // Neutralise spreadsheet formula injection from data values.
  const safe = /^[=+\-@\t\r]/.test(s) ? `'${s}` : s;
  return /[",\n\r]/.test(safe) ? `"${safe.replace(/"/g, '""')}"` : safe;
};

export function rowsToCsv(rows: Row[], title: string, meta: ExportMeta): string {
  const cols = Array.from(rows.reduce((set, r) => { Object.keys(r).forEach((k) => set.add(k)); return set; }, new Set<string>()));
  // Metadata values come from filters/URL: one line each, no CR/LF, formula-safe.
  const head = metaRows(title, meta).map(([k, v]) => csvCell(`# ${k}: ${v}`.replace(/[\r\n]+/g, ' ')));
  return [...head, cols.map(csvCell).join(','), ...rows.map((r) => cols.map((c) => csvCell(r[c])).join(','))].join('\r\n');
}

export function exportCsv(rows: Row[], title: string, meta: ExportMeta = {}) {
  save(new Blob(['﻿' + rowsToCsv(rows, title, meta)], { type: 'text/csv;charset=utf-8' }), `${slug(title)}.csv`);
}

export function exportXlsx(sheets: { name: string; rows: Row[] }[], title: string, meta: ExportMeta = {}) {
  const wb = XLSX.utils.book_new();
  XLSX.utils.book_append_sheet(wb, XLSX.utils.aoa_to_sheet([['Field', 'Value'], ...metaRows(title, meta)]), 'About');
  const used = new Set<string>(['About']);
  sheets.forEach(({ name, rows }) => {
    let n = name.replace(/[\\/?*[\]:]/g, ' ').slice(0, 31) || 'Sheet';
    for (let i = 2; used.has(n); i++) n = `${n.slice(0, 28)} ${i}`;
    used.add(n);
    XLSX.utils.book_append_sheet(wb, rows.length ? XLSX.utils.json_to_sheet(rows) : XLSX.utils.aoa_to_sheet([['No data']]), n);
  });
  XLSX.writeFile(wb, `${slug(title)}.xlsx`);
}

/** Copy computed styles onto a clone so it renders identically inside a foreignObject. */
function inlineStyles(src: Element, dst: Element) {
  const cs = getComputedStyle(src);
  let css = '';
  for (let i = 0; i < cs.length; i++) css += `${cs[i]}:${cs.getPropertyValue(cs[i])};`;
  (dst as HTMLElement).setAttribute('style', css);
  if ((src as HTMLElement).dataset?.exportHide !== undefined) (dst as HTMLElement).style.display = 'none';
  for (let i = 0; i < src.children.length; i++) inlineStyles(src.children[i], dst.children[i]);
}

export async function exportPng(el: HTMLElement, title: string) {
  // Layout size, not getBoundingClientRect: a CSS `zoom` on an ancestor (the exec dashboard
  // runs at 0.8) shrinks the on-screen box while the clone renders at full size.
  const width = el.offsetWidth, height = el.offsetHeight;
  const clone = el.cloneNode(true) as HTMLElement;
  inlineStyles(el, clone);
  clone.style.margin = '0';
  const xhtml = new XMLSerializer().serializeToString(clone);
  const scale = Math.min(2, window.devicePixelRatio || 1) || 1;
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}"><foreignObject width="100%" height="100%">${xhtml}</foreignObject></svg>`;
  const img = new Image();
  img.decoding = 'sync';
  await new Promise<void>((res, rej) => { img.onload = () => res(); img.onerror = () => rej(new Error('render failed')); img.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`; });
  const canvas = document.createElement('canvas');
  canvas.width = Math.ceil(width * scale); canvas.height = Math.ceil(height * scale);
  const ctx = canvas.getContext('2d')!;
  ctx.fillStyle = '#fff'; ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.scale(scale, scale); ctx.drawImage(img, 0, 0);
  await new Promise<void>((res) => canvas.toBlob((b) => { if (b) save(b, `${slug(title)}.png`); res(); }, 'image/png'));
}

const esc = (s: string) => s.replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]!));

export function exportPdf(el: HTMLElement, title: string, meta: ExportMeta = {}) {
  const w = window.open('', '_blank', 'width=1200,height=900');
  if (!w) { window.alert('Allow pop-ups for this site to export PDF.'); return; }
  const styles = Array.from(document.querySelectorAll('style, link[rel="stylesheet"]')).map((n) => n.outerHTML).join('\n');
  const head = metaRows(title, meta).map(([k, v]) => `<b>${esc(k)}:</b> ${esc(v)}`).join(' &nbsp;·&nbsp; ');
  w.document.write(`<!doctype html><html><head><meta charset="utf-8"><title>${esc(title)}</title><base href="${location.origin}/">${styles}
<style>@page{size:landscape;margin:10mm}body{background:#fff;padding:12px;font-family:system-ui,sans-serif}
*{-webkit-print-color-adjust:exact;print-color-adjust:exact;box-shadow:none!important}
[data-export-hide],button,select{display:none!important}section{break-inside:avoid}
.xp-head{font-size:11px;color:#334155;margin:0 0 10px}</style></head>
<body><h1 style="font-size:16px;margin:0 0 4px">${esc(title)}</h1><p class="xp-head">${head}</p>${el.outerHTML}</body></html>`);
  w.document.close();
  let printed = false;
  const go = () => { if (printed) return; printed = true; try { w.focus(); w.print(); } catch { /* window closed */ } };
  w.onload = go;
  setTimeout(go, 800); // some browsers never fire onload after document.write
}

/** The ⤓ menu on a widget. `target` is the element captured for PNG/PDF; without one the
 *  menu captures its nearest card (`[data-export-card]`, `section`, or a `.rounded-xl` box). */
export function ExportMenu({ title, target, getRows, align = 'right' }: {
  title: string; target?: RefObject<HTMLElement>; getRows?: () => Row[]; align?: 'left' | 'right';
}) {
  const ctx = useContext(Ctx);
  const id = useId();
  const self = useRef<HTMLSpanElement>(null);
  const el = () => target?.current ?? (self.current?.closest('[data-export-card], section, .rounded-xl') as HTMLElement | null);
  const [open, setOpen] = useState(false);
  const [err, setErr] = useState('');
  const meta = { ...(ctx?.meta ?? {}), ...(ctx?.title ? { Dashboard: ctx.title } : {}) };
  useEffect(() => {
    if (!ctx || !getRows) return;
    ctx.reg.set(id, { title, getRows });
    return () => { ctx.reg.delete(id); };
  }, [ctx, id, title, getRows]);
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => { if (!(e.target as HTMLElement).closest?.(`[data-xp="${CSS.escape(id)}"]`)) setOpen(false); };
    const esc = (e: KeyboardEvent) => e.key === 'Escape' && setOpen(false);
    document.addEventListener('mousedown', close); document.addEventListener('keydown', esc);
    return () => { document.removeEventListener('mousedown', close); document.removeEventListener('keydown', esc); };
  }, [open, id]);

  const run = async (fn: () => unknown) => {
    setOpen(false); setErr('');
    try { await fn(); } catch { setErr('Export failed'); }
  };
  const rows = () => (getRows ? getRows() : []);
  const item = 'flex w-full items-center gap-2 px-3 py-1.5 text-left text-[12px] text-[#334155] hover:bg-[#F1F5F9] disabled:opacity-40';
  return (
    <span ref={self} className="relative" data-xp={id} data-export-hide>
      <button type="button" aria-haspopup="menu" aria-expanded={open} aria-label={`Export ${title}`} title="Export"
        onClick={() => setOpen((o) => !o)}
        className="grid h-7 w-7 place-items-center rounded-[7px] text-[#64748B] hover:bg-[#F1F5F9] hover:text-[#0F172A]">
        <Download size={14} aria-hidden />
      </button>
      {err && <span role="alert" className="absolute right-0 top-8 whitespace-nowrap text-[11px] text-[#991B1B]">{err}</span>}
      {open && (
        <div role="menu" className={`absolute top-8 z-30 w-[150px] overflow-hidden rounded-[10px] border border-[#E2E5EC] bg-white py-1 shadow-lg ${align === 'right' ? 'right-0' : 'left-0'}`}>
          <button role="menuitem" className={item} disabled={!getRows} onClick={() => run(() => exportCsv(rows(), title, meta))}><FileText size={13} aria-hidden />CSV</button>
          <button role="menuitem" className={item} disabled={!getRows} onClick={() => run(() => exportXlsx([{ name: title, rows: rows() }], title, meta))}><FileSpreadsheet size={13} aria-hidden />Excel (XLSX)</button>
          <button role="menuitem" className={item} onClick={() => run(() => { const e = el(); if (e) return exportPng(e, title); })}><FileImage size={13} aria-hidden />Image (PNG)</button>
          <button role="menuitem" className={item} onClick={() => run(() => { const e = el(); if (e) exportPdf(e, title, meta); })}><Printer size={13} aria-hidden />PDF</button>
        </div>
      )}
    </span>
  );
}

/** Whole-dashboard export: every registered widget's rows as one workbook, or the page as PDF. */
export function DashboardExportButtons({ target }: { target: RefObject<HTMLElement> }) {
  const ctx = useContext(Ctx);
  if (!ctx) return null;
  const meta = { ...ctx.meta, Dashboard: ctx.title };
  const btn = 'inline-flex h-8 items-center gap-1.5 rounded-[8px] border border-[#D7DCE3] bg-white px-2.5 text-[12px] font-medium text-[#334155] hover:bg-[#F8FAFC]';
  return (
    <span className="inline-flex gap-1.5" data-export-hide>
      <button type="button" className={btn} onClick={() => exportXlsx(
        Array.from(ctx.reg.values()).map((e) => ({ name: e.title, rows: e.getRows() })), ctx.title, meta)}>
        <FileSpreadsheet size={13} aria-hidden /> Export data
      </button>
      <button type="button" className={btn} onClick={() => target.current && exportPdf(target.current, ctx.title, meta)}>
        <Printer size={13} aria-hidden /> Export PDF
      </button>
    </span>
  );
}
