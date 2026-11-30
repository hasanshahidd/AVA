'use client';

/**
 * <PageTools> — the page-level controls the kit puts in the top bar of every page:
 *
 *   Download ▾   Exactly what I see (PNG / copy) · whole page as image · whole page as PDF (with an open
 *                drill-down, optionally with every tile's rows) · all tiles' data as one Excel workbook ·
 *                Print (exact, with rows, ink-saving)
 *   Customize    layout edit mode (drag, resize, hide — see LayoutEditor)
 *   Views        save the customisation (layout + tile settings + page filters) as a named view, set one
 *                as "my default", share it, copy a link (?view=<id>), reset
 *
 * Mounted by ExportHost; it slots itself into the header, so no page and no header file needs editing.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useSearchParams } from 'next/navigation';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Bookmark, ChevronDown, Download, LayoutDashboard, Link2, Star, Trash2, Users } from 'lucide-react';
import { savedViewsApi, type SavedView } from '@/lib/interactive/api';
import { pagePdf, pagePicture, pagePrint, pageWorkbook, type Source } from '@/lib/interactive/export/actions';
import { customStore, isCustom, tidy, uiStore, useCustom, useTiles, useUi, type Custom } from '@/lib/interactive/export/custom';
import { runJob } from '@/lib/interactive/export/jobs';
import { readNs, writeNs, type Filters } from '@/lib/interactive/filters';
import { updateUrl } from '@/lib/interactive/useUrlFilters';
import type { MenuItem } from './ContextMenu';
import { useOverlays } from './overlays';
import { FONT } from './styles';
import { sourceOfTile } from './tileTools';

const DEFAULT_NAME = '__default';
const btn = 'inline-flex h-8 shrink-0 cursor-pointer items-center gap-1.5 rounded-[9px] border border-[#E2E5EC] bg-white px-2.5 text-[12px] font-semibold text-[#334155] hover:bg-[#F6F7FB] outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#005B96] aria-pressed:border-[#005B96] aria-pressed:bg-[#EFF5FA] aria-pressed:text-[#005B96]';

/** The open drill-down, registered by the drawer so page exports can include it. */
let drawerSource: (() => { top: Source; levels: Source[] }) | null = null;
export const setDrawerSource = (f: typeof drawerSource) => { drawerSource = f; };
export const getDrawerSource = () => drawerSource?.() ?? null;

type Payload = { v: 1; custom: Custom; pf: Filters };

export function PageTools() {
  const [slot, setSlot] = useState<HTMLElement | null>(null);
  useEffect(() => {
    const header = document.querySelector('.cw-dashboard header');
    if (!header) return;
    const el = document.createElement('div');
    el.setAttribute('data-idash-page-tools', '');
    el.className = 'ml-3 flex shrink-0 items-center gap-1.5';
    header.insertBefore(el, header.lastElementChild);
    setSlot(el);
    return () => { el.remove(); setSlot(null); };
  }, []);
  return slot ? createPortal(<Tools />, slot) : null;
}

