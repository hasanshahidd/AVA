'use client';

/**
 * <LayoutEditor> — "Customize" in the top bar opens an edit mode with a fixed bar at the top of the window:
 *
 *   Editing layout · Hidden tiles (n) · Reset to default (asks first) · Cancel (discards) · Done (keeps)
 *
 * While it is on, every tile carries a toolbar: drag handle (drag onto another tile of the same row), ◀ ▶
 * (the keyboard way), a size S · M · L · Full, and Hide (the eye). Hidden tiles come back from "Hidden tiles".
 * Esc = Done. Everything is stored in the page customisation (custom.ts) and applied as CSS, so it survives a
 * reload, travels in saved views, and is what every download and print shows. Cancel restores the copy taken
 * when the edit mode opened.
 */
import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Check, ChevronLeft, ChevronRight, Eye, EyeOff, GripVertical, LayoutDashboard, RotateCcw, X } from 'lucide-react';
import { SIZES, customStore, isCustom, moveTile, uiStore, useCustom, useTiles, useUi, type Custom, type Size, type TileInfo } from '@/lib/interactive/export/custom';
import { FONT } from './styles';

const tool = 'grid h-[28px] min-w-[28px] cursor-pointer place-items-center rounded-[7px] border border-[#C7D2E4] bg-white px-1.5 text-[12px] font-semibold text-[#334155] hover:bg-[#EFF5FA] outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96] disabled:cursor-default disabled:opacity-40';
const toolOn = `${tool} !border-[#005B96] !bg-[#005B96] !text-white hover:!bg-[#014A81]`;
const barBtn = 'inline-flex h-[30px] cursor-pointer items-center gap-1.5 rounded-[8px] border border-[#D5DEEA] bg-white px-3 text-[12px] font-semibold text-[#334155] hover:bg-[#F6F7FB] outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96] disabled:cursor-default disabled:opacity-50';
const primary = 'inline-flex h-[30px] cursor-pointer items-center gap-1.5 rounded-[8px] border-0 bg-[#005B96] px-3.5 text-[12px] font-semibold text-white hover:bg-[#014A81] outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#005B96]';
/** Sizes offered while editing (a stored XL from an older layout still applies). */
const OFFER: Size[] = ['S', 'M', 'L', 'F'];
const SIZE_TIP: Record<string, string> = { S: 'Small: a quarter of the row', M: 'Medium: a third of the row', L: 'Large: half the row', F: 'Full: the whole row' };

