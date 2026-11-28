'use client';

/**
 * <ExportStage> — the paper side of the kit. Mounted once by InteractiveRoot.
 *
 * It renders a "print document" (#idash-print) directly under <body>: frozen copies of what is on
 * screen (each inside a shadow root, so paper media queries cannot reflow them) and full data tables
 * with EVERY row (rendered with the entity's own rich cells). On screen the document sits off-canvas;
 * `@media print` hides the app and shows only the document. The same document is also the source of
 * the PDF-file export (each block is frozen and rasterised by lib/interactive/export/actions).
 */
import { useSyncExternalStore, type ReactNode } from 'react';
import { createPortal, flushSync } from 'react-dom';
import type { EntityDef, GroupCount } from '@/lib/interactive/entities/types';
import { mountFrozen, type Frozen } from '@/lib/interactive/export/freeze';
import type { Orientation } from '@/lib/interactive/export/paginate';
import { nfmt } from '@/lib/interactive/tokens';

export type Block =
  | { kind: 'cover'; title: string; lines: [string, string][] }
  | { kind: 'shot'; frozen: Frozen; maxScale?: number; newPage?: boolean }
  | { kind: 'table'; entity: EntityDef; rows: unknown[]; q?: string; heading?: string; note?: string; newPage?: boolean; empty?: string }
  | { kind: 'groups'; heading: string; label: string; groups: GroupCount[]; newPage?: boolean }
  | { kind: 'note'; text: string };
export type PrintDoc = { title: string; sub?: string; foot?: string; orientation: Orientation; ink?: boolean; blocks: Block[] };

/** Paper content width in CSS px: A4 minus 10 mm side margins. */
export const paperWidth = (o: Orientation) => (o === 'landscape' ? 1047 : 718);

let current: PrintDoc | null = null;
const subs = new Set<() => void>();
const stage = {
  subscribe: (f: () => void) => { subs.add(f); return () => { subs.delete(f); }; },
  get: () => current,
  set: (d: PrintDoc | null) => { current = d; subs.forEach((f) => f()); },
};
const frames = (n = 2) => new Promise<void>((res) => { const step = (i: number) => (i ? requestAnimationFrame(() => step(i - 1)) : res()); step(n); });

/** Render a document off-canvas (not printing) and hand back its block elements, e.g. to rasterise them. */
export async function stageDoc(doc: PrintDoc): Promise<{ root: HTMLElement; blocks: HTMLElement[]; release: () => void }> {
  flushSync(() => stage.set(doc));
  await frames(2);
  try { await document.fonts.ready; } catch { /* older browsers */ }
  const root = document.getElementById('idash-print')!;
  return { root, blocks: Array.from(root.querySelectorAll<HTMLElement>(':scope > [data-ip]')), release: () => stage.set(null) };
}

const cssStr = (s: string) => `"${s.replace(/[\\"]/g, '\\$&').replace(/[\r\n]+/g, ' ').slice(0, 230)}"`;
let printing = false;
export const isPrinting = () => printing;

/**
 * Print a document (the browser dialog offers the printer or "Save as PDF"). `fromBrowser` = we are
 * already inside the browser's own beforeprint (Ctrl+P), so only the document is swapped in.
 */
export function printDoc(doc: PrintDoc, fromBrowser = false) {
  if (printing) return;
  printing = true;
  flushSync(() => stage.set(doc));
  const page = document.createElement('style');
  page.id = 'idash-page';
  const edge = "font:500 8pt 'Poppins',system-ui,sans-serif;color:#64748B;white-space:nowrap;overflow:hidden;";
  page.textContent = `@page{size:A4 ${doc.orientation};margin:13mm 10mm 12mm;`
    + `@top-left{content:${cssStr(`${doc.title}${doc.sub ? `  ·  ${doc.sub}` : ''}`)};${edge}color:#0F172A}`
    + `@top-right{content:${cssStr(new Date().toLocaleString(undefined, { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' }))};${edge}}`
    + `@bottom-left{content:${cssStr(doc.foot ?? 'CAIVA')};${edge}}`
    + `@bottom-right{content:"Page " counter(page) " of " counter(pages);${edge}}}`;
  document.head.appendChild(page);
  document.documentElement.classList.add('idash-printing');
  const saved = document.title;
  document.title = doc.title;
  const done = () => {
    window.removeEventListener('afterprint', done);
    document.documentElement.classList.remove('idash-printing');
    page.remove();
    document.title = saved;
    printing = false;
    stage.set(null);
  };
  window.addEventListener('afterprint', done);
  if (!fromBrowser) void frames(2).then(() => document.fonts.ready).then(() => { try { window.print(); } catch { done(); } });
}

export const STAGE_CSS = `
#idash-print{position:fixed;left:-30000px;top:0;background:#fff;color:#0F172A;pointer-events:none;font-size:12px;line-height:1.45}
#idash-print [data-ip]{margin:0 0 14px}
#idash-print table.ip-data{width:100%;border-collapse:collapse;table-layout:fixed}
#idash-print table.ip-data th{background:#F6F7FB;border-bottom:1px solid #E2E5EC;padding:6px 8px;font-size:10px;font-weight:600;text-transform:uppercase;letter-spacing:.04em;color:#64748B;text-align:left}
#idash-print table.ip-data td{border-bottom:1px solid #F1F3F7;padding:6px 8px;font-size:11.5px;vertical-align:middle;overflow:hidden}
@media print{
html.idash-printing,html.idash-printing body{height:auto!important;min-height:0!important;overflow:visible!important;background:#fff!important}
html.idash-printing body>*:not(#idash-print){display:none!important}
html.idash-printing #idash-print{position:static!important;width:auto!important;-webkit-print-color-adjust:exact;print-color-adjust:exact}
html.idash-printing #idash-print *{-webkit-print-color-adjust:exact;print-color-adjust:exact}
#idash-print [data-newpage]{break-before:page}
#idash-print[data-ink] [data-ip="shot"]{filter:grayscale(1) contrast(1.05)}
#idash-print table.ip-data thead{display:table-header-group}
#idash-print table.ip-data tr,#idash-print [data-ip="cover"],#idash-print li{break-inside:avoid}
}`;

