'use client';

/**
 * <ExportHost> — mounted once by InteractiveRoot. Everything a page gets for free:
 *   ExportStage   the paper document (print + PDF)          ExportToasts  progress · Cancel · Retry
 *   TileRuntime   finds the tiles, applies the saved layout  TilePanel     "⋯" -> Customize
 *   AutoTiles     every card nobody marked becomes a tile with the "⋯" (download · print · customize on every page)
 *   PageTools     Download ▾ · Customize layout · Views in the top bar
 *   LayoutEditor  drag / resize / hide tiles
 * and Ctrl+P on a page with tiles prints the exact page instead of a clipped app shell.
 */
import { useEffect, useRef, useSyncExternalStore } from 'react';
import { createPortal } from 'react-dom';
import { usePathname } from 'next/navigation';
import { AlertTriangle, Check, Loader2, X } from 'lucide-react';
import { printPageNow } from '@/lib/interactive/export/actions';
import { FORMS, FORM_LABEL } from './customizable';
import { SIZES, prefsOf, resetTile, scanTiles, setTilePrefs, tileIsCustom, uiStore, useCustom, useTiles, useUi, type Form, type Size, type TilePrefs } from '@/lib/interactive/export/custom';
import { jobStore, type Job } from '@/lib/interactive/export/jobs';
import { ExportStage, STAGE_CSS, isPrinting } from './ExportStage';
import { AUTO_TILE_CSS, AutoTiles } from './AutoTiles';
import { LayoutEditor } from './LayoutEditor';
import { PageTools } from './PageTools';
import { FONT } from './styles';

const NO_JOBS: Job[] = [];
const EXTRA_CSS = `
[data-tile-values="off"] [data-tile-chart] .tabular-nums{display:none}
[data-tile-menu][data-custom]::after{content:"";position:absolute;right:1px;top:1px;width:7px;height:7px;border-radius:50%;background:#005B96;box-shadow:0 0 0 2px #fff}
html[data-idash-edit] [data-tile]{position:relative}
`;

function ExportToasts() {
  const jobs = useSyncExternalStore(jobStore.subscribe, jobStore.get, () => NO_JOBS);
  if (!jobs.length) return null;
  return createPortal(
    <div data-no-export data-export-toasts className="fixed bottom-4 right-4 z-[95] flex w-[340px] max-w-[calc(100vw-32px)] flex-col gap-2" style={{ fontFamily: FONT }}>
      {jobs.map((j) => {
        const pct = j.total ? Math.min(100, Math.round(((j.done ?? 0) / j.total) * 100)) : null;
        return (
          <div key={j.id} role={j.state === 'error' ? 'alert' : 'status'} data-export-job={j.state}
            className="rounded-[12px] border border-[#E2E5EC] bg-white px-3 py-2.5 text-[12px] text-[#0F172A] shadow-[0_14px_36px_-10px_rgba(15,23,42,.30)]">
            <div className="flex items-start gap-2">
              <span className="mt-[1px] shrink-0">
                {j.state === 'running' ? <Loader2 size={14} className="animate-spin text-[#005B96]" /> : j.state === 'done' ? <Check size={14} className="text-[#047857]" /> : <AlertTriangle size={14} className={j.state === 'error' ? 'text-[#B91C1C]' : 'text-[#B45309]'} />}
              </span>
              <div className="min-w-0 flex-1">
                <p className="m-0 truncate font-semibold" title={j.label}>{j.label}</p>
                <p className="m-0 mt-0.5 break-words text-[11.5px] text-[#475569]" data-export-message>
                  {j.state === 'running' ? (j.note ?? (pct == null ? 'Preparing…' : `${pct}%`)) : j.message}
                </p>
              </div>
              {j.state === 'running' && j.cancel && <button type="button" onClick={j.cancel} data-export-cancel className="shrink-0 cursor-pointer rounded-[7px] border border-[#E2E5EC] bg-white px-2 py-[3px] text-[11.5px] font-medium text-[#334155] hover:bg-[#F6F7FB]">Cancel</button>}
              {j.state === 'error' && j.retry && <button type="button" onClick={j.retry} data-export-retry className="shrink-0 cursor-pointer rounded-[7px] border border-[#005B96] bg-white px-2 py-[3px] text-[11.5px] font-semibold text-[#005B96] hover:bg-[#EFF5FA]">Retry</button>}
              {j.state !== 'running' && <button type="button" onClick={() => jobStore.dismiss(j.id)} aria-label="Dismiss" className="grid h-5 w-5 shrink-0 cursor-pointer place-items-center rounded border-0 bg-transparent text-[#94A3B8] hover:bg-[#F1F5F9]"><X size={13} /></button>}
            </div>
            {j.state === 'running' && (
              <div className="mt-2 h-[4px] overflow-hidden rounded bg-[#EEF1F5]" aria-hidden>
                <i className={`block h-full rounded bg-[#005B96] ${pct == null ? 'w-1/3 animate-pulse' : ''}`} style={pct == null ? undefined : { width: `${pct}%`, transition: 'width .2s' }} />
              </div>
            )}
          </div>
        );
      })}
    </div>,
    document.body,
  );
}