export function LayoutEditor() {
  const ui = useUi();
  const tiles = useTiles();
  const { path, custom, update } = useCustom();
  const [drag, setDrag] = useState<string | null>(null);
  const [over, setOver] = useState<{ id: string; after: boolean } | null>(null);
  const [list, setList] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const before = useRef<Custom | null>(null);
  const hidden = custom.hidden ?? [];

  const done = () => { before.current = null; uiStore.set({ editing: false }); };
  const cancel = () => { if (before.current) customStore.set(path, before.current); done(); };
  useEffect(() => {
    if (!ui.editing) { setList(false); setConfirm(false); before.current = null; return; }
    if (!before.current) before.current = customStore.get(path);       // what Cancel goes back to
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape' && !document.querySelector('[data-idash-menu],[data-tile-panel]')) { before.current = null; uiStore.set({ editing: false }); } };
    window.addEventListener('keydown', esc);
    return () => window.removeEventListener('keydown', esc);
  }, [ui.editing, path]);
  if (!ui.editing) return null;

  const setSize = (id: string, s: Size | null) => update((c) => { const size = { ...c.size }; if (s) size[id] = s; else delete size[id]; return { ...c, size }; });
  const setHidden = (id: string, hide: boolean) => update((c) => ({ ...c, hidden: [...(c.hidden ?? []).filter((h) => h !== id), ...(hide ? [id] : [])] }));
  const groupOf = (id: string) => tiles.find((t) => t.id === id)?.group;
  const hiddenTiles = tiles.filter((t) => hidden.includes(t.id));

  const handle = (t: TileInfo) => {
    const canDrop = !!drag && drag !== t.id && groupOf(drag) === t.group && t.movable;
    const mark = over?.id === t.id && canDrop;
    const size = custom.size?.[t.id];
    return createPortal(
      <div data-no-export data-layout-handle={t.id}
        // a tile can be a link (KPI tiles): a click on its handle must never follow that link
        onClick={(e) => { e.preventDefault(); e.stopPropagation(); }}
        onDragOver={(e) => {
          if (!canDrop) return;
          e.preventDefault(); e.dataTransfer.dropEffect = 'move';
          const r = e.currentTarget.getBoundingClientRect();
          const after = e.clientX > r.left + r.width / 2;
          if (over?.id !== t.id || over.after !== after) setOver({ id: t.id, after });
        }}
        onDragLeave={() => { if (over?.id === t.id) setOver(null); }}
        onDrop={(e) => { if (!canDrop || !drag) return; e.preventDefault(); const after = over?.id === t.id ? over.after : false; update((c) => moveTile(c, tiles, drag, { target: t.id, after })); setDrag(null); setOver(null); }}
        className="absolute inset-0 z-[6] flex flex-col items-center justify-center rounded-[inherit] border-2 border-dashed border-[#005B96] bg-[rgba(239,245,250,.62)] p-2"
        style={{ fontFamily: FONT, opacity: drag === t.id ? 0.45 : 1, boxShadow: mark ? `inset ${over!.after ? '-6px' : '6px'} 0 0 0 #005B96` : undefined }}>
        <div className="flex max-w-full flex-wrap items-center justify-center gap-1 rounded-[10px] border border-[#C7D2E4] bg-white p-1 shadow-[0_6px_18px_-6px_rgba(15,23,42,.3)]" role="toolbar" aria-label={`Layout of ${t.title}`}>
          <span draggable={t.movable} data-layout-drag
            onDragStart={(e) => { e.dataTransfer.setData('text/plain', t.id); e.dataTransfer.effectAllowed = 'move'; setDrag(t.id); }}
            onDragEnd={() => { setDrag(null); setOver(null); }}
            className="inline-flex h-[28px] items-center gap-1 rounded-[7px] border border-[#C7D2E4] bg-[#F6F9FC] px-1.5 text-[11.5px] font-semibold text-[#334155]"
            style={{ cursor: t.movable ? 'grab' : 'not-allowed' }} title={t.movable ? `Drag “${t.title}” onto another tile in its row to move it there` : 'This tile cannot be moved'}>
            <GripVertical size={14} aria-hidden />Drag
          </span>
          <button type="button" className={tool} disabled={!t.movable} onClick={() => update((c) => moveTile(c, tiles, t.id, { step: -1 }))} aria-label={`Move ${t.title} earlier`} title="Move this tile one place earlier" data-layout-move="-1"><ChevronLeft size={14} /></button>
          <button type="button" className={tool} disabled={!t.movable} onClick={() => update((c) => moveTile(c, tiles, t.id, { step: 1 }))} aria-label={`Move ${t.title} later`} title="Move this tile one place later" data-layout-move="1"><ChevronRight size={14} /></button>
          <span className="mx-0.5 h-[18px] w-px bg-[#E2E5EC]" aria-hidden />
          <span className="px-0.5 text-[11px] font-medium text-[#64748B]" aria-hidden>Size</span>
          {OFFER.map((k) => (
            <button key={k} type="button" className={size === k ? toolOn : tool} aria-pressed={size === k} onClick={() => setSize(t.id, size === k ? null : k)}
              aria-label={`${t.title}: ${SIZES.find((s) => s.key === k)?.label}`} title={`${SIZE_TIP[k]}. Click again for the default size.`} data-layout-size={k}>{k === 'F' ? 'Full' : k}</button>
          ))}
          <span className="mx-0.5 h-[18px] w-px bg-[#E2E5EC]" aria-hidden />
          <button type="button" className={`${tool} !inline-flex items-center gap-1 !px-2`} onClick={() => setHidden(t.id, true)} aria-label={`Hide ${t.title}`} title="Hide this tile. Bring it back from “Hidden tiles” in the bar at the top." data-layout-hide><EyeOff size={14} />Hide</button>
        </div>
        <span className="mt-1.5 max-w-full truncate rounded-full bg-white/90 px-2 text-[11px] font-medium text-[#334155]">{t.title}</span>
      </div>,
      t.el,
      `handle-${t.id}`,
    );
  };

  return (
    <>
      {createPortal(
        <div data-no-export data-layout-bar role="region" aria-label="Editing layout"
          className="fixed inset-x-0 top-0 z-[95] flex min-h-[52px] flex-wrap items-center gap-2 border-b-2 border-[#005B96] bg-[#EFF5FA] px-4 py-2 text-[12px] text-[#0F172A] shadow-[0_8px_24px_-12px_rgba(15,23,42,.35)]" style={{ fontFamily: FONT }}>
          <LayoutDashboard size={16} aria-hidden className="text-[#005B96]" />
          <b className="text-[13px] font-semibold text-[#005B96]">Editing layout</b>
          <span className="hidden text-[#475569] md:inline">Drag a tile by its handle, pick a size, or hide it.</span>
          <span className="ml-auto" />
          <span className="relative">
            <button type="button" className={barBtn} disabled={!hiddenTiles.length} onClick={() => setList((o) => !o)} aria-expanded={list} data-layout-list
              title={hiddenTiles.length ? 'Show a tile you hid' : 'No tile is hidden'}><Eye size={13} aria-hidden />Hidden tiles ({hiddenTiles.length})</button>
            {list && hiddenTiles.length > 0 && (
              <div role="dialog" aria-label="Hidden tiles" className="absolute right-0 top-[calc(100%+6px)] max-h-[60vh] w-[290px] overflow-y-auto rounded-[12px] border border-[#E2E5EC] bg-white p-1.5 shadow-[0_14px_36px_-10px_rgba(15,23,42,.30)]">
                {hiddenTiles.map((t) => (
                  <div key={t.id} className="flex items-center gap-2 rounded-[7px] px-2 py-[5px] hover:bg-[#F2F6FA]" data-layout-hidden={t.id}>
                    <span className="min-w-0 flex-1 truncate">{t.title}</span>
                    <button type="button" className={barBtn} onClick={() => setHidden(t.id, false)} title="Show this tile again"><Eye size={13} aria-hidden />Show</button>
                  </div>
                ))}
                <button type="button" className="mt-1 w-full cursor-pointer rounded-[7px] border-0 bg-transparent px-2 py-[6px] text-left text-[12px] font-semibold text-[#005B96] hover:bg-[#F2F6FA]"
                  onClick={() => { update((c) => ({ ...c, hidden: [] })); setList(false); }}>Show all</button>
              </div>
            )}
          </span>
          {confirm ? (
            <span className="inline-flex items-center gap-1.5 rounded-[8px] border border-[#F2C9A0] bg-[#FFF8F0] px-2 py-1" role="alertdialog" aria-label="Reset to default">
              <span className="text-[#92400E]">Reset order, sizes, hidden tiles and tile settings?</span>
              <button type="button" className={barBtn} onClick={() => { update(() => ({})); setConfirm(false); }} data-layout-reset-yes>Reset</button>
              <button type="button" className={barBtn} onClick={() => setConfirm(false)}>Keep</button>
            </span>
          ) : (
            <button type="button" className={barBtn} disabled={!isCustom(custom)} onClick={() => setConfirm(true)} data-layout-reset title="Back to the product's default order, sizes, visibility and tile settings (asks first)"><RotateCcw size={13} aria-hidden />Reset to default</button>
          )}
          <button type="button" className={barBtn} onClick={cancel} data-layout-cancel title="Leave edit mode and discard the changes made since you opened it"><X size={13} aria-hidden />Cancel</button>
          <button type="button" className={primary} onClick={done} data-layout-done title="Leave edit mode and keep the changes (Esc)"><Check size={13} aria-hidden />Done</button>
        </div>,
        document.body,
      )}
      {tiles.filter((t) => t.el.isConnected && !hidden.includes(t.id)).map(handle)}
    </>
  );
}