function Tools() {
  const overlays = useOverlays();
  const ui = useUi();
  const tiles = useTiles();
  const { path, custom } = useCustom();
  const dl = useRef<HTMLButtonElement>(null);
  const hidden = (custom.hidden ?? []).length;

  const openDownload = () => {
    const r = dl.current!.getBoundingClientRect();
    const d = getDrawerSource();
    const rows = () => tiles.map((t) => sourceOfTile(t.el)).filter((s): s is Source => !!s?.entity?.implemented && !(custom.hidden ?? []).includes(tiles.find((t) => t.el === s.el)?.id ?? ''));
    const withData = tiles.some((t) => sourceOfTile(t.el)?.entity?.implemented);
    const items: MenuItem[] = [
      { label: 'Exactly what I see (PNG)', hint: d ? 'with drill-down' : undefined, onSelect: () => { void pagePicture('png', 'view'); } },
      { label: 'Copy what I see', hint: 'paste in slides', onSelect: () => { void pagePicture('copy', 'view'); } },
      { label: 'Whole page as image (PNG)', onSelect: () => { void pagePicture('png', 'full'); } },
      { label: 'Whole page as PDF', hint: d ? '+ drill-down' : undefined, onSelect: () => { void pagePdf({ drawer: d?.top }); } },
      ...(withData ? [{ label: 'Whole page as PDF + every tile’s rows', onSelect: () => { void pagePdf({ drawer: d?.top, rows: rows() }); } } as MenuItem] : []),
      ...(tiles.length ? [{ label: 'All tiles’ data (Excel workbook)', hint: `${tiles.length} sheets`, onSelect: () => { void pageWorkbook(sourceOfTile); } } as MenuItem] : []),
      { separator: true },
      { label: 'Print page…', hint: 'Ctrl+P', onSelect: () => { void pagePrint({ drawer: d?.top }); } },
      ...(withData ? [{ label: 'Print page + every tile’s rows…', onSelect: () => { void pagePrint({ drawer: d?.top, rows: rows() }); } } as MenuItem] : []),
      { label: 'Print, ink-saving (greyscale)…', onSelect: () => { void pagePrint({ drawer: d?.top, ink: true }); } },
    ];
    overlays.showMenu(r.right - 290, r.bottom + 6, items, 'Download or print this page');
  };

  return (
    <>
      <button ref={dl} type="button" className={btn} onClick={openDownload} aria-haspopup="menu" data-page-download title="Download or print this page exactly as you see it">
        <Download size={13} aria-hidden style={{ color: '#005B96' }} />Download<ChevronDown size={12} aria-hidden />
      </button>
      {tiles.length > 0 && (
        <button type="button" className={btn} aria-pressed={ui.editing} onClick={() => uiStore.set({ editing: !ui.editing, panel: null })} data-page-customize
          title="Drag tiles to reorder, resize them, hide or show them">
          <LayoutDashboard size={13} aria-hidden style={{ color: '#005B96' }} />{ui.editing ? 'Done' : 'Customize'}
          {!ui.editing && hidden > 0 && <span className="rounded-full bg-[#EFF5FA] px-1.5 text-[10.5px] font-semibold text-[#005B96]" title={`${hidden} hidden`}>{hidden} hidden</span>}
        </button>
      )}
      {tiles.length > 0 && <Views key={path} path={path} custom={custom} />}
    </>
  );
}