function Shot({ frozen, width, maxScale = 1.6 }: { frozen: Frozen; width: number; maxScale?: number }) {
  const attach = (host: HTMLDivElement | null) => {
    if (!host || host.shadowRoot) return;
    const root = host.attachShadow({ mode: 'open' });
    const fit = document.createElement('div');
    // scale to the paper width instead of reflowing: the copy keeps its on-screen layout
    fit.setAttribute('style', `zoom:${Math.min(maxScale, width / frozen.width)};display:block`);
    fit.appendChild(mountFrozen(frozen));
    root.appendChild(fit);
  };
  return <div ref={attach} />;
}

function Table({ entity, rows, q = '', empty }: { entity: EntityDef; rows: unknown[]; q?: string; empty?: string }) {
  return (
    <table className="ip-data">
      <colgroup>{entity.columns.map((c) => <col key={c.key} style={c.width ? { width: c.width } : undefined} />)}</colgroup>
      <thead><tr data-ip-head>{entity.columns.map((c) => <th key={c.key} style={{ textAlign: c.align ?? 'left' }}>{c.label}</th>)}</tr></thead>
      <tbody>
        {rows.length ? rows.map((r) => (
          <tr key={entity.rowKey(r)}>{entity.columns.map((c) => <td key={c.key} style={{ textAlign: c.align ?? 'left' }}>{c.render(r, { q })}</td>)}</tr>
        )) : <tr><td colSpan={entity.columns.length} style={{ padding: '18px 8px', color: '#64748B' }}>{empty ?? 'No records for these filters'}</td></tr>}
      </tbody>
    </table>
  );
}

const H = ({ children }: { children: ReactNode }) => <p style={{ margin: '0 0 6px', fontSize: 13, fontWeight: 600, color: '#0F172A' }}>{children}</p>;

export function ExportStage() {
  const doc = useSyncExternalStore(stage.subscribe, stage.get, () => null);
  if (!doc || typeof document === 'undefined') return null;
  const width = paperWidth(doc.orientation);
  return createPortal(
    <div id="idash-print" aria-hidden data-no-export data-ink={doc.ink || undefined} style={{ width, fontFamily: "var(--font-poppins), 'Poppins', system-ui, sans-serif" }}>
      {doc.blocks.map((b, i) => {
        const np = 'newPage' in b && b.newPage ? { 'data-newpage': '' } : {};
        if (b.kind === 'cover') return (
          <div key={i} data-ip="cover" style={{ borderBottom: '2px solid #005B96', paddingBottom: 8 }}>
            <p style={{ margin: 0, fontSize: 17, fontWeight: 600, color: '#0F172A' }}>{b.title}</p>
            <dl style={{ margin: '6px 0 0', display: 'grid', gridTemplateColumns: 'max-content 1fr', columnGap: 12, rowGap: 2, fontSize: 11 }}>
              {b.lines.map(([k, v]) => [<dt key={`${k}k`} style={{ color: '#64748B' }}>{k}</dt>, <dd key={`${k}v`} style={{ margin: 0, color: '#0F172A' }}>{v}</dd>])}
            </dl>
          </div>
        );
        if (b.kind === 'shot') return <div key={i} data-ip="shot" {...np}><Shot frozen={b.frozen} width={width} maxScale={b.maxScale} /></div>;
        if (b.kind === 'note') return <p key={i} data-ip="note" style={{ margin: '0 0 10px', fontSize: 11, color: '#64748B' }}>{b.text}</p>;
        if (b.kind === 'groups') {
          const max = Math.max(1, ...b.groups.map((g) => g.count));
          return (
            <div key={i} data-ip="groups" {...np}>
              <H>{b.heading}</H>
              <ul style={{ margin: 0, padding: 0, listStyle: 'none' }}>
                {b.groups.map((g) => (
                  <li key={g.key} style={{ display: 'flex', alignItems: 'center', gap: 12, borderBottom: '1px solid #F1F3F7', padding: '6px 0', fontSize: 12 }}>
                    <span style={{ width: '42%', fontWeight: 500, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{g.label}</span>
                    <span style={{ position: 'relative', flex: 1, height: 8, borderRadius: 4, background: '#EEF1F5' }}><i style={{ position: 'absolute', inset: '0 auto 0 0', width: `${(g.count / max) * 100}%`, minWidth: 3, borderRadius: 4, background: '#005B96' }} /></span>
                    <b style={{ width: 60, textAlign: 'right', fontWeight: 600, fontVariantNumeric: 'tabular-nums' }}>{nfmt(g.count)}</b>
                  </li>
                ))}
              </ul>
            </div>
          );
        }
        return (
          <div key={i} data-ip="table" {...np}>
            {b.heading && <H>{b.heading}</H>}
            {b.note && <p style={{ margin: '0 0 6px', fontSize: 11, color: '#64748B' }}>{b.note}</p>}
            <Table entity={b.entity} rows={b.rows} q={b.q} empty={b.empty} />
          </div>
        );
      })}
    </div>,
    document.body,
  );
}