/** Keeps the tile list and the layout CSS in step with the page (route change, data arriving, resize, new settings). */
function TileRuntime() {
  const { path, custom } = useCustom();
  const ui = useUi();
  const style = useRef<HTMLStyleElement>(null);
  useEffect(() => {
    let raf = 0;
    const run = () => {
      raf = 0;
      const main = document.querySelector<HTMLElement>('.cw-dashboard main');
      if (main && style.current) { const css = scanTiles(main, custom); if (style.current.textContent !== css) style.current.textContent = css; }
    };
    const soon = () => { if (!raf) raf = requestAnimationFrame(run); };
    run();
    const mo = new MutationObserver(soon);
    const main = document.querySelector('.cw-dashboard main');
    if (main) mo.observe(main, { childList: true, subtree: true });
    window.addEventListener('resize', soon);
    return () => { mo.disconnect(); window.removeEventListener('resize', soon); if (raf) cancelAnimationFrame(raf); };
  }, [path, custom]);
  useEffect(() => {
    if (ui.editing) document.documentElement.setAttribute('data-idash-edit', ''); else document.documentElement.removeAttribute('data-idash-edit');
  }, [ui.editing]);
  useEffect(() => { uiStore.set({ editing: false, panel: null }); }, [path]);
  return <style ref={style} data-idash-layout />;
}

const seg = 'h-[26px] cursor-pointer border border-[#E2E5EC] bg-white px-2 text-[11.5px] font-medium text-[#334155] first:rounded-l-[7px] last:rounded-r-[7px] [&:not(:first-child)]:-ml-px hover:bg-[#F6F7FB] outline-none focus-visible:z-[1] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96] aria-pressed:z-[1] aria-pressed:border-[#005B96] aria-pressed:bg-[#EFF5FA] aria-pressed:font-semibold aria-pressed:text-[#005B96]';
function Seg<V extends string | number>({ label, value, options, onChange }: { label: string; value: V; options: { value: V; label: string }[]; onChange: (v: V) => void }) {
  return (
    <div role="group" aria-label={label} className="flex flex-col gap-1">
      <span className="text-[10.5px] font-semibold uppercase tracking-[.05em] text-[#64748B]">{label}</span>
      <span className="flex flex-wrap">{options.map((o) => <button key={String(o.value)} type="button" aria-pressed={o.value === value} onClick={() => onChange(o.value)} className={seg}>{o.label}</button>)}</span>
    </div>
  );
}