/** Saved customisation: named views, my default, share, link, reset. Stored through /ui/saved-views. */
function Views({ path, custom }: { path: string; custom: Custom }) {
  const scope = `custom:${path}`.slice(0, 120);
  const qc = useQueryClient();
  const sp = useSearchParams();
  const viewId = Number(sp?.get('view')) || null;
  const [open, setOpen] = useState(false);
  const [name, setName] = useState('');
  const [note, setNote] = useState('');
  const box = useRef<HTMLSpanElement>(null);
  const applied = useRef(false);
  const local = customStore.has(path);
  // The list is needed up front only to honour a ?view= link or a saved default on a browser with no working copy.
  const views = useQuery({ queryKey: ['idash', 'saved-views', scope], queryFn: () => savedViewsApi.list(scope), enabled: open || !!viewId || !local, staleTime: 30_000, retry: 1 });
  const done = () => qc.invalidateQueries({ queryKey: ['idash', 'saved-views', scope] });
  const mine = (views.data ?? []).find((v) => v.is_mine && v.name === DEFAULT_NAME);
  const listed = (views.data ?? []).filter((v) => v.name !== DEFAULT_NAME);

  const apply = useCallback((v: SavedView | null) => {
    const p = (v?.payload ?? {}) as Partial<Payload>;
    customStore.set(path, tidy(p.custom ?? {}));
    updateUrl((u) => { writeNs(u, 'pf', p.pf ?? {}); }, 'push');
  }, [path]);
  const current = (): Payload => ({ v: 1, custom, pf: readNs(new URLSearchParams(window.location.search), 'pf') });

  useEffect(() => {
    if (applied.current || !views.data) return;
    applied.current = true;
    const linked = viewId ? views.data.find((v) => v.id === viewId) : undefined;
    if (linked) { apply(linked); setNote(`Showing the view “${linked.name}”`); }
    else if (viewId) setNote('That shared view is no longer available');
    else if (!local && mine) apply(mine);
  }, [views.data, viewId, local, mine, apply]);

  const save = useMutation({ mutationFn: () => savedViewsApi.create({ scope, name: name.trim(), payload: current() as unknown as Record<string, unknown>, is_shared: false }), onSuccess: () => { setName(''); setNote('View saved'); done(); } });
  const remove = useMutation({ mutationFn: (id: number) => savedViewsApi.remove(id), onSuccess: done });
  const share = useMutation({ mutationFn: (v: SavedView) => savedViewsApi.update(v.id, { is_shared: !v.is_shared }), onSuccess: done });
  const makeDefault = useMutation({
    mutationFn: async (payload: Payload | null) => {
      if (!payload) { if (mine) await savedViewsApi.remove(mine.id); return; }
      if (mine) await savedViewsApi.update(mine.id, { payload: payload as unknown as Record<string, unknown> });
      else await savedViewsApi.create({ scope, name: DEFAULT_NAME, payload: payload as unknown as Record<string, unknown>, is_shared: false });
    },
    onSuccess: (_d, payload) => { setNote(payload ? 'Saved as your default for this page' : 'Default removed'); done(); },
  });
  const copyLink = (v: SavedView) => runJob(`Link to “${v.name}”`, async () => {
    const u = new URL(window.location.href);
    u.search = ''; u.searchParams.set('view', String(v.id));
    await navigator.clipboard.writeText(u.toString());   // first, while the click still allows it
    if (v.is_mine && !v.is_shared) { await savedViewsApi.update(v.id, { is_shared: true }); void done(); }   // a link only opens for colleagues if the view is shared
    return 'Link copied — it opens this view for anyone in your organisation';
  });
  const failed = save.isError || remove.isError || share.isError || makeDefault.isError;

  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false); };
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') { e.stopPropagation(); setOpen(false); } };
    window.addEventListener('mousedown', away, true);
    window.addEventListener('keydown', esc, true);
    return () => { window.removeEventListener('mousedown', away, true); window.removeEventListener('keydown', esc, true); };
  }, [open]);
  useEffect(() => { if (!note) return; const t = window.setTimeout(() => setNote(''), 4000); return () => window.clearTimeout(t); }, [note]);

  const icon = 'grid h-6 w-6 shrink-0 cursor-pointer place-items-center rounded border-0 bg-transparent hover:bg-[#E2E8F0]';
  const line = 'w-full cursor-pointer rounded-[7px] border-0 bg-transparent px-2 py-[6px] text-left text-[12px] text-[#0F172A] hover:bg-[#F2F6FA] disabled:cursor-default disabled:text-[#94A3B8] disabled:hover:bg-transparent';
  return (
    <span ref={box} className="relative inline-flex" data-page-views>
      <button type="button" className={btn} onClick={() => setOpen((o) => !o)} aria-haspopup="dialog" aria-expanded={open} title="Saved views of this page: layout, tile settings and filters">
        <Bookmark size={13} aria-hidden style={{ color: '#005B96' }} />Views{isCustom(custom) && <i aria-label="customised" title="This page is customised" className="h-[7px] w-[7px] rounded-full bg-[#005B96]" />}
      </button>
      {open && (
        <div role="dialog" aria-label="Saved views of this page" className="absolute right-0 top-[calc(100%+6px)] z-[80] w-[320px] rounded-[12px] border border-[#E2E5EC] bg-white p-2 text-[12px] font-normal text-[#0F172A] shadow-[0_14px_36px_-10px_rgba(15,23,42,.30)]" style={{ fontFamily: FONT }}>
          <div className="max-h-[220px] overflow-y-auto">
            {views.isLoading ? <p className="m-0 px-2 py-2 text-[#64748B]">Loading…</p>
              : views.isError ? <p className="m-0 px-2 py-2 text-[#B45309]">Could not load saved views. <button type="button" className="cursor-pointer border-0 bg-transparent p-0 font-semibold text-[#005B96] underline" onClick={() => views.refetch()}>Retry</button></p>
              : !listed.length ? <p className="m-0 px-2 py-2 text-[#64748B]">No saved views yet. Arrange the page, then save it below.</p>
              : listed.map((v) => (
                <div key={v.id} className="flex items-center gap-0.5 rounded-[7px] hover:bg-[#F2F6FA]" data-saved-view={v.name}>
                  <button type="button" onClick={() => { apply(v); setNote(`Applied “${v.name}”`); }} title={`Apply “${v.name}”`} className="min-w-0 flex-1 cursor-pointer truncate border-0 bg-transparent px-2 py-[6px] text-left text-[12px] text-[#0F172A]">
                    {v.name}{!v.is_mine && <span className="text-[#94A3B8]"> · shared</span>}
                  </button>
                  <button type="button" onClick={() => makeDefault.mutate(v.payload as unknown as Payload)} aria-label={`Set ${v.name} as my default`} title="Set as my default for this page" className={`${icon} text-[#94A3B8] hover:text-[#B45309]`}><Star size={13} /></button>
                  <button type="button" onClick={() => { void copyLink(v); }} aria-label={`Copy link to ${v.name}`} title="Copy link (shares the view with your organisation)" className={`${icon} text-[#94A3B8] hover:text-[#005B96]`}><Link2 size={13} /></button>
                  {v.is_mine && <button type="button" onClick={() => share.mutate(v)} aria-pressed={v.is_shared} aria-label={v.is_shared ? `Stop sharing ${v.name}` : `Share ${v.name}`} title={v.is_shared ? 'Shared with everyone — click to make private' : 'Share with everyone in the organisation'} className={`${icon} ${v.is_shared ? 'text-[#005B96]' : 'text-[#94A3B8]'}`}><Users size={13} /></button>}
                  {v.is_mine && <button type="button" onClick={() => remove.mutate(v.id)} aria-label={`Delete ${v.name}`} title="Delete" className={`${icon} text-[#94A3B8] hover:!bg-[#FDECEC] hover:text-[#B91C1C]`}><Trash2 size={13} /></button>}
                </div>
              ))}
          </div>
          <form className="mt-1.5 flex gap-1.5 border-t border-[#F1F3F7] pt-2" onSubmit={(e) => { e.preventDefault(); if (name.trim() && name.trim() !== DEFAULT_NAME) save.mutate(); }}>
            <input value={name} onChange={(e) => setName(e.target.value)} maxLength={120} placeholder="Save current view as…" aria-label="View name" data-view-name
              className="h-[28px] min-w-0 flex-1 rounded-[7px] border border-[#E2E5EC] px-2 text-[12px] outline-none focus:border-[#005B96]" />
            <button type="submit" disabled={!name.trim() || save.isPending} className="h-[28px] cursor-pointer rounded-[7px] border-0 bg-[#005B96] px-3 text-[12px] font-semibold text-white hover:bg-[#014A81] disabled:cursor-default disabled:opacity-50">Save</button>
          </form>
          <div className="mt-1.5 flex flex-col border-t border-[#F1F3F7] pt-1.5">
            <button type="button" className={line} onClick={() => makeDefault.mutate(current())} data-view-default>Set what I see now as my default</button>
            <button type="button" className={line} disabled={!mine} onClick={() => { apply(mine ?? null); setNote('Back to your default'); }}>Reset to my default{mine ? '' : ' (none saved)'}</button>
            <button type="button" className={line} disabled={!isCustom(custom)} onClick={() => { apply(null); setNote('Back to the product default'); }} data-view-reset>Reset to the product default</button>
            {mine && <button type="button" className={line} onClick={() => makeDefault.mutate(null)}>Forget my default</button>}
          </div>
          {(note || failed) && <p role="status" className={`m-0 px-2 pt-1.5 text-[11.5px] ${failed && !note ? 'text-[#B91C1C]' : 'text-[#047857]'}`}>{note || 'That did not save. Try again.'}</p>}
        </div>
      )}
    </span>
  );
}
