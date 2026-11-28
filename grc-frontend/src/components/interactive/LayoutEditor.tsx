'use client';

/**
 * <LayoutEditor> — "Customize" in the top bar. While it is on, every tile carries a handle:
 *   drag it onto another tile of the same row group to move it (native HTML5 drag and drop);
 *   ◀ ▶ move it one place (the keyboard way); S · M · L · XL · Full set its width in grid steps;
 *   the eye hides it. The bar at the top lists every tile (show / hide), and resets the layout.
 * Everything is stored in the page customisation (custom.ts) and applied as CSS, so it survives a
 * reload, travels in saved views and links, and is what every download and print shows.
 */
import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { ChevronLeft, ChevronRight, Eye, EyeOff, GripVertical, RotateCcw } from 'lucide-react';
import { SIZES, moveTile, uiStore, useCustom, useTiles, useUi, type Size, type TileInfo } from '@/lib/interactive/export/custom';
import { FONT } from './styles';

const tool = 'grid h-[28px] min-w-[28px] cursor-pointer place-items-center rounded-[7px] border border-[#C7D2E4] bg-white px-1.5 text-[12px] font-semibold text-[#334155] hover:bg-[#EFF5FA] outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96] disabled:cursor-default disabled:opacity-40 aria-pressed:border-[#005B96] aria-pressed:bg-[#005B96] aria-pressed:text-white';
const barBtn = 'inline-flex h-[30px] cursor-pointer items-center gap-1.5 rounded-[8px] border border-[#E2E5EC] bg-white px-2.5 text-[12px] font-medium text-[#334155] hover:bg-[#F6F7FB] outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96] disabled:cursor-default disabled:opacity-50';