/** "⋯" -> Customize: chart form, sort, top-N, legend, values, title, width. Changes apply at once and are saved. */
function TilePanel() {
  const ui = useUi();
  const { custom, update } = useCustom();
  const tiles = useTiles();
  const box = useRef<HTMLDivElement>(null);
  const panel = ui.panel;
  const tile = panel ? tiles.find((t) => t.id === panel.tileId) : undefined;
  useEffect(() => {
    if (!panel) return;
    box.current?.querySelector<HTMLElement>('input,button')?.focus();
    const away = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) uiStore.set({ panel: null }); };
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') { e.stopPropagation(); uiStore.set({ panel: null }); } };
    window.addEventListener('mousedown', away, true);
    window.addEventListener('keydown', esc, true);
    return () => { window.removeEventListener('mousedown', away, true); window.removeEventListener('keydown', esc, true); };
  }, [panel]);
  if (!panel || !tile) return null;
  const p = prefsOf(custom, tile.id);
  const set = (x: Partial<TilePrefs>) => update((c) => setTilePrefs(c, tile.id, x));
  const kinds = Array.from(tile.el.querySelectorAll('[data-tile-chart]')).map((e) => e.getAttribute('data-tile-chart')!);
  const main = kinds.find((k) => FORMS[k]);
  const forms = main ? FORMS[main] : [];
  const hasList = kinds.some((k) => k !== 'grid');
  // beside the tile when there is room (so the change is visible while choosing), else under its "⋯"
  const W = 304, r = tile.el.getBoundingClientRect();
  const beside = r.right + 8 + W <= window.innerWidth - 8 ? r.right + 8 : r.left - 8 - W >= 8 ? r.left - 8 - W : null;
  const left = beside ?? Math.max(8, Math.min(panel.x - W, window.innerWidth - W - 8));
  const top = Math.max(8, Math.min(beside == null ? panel.y : r.top, window.innerHeight - 440));
  return createPortal(
    <div ref={box} role="dialog" aria-label={`Customize ${tile.title}`} data-no-export data-tile-panel
      className="fixed z-[92] flex flex-col gap-3 rounded-[12px] border border-[#E2E5EC] bg-white p-3 text-[12px] text-[#0F172A] shadow-[0_18px_44px_-12px_rgba(15,23,42,.34)]" style={{ left, top, width: W, fontFamily: FONT }}>
      <div className="flex items-center gap-2">
        <p className="m-0 min-w-0 flex-1 truncate text-[12.5px] font-semibold">Customize tile</p>
        <button type="button" onClick={() => uiStore.set({ panel: null })} aria-label="Close" className="grid h-6 w-6 cursor-pointer place-items-center rounded border-0 bg-transparent text-[#64748B] hover:bg-[#F1F5F9]"><X size={14} /></button>
      </div>
      <label className="flex flex-col gap-1">
        <span className="text-[10.5px] font-semibold uppercase tracking-[.05em] text-[#64748B]">Title</span>
        <input value={p.title ?? ''} placeholder={tile.title} maxLength={80} onChange={(e) => set({ title: e.target.value })} data-tile-rename
          className="h-[30px] rounded-[8px] border border-[#E2E5EC] px-2 text-[12px] outline-none focus:border-[#005B96]" />
      </label>
      {forms.length > 0 && <Seg<Form> label="Show as" value={p.form && forms.includes(p.form) ? p.form : forms[0]} options={forms.map((f) => ({ value: f, label: FORM_LABEL[f] }))} onChange={(f) => set({ form: f === forms[0] ? undefined : f })} />}
      {hasList && <Seg label="Sort" value={p.sort ?? 'default'} options={[{ value: 'default', label: 'Default' }, { value: 'value', label: 'Value' }, { value: 'name', label: 'Name' }]} onChange={(v) => set({ sort: v === 'default' ? undefined : (v as 'value' | 'name') })} />}
      {hasList && <Seg label="Show" value={p.top ?? 0} options={[{ value: 5, label: 'Top 5' }, { value: 10, label: 'Top 10' }, { value: 20, label: 'Top 20' }, { value: 0, label: 'All' }]} onChange={(v) => set({ top: v || undefined })} />}
      <div className="flex flex-wrap gap-x-4 gap-y-1">
        {kinds.includes('legend') && <label className="flex cursor-pointer items-center gap-1.5"><input type="checkbox" checked={p.legend ?? !(p.form === 'bar' || p.form === 'table' || p.form === 'rows')} onChange={(e) => set({ legend: e.target.checked })} />Legend</label>}
        {kinds.length > 0 && <label className="flex cursor-pointer items-center gap-1.5"><input type="checkbox" checked={p.values !== false} onChange={(e) => set({ values: e.target.checked ? undefined : false })} />Values</label>}
      </div>
      <Seg<Size | ''> label="Width" value={custom.size?.[tile.id] ?? ''} options={[{ value: '', label: 'Auto' }, ...SIZES.map((s) => ({ value: s.key as Size | '', label: s.key === 'F' ? 'Full' : s.key }))]}
        onChange={(v) => update((c) => { const size = { ...c.size }; if (v) size[tile.id] = v; else delete size[tile.id]; return { ...c, size }; })} />
      <div className="flex items-center gap-2 border-t border-[#F1F3F7] pt-2.5">
        <span className="flex-1 text-[11px] text-[#64748B]">{tileIsCustom(custom, tile.id) ? 'Saved for you on this page' : 'Default settings'}</span>
        <button type="button" disabled={!tileIsCustom(custom, tile.id)} onClick={() => update((c) => resetTile(c, tile.id))} data-tile-reset
          className="h-[28px] cursor-pointer rounded-[8px] border border-[#E2E5EC] bg-white px-2.5 text-[12px] font-medium text-[#334155] hover:bg-[#F6F7FB] disabled:cursor-default disabled:opacity-50">Reset</button>
      </div>
    </div>,
    document.body,
  );
}

export function ExportHost() {
  const path = usePathname();
  useEffect(() => {
    // Ctrl+P / File > Print: only pages built from tiles are swapped for the exact copy
    const before = () => { if (!isPrinting() && document.querySelector('.cw-dashboard main [data-tile]')) { try { printPageNow(); } catch { /* fall back to the browser's own print */ } } };
    window.addEventListener('beforeprint', before);
    return () => window.removeEventListener('beforeprint', before);
  }, [path]);
  return (
    <>
      <style dangerouslySetInnerHTML={{ __html: STAGE_CSS + EXTRA_CSS + AUTO_TILE_CSS }} />
      <AutoTiles />
      <TileRuntime />
      <PageTools />
      <LayoutEditor />
      <TilePanel />
      <ExportStage />
      <ExportToasts />
    </>
  );
}