export function LayoutEditor() {
  const ui = useUi();
  const tiles = useTiles();
  const { custom, update } = useCustom();
  const [drag, setDrag] = useState<string | null>(null);
  const [over, setOver] = useState<{ id: string; after: boolean } | null>(null);
  const [list, setList] = useState(false);
  const [top, setTop] = useState(56);
  const bar = useRef<HTMLDivElement>(null);
  const hidden = custom.hidden ?? [];

  useEffect(() => {
    if (!ui.editing) { setList(false); return; }
    setTop(Math.round(document.querySelector('.cw-dashboard header')?.getBoundingClientRect().bottom ?? 48) + 8);
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape' && !document.querySelector('[data-idash-menu],[data-tile-panel]')) uiStore.set({ editing: false }); };
    window.addEventListener('keydown', esc);
    return () => window.removeEventListener('keydown', esc);
  }, [ui.editing]);
  if (!ui.editing) return null;

  const setSize = (id: string, s: Size | null) => update((c) => { const size = { ...c.size }; if (s) size[id] = s; else delete size[id]; return { ...c, size }; });
  const setHidden = (id: string, hide: boolean) => update((c) => ({ ...c, hidden: [...(c.hidden ?? []).filter((h) => h !== id), ...(hide ? [id] : [])] }));
  const groupOf = (id: string) => tiles.find((t) => t.id === id)?.group;
  const changed = !!(custom.seq && Object.keys(custom.seq).length) || !!(custom.size && Object.keys(custom.size).length) || hidden.length > 0;

  const handle = (t: TileInfo) => {
    const canDrop = !!drag && drag !== t.id && groupOf(drag) === t.group && t.movable;
    const mark = over?.id === t.id && canDrop;
    return createPortal(
      <div data-no-export data-layout-handle={t.id} draggable={t.movable}
        onDragStart={(e) => { e.dataTransfer.setData('text/plain', t.id); e.dataTransfer.effectAllowed = 'move'; setDrag(t.id); }}
        onDragEnd={() => { setDrag(null); setOver(null); }}
        onDragOver={(e) => {
          if (!canDrop) return;
          e.preventDefault(); e.dataTransfer.dropEffect = 'move';
          const r = e.currentTarget.getBoundingClientRect();
          const after = e.clientX > r.left + r.width / 2;
          if (over?.id !== t.id || over.after !== after) setOver({ id: t.id, after });
        }}
        onDragLeave={() => { if (over?.id === t.id) setOver(null); }}
        onDrop={(e) => { if (!canDrop || !drag) return; e.preventDefault(); const after = over?.id === t.id ? over.after : false; update((c) => moveTile(c, tiles, drag, { target: t.id, after })); setDrag(null); setOver(null); }}
        className="absolute inset-0 z-[6] flex flex-col items-center justify-start rounded-[inherit] border-2 border-dashed border-[#005B96] bg-[rgba(239,245,250,.72)] p-2"
        style={{ fontFamily: FONT, cursor: t.movable ? 'grab' : 'default', opacity: drag === t.id ? 0.45 : 1, boxShadow: mark ? `inset ${over!.after ? '-6px' : '6px'} 0 0 0 #005B96` : undefined }}>
        <div className="flex max-w-full flex-wrap items-center justify-center gap-1 rounded-[10px] border border-[#C7D2E4] bg-white p-1 shadow-[0_6px_18px_-6px_rgba(15,23,42,.3)]" role="toolbar" aria-label={`Layout of ${t.title}`}>
          <span className="inline-flex max-w-[190px] items-center gap-1 truncate px-1 text-[12px] font-semibold text-[#0F172A]" title={t.movable ? 'Drag to move' : 'This tile cannot be moved'}><GripVertical size={14} aria-hidden className="shrink-0 text-[#64748B]" /><span className="truncate">{t.title}</span></span>
          <button type="button" className={tool} disabled={!t.movable} onClick={() => update((c) => moveTile(c, tiles, t.id, { step: -1 }))} aria-label={`Move ${t.title} earlier`} title="Move earlier" data-layout-move="-1"><ChevronLeft size={14} /></button>
          <button type="button" className={tool} disabled={!t.movable} onClick={() => update((c) => moveTile(c, tiles, t.id, { step: 1 }))} aria-label={`Move ${t.title} later`} title="Move later" data-layout-move="1"><ChevronRight size={14} /></button>
          {SIZES.map((s) => (
            <button key={s.key} type="button" className={tool} aria-pressed={custom.size?.[t.id] === s.key} onClick={() => setSize(t.id, custom.size?.[t.id] === s.key ? null : s.key)}
              aria-label={`${t.title}: ${s.label}`} title={`${s.label} — click again for the default width`} data-layout-size={s.key}>{s.key === 'F' ? 'Full' : s.key}</button>
          ))}
          <button type="button" className={tool} onClick={() => setHidden(t.id, true)} aria-label={`Hide ${t.title}`} title="Hide this tile" data-layout-hide><EyeOff size={14} /></button>
        </div>
      </div>,
      t.el,
      `handle-${t.id}`,
    );
  };

  return (
    <>
      {createPortal(
        <div ref={bar} data-no-export data-layout-bar role="region" aria-label="Customize layout"
          className="fixed left-1/2 z-[58] flex max-w-[calc(100vw-32px)] -translate-x-1/2 items-center gap-2 rounded-[12px] border border-[#C7D2E4] bg-white px-3 py-1.5 text-[12px] text-[#0F172A] shadow-[0_14px_36px_-10px_rgba(15,23,42,.35)]" style={{ top, fontFamily: FONT }}>
          <b className="font-semibold text-[#005B96]">Customize layout</b>
          <span className="hidden text-[#64748B] lg:inline">Drag a tile onto another to move it · pick a width · hide what you do not need</span>
          <span className="relative">
            <button type="button" className={barBtn} onClick={() => setList((o) => !o)} aria-expanded={list} data-layout-list><Eye size={13} aria-hidden />Tiles{hidden.length > 0 && ` · ${hidden.length} hidden`}</button>
            {list && (
              <div role="dialog" aria-label="Show or hide tiles" className="absolute right-0 top-[calc(100%+6px)] max-h-[60vh] w-[280px] overflow-y-auto rounded-[12px] border border-[#E2E5EC] bg-white p-1.5 shadow-[0_14px_36px_-10px_rgba(15,23,42,.30)]">
                {tiles.map((t) => (
                  <label key={t.id} className="flex cursor-pointer items-center gap-2 rounded-[7px] px-2 py-[6px] hover:bg-[#F2F6FA]" data-layout-toggle={t.id}>
                    <input type="checkbox" checked={!hidden.includes(t.id)} onChange={(e) => setHidden(t.id, !e.target.checked)} />
                    <span className="min-w-0 flex-1 truncate">{t.title}</span>
                    {custom.size?.[t.id] && <span className="text-[10.5px] font-semibold text-[#005B96]">{custom.size[t.id] === 'F' ? 'Full' : custom.size[t.id]}</span>}
                  </label>
                ))}
              </div>
            )}
          </span>
          <button type="button" className={barBtn} disabled={!changed} onClick={() => update((c) => ({ tiles: c.tiles }))} data-layout-reset title="Back to the default order, widths and visibility"><RotateCcw size={13} aria-hidden />Reset layout</button>
          <button type="button" onClick={() => uiStore.set({ editing: false })} data-layout-done className="h-[30px] cursor-pointer rounded-[8px] border-0 bg-[#005B96] px-3 text-[12px] font-semibold text-white hover:bg-[#014A81]">Done</button>
        </div>,
        document.body,
      )}
      {tiles.filter((t) => t.el.isConnected && !hidden.includes(t.id)).map(handle)}
    </>
  );
}
