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
import { Bookmark, ChevronDown, Download, LayoutDashboard, Link2, Plus, RotateCcw } from 'lucide-react';
import { savedViewsApi, type SavedView } from '@/lib/interactive/api';
import { pagePdf, pagePicture, pagePrint, pageWorkbook, type Source } from '@/lib/interactive/export/actions';
import { customStore, tidy, uiStore, useCustom, useTiles, useUi, type Custom } from '@/lib/interactive/export/custom';
import { runJob } from '@/lib/interactive/export/jobs';
import { qs, writeNs, type Filters } from '@/lib/interactive/filters';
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

/** v2 = the layout + the whole query string (filters, search, tab); v1 (older views) = the layout + the page filter only. */
type Payload = { v: 1 | 2; custom: Custom; pf?: Filters; query?: string };
const TRANSIENT = (k: string) => k === 'view' || k === 'drill' || k.startsWith('d.');   // the open view and an open drawer are not part of a view
function currentQuery(): string {
  const u = new URLSearchParams(window.location.search);
  Array.from(u.keys()).filter(TRANSIENT).forEach((k) => u.delete(k));
  u.sort();
  return u.toString();
}
const current = (custom: Custom): Payload => ({ v: 2, custom: tidy(custom), query: currentQuery() });
/** The query without any filter or search: only the page's own place (tab, pane). */
function structural(u: URLSearchParams): URLSearchParams {
  Array.from(u.keys()).filter((k) => k.includes('.') || TRANSIENT(k)).forEach((k) => u.delete(k));
  return u;
}
/** Key-order-proof comparison (the server stores JSON with its own key order). */
const stable = (o: unknown) => JSON.stringify(o, (_k, v) => (v && typeof v === 'object' && !Array.isArray(v) ? Object.fromEntries(Object.entries(v).sort(([a], [b]) => a.localeCompare(b))) : v));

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
          title="Edit the layout: move tiles, change their size, hide or show them. Done keeps it, Cancel discards it.">
          <LayoutDashboard size={13} aria-hidden style={{ color: '#005B96' }} />{ui.editing ? 'Done' : 'Customize'}
          {!ui.editing && hidden > 0 && <span className="rounded-full bg-[#EFF5FA] px-1.5 text-[10.5px] font-semibold text-[#005B96]" title={`${hidden} hidden`}>{hidden} hidden</span>}
        </button>
      )}
      {tiles.length > 0 && <Views key={path} path={path} custom={custom} />}
    </>
  );
}

/**
 * Views — one menu: "Save current view as…" (filters, search, layout, tile settings under a name), the saved
 * views (Open · Rename · Delete · Set as my default), "Copy link to this view", "Back to default view".
 * The open view is named in the header ("View: …") and kept in the URL (?view=<id>). Stored through /ui/saved-views.
 */
function Views({ path, custom }: { path: string; custom: Custom }) {
  const scope = `custom:${path}`.slice(0, 120);
  const qc = useQueryClient();
  const sp = useSearchParams();
  const viewId = Number(sp?.get('view')) || null;
  const [open, setOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [name, setName] = useState('');
  const [renaming, setRenaming] = useState<{ id: number; name: string } | null>(null);
  const [deleting, setDeleting] = useState<number | null>(null);
  const [note, setNote] = useState('');
  const box = useRef<HTMLSpanElement>(null);
  const applied = useRef(false);
  const local = customStore.has(path);
  // needed up front for a ?view= link (and its name in the header) or a saved default on a browser with no working copy
  const views = useQuery({ queryKey: ['idash', 'saved-views', scope], queryFn: () => savedViewsApi.list(scope), enabled: open || !!viewId || !local, staleTime: 30_000, retry: 1 });
  const done = () => qc.invalidateQueries({ queryKey: ['idash', 'saved-views', scope] });
  const mine = (views.data ?? []).find((v) => v.is_mine && v.name === DEFAULT_NAME);
  const listed = (views.data ?? []).filter((v) => v.name !== DEFAULT_NAME);
  const active = viewId ? listed.find((v) => v.id === viewId) : undefined;

  const apply = useCallback((v: SavedView | null, id: number | null = v && v.name !== DEFAULT_NAME ? v.id : null) => {
    const p = (v?.payload ?? {}) as Partial<Payload>;
    customStore.set(path, tidy(p.custom ?? {}));
    const u = p.v === 2 ? new URLSearchParams(p.query ?? '') : structural(new URLSearchParams(window.location.search));
    if (p.v !== 2) writeNs(u, 'pf', p.pf ?? {});
    if (id) u.set('view', String(id));
    try { if (id) sessionStorage.setItem(`idash.view:${path}`, String(id)); else sessionStorage.removeItem(`idash.view:${path}`); } catch { /* private mode */ }
    window.history.pushState(null, '', `${window.location.pathname}${qs(u)}`);
  }, [path]);

  useEffect(() => {
    if (applied.current || !views.data) return;
    applied.current = true;
    let seen = '';
    try { seen = sessionStorage.getItem(`idash.view:${path}`) ?? ''; } catch { /* private mode */ }
    const linked = viewId ? views.data.find((v) => v.id === viewId) : undefined;
    if (linked && seen !== String(linked.id)) apply(linked);       // a link opens the view once; a reload keeps what you changed since
    else if (viewId && !linked) setNote('That view is no longer available');
    else if (!viewId && !local && mine) apply(mine);
  }, [views.data, viewId, local, mine, apply, path]);

  const save = useMutation({
    mutationFn: () => savedViewsApi.create({ scope, name: name.trim(), payload: current(custom) as unknown as Record<string, unknown>, is_shared: false }),
    onSuccess: (v) => { setName(''); setSaving(false); setNote(`Saved “${v.name}”`); updateUrl((u) => u.set('view', String(v.id)), 'replace'); try { sessionStorage.setItem(`idash.view:${path}`, String(v.id)); } catch { /* private mode */ } done(); },
  });
  const rename = useMutation({ mutationFn: (r: { id: number; name: string }) => savedViewsApi.update(r.id, { name: r.name }), onSuccess: () => { setRenaming(null); setNote('Renamed'); done(); } });
  const remove = useMutation({
    mutationFn: (id: number) => savedViewsApi.remove(id),
    onSuccess: (_d, id) => { setDeleting(null); setNote('View deleted'); if (id === viewId) updateUrl((u) => u.delete('view'), 'replace'); done(); },
  });
  const makeDefault = useMutation({
    mutationFn: async (payload: Payload) => {
      if (mine) await savedViewsApi.update(mine.id, { payload: payload as unknown as Record<string, unknown> });
      else await savedViewsApi.create({ scope, name: DEFAULT_NAME, payload: payload as unknown as Record<string, unknown>, is_shared: false });
    },
    onSuccess: () => { setNote('Set as your default for this page'); done(); },
  });
  const copyLink = () => runJob('Copy link to this view', async () => {
    const u = new URL(window.location.href);
    if (active) { u.search = ''; u.searchParams.set('view', String(active.id)); }
    await navigator.clipboard.writeText(u.toString());     // first, while the click still allows it
    if (active?.is_mine && !active.is_shared) { await savedViewsApi.update(active.id, { is_shared: true }); void done(); }   // a link only opens for colleagues if the view is shared
    return active ? `Link to “${active.name}” copied: it opens this view for anyone in your organisation`
      : 'Link copied: it carries the filters and search. Save the view to include the layout.';
  });
  const backToDefault = () => {
    if (mine) { apply(mine, null); setNote('Back to your default view'); return; }
    customStore.set(path, {});
    const u = structural(new URLSearchParams(window.location.search));
    try { sessionStorage.removeItem(`idash.view:${path}`); } catch { /* private mode */ }
    window.history.pushState(null, '', `${window.location.pathname}${qs(u)}`);
    setNote('Back to the default view');
  };
  const failed = save.isError || remove.isError || rename.isError || makeDefault.isError;
  const changed = !!active && (active.payload as Partial<Payload>).v === 2 && stable(current(custom)) !== stable(active.payload);

  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false); };
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') { e.stopPropagation(); setOpen(false); } };
    window.addEventListener('mousedown', away, true);
    window.addEventListener('keydown', esc, true);
    return () => { window.removeEventListener('mousedown', away, true); window.removeEventListener('keydown', esc, true); };
  }, [open]);
  useEffect(() => { if (!note) return; const t = window.setTimeout(() => setNote(''), 4000); return () => window.clearTimeout(t); }, [note]);

  const line = 'flex w-full cursor-pointer items-center gap-2 rounded-[7px] border-0 bg-transparent px-2 py-[7px] text-left text-[12px] font-medium text-[#0F172A] hover:bg-[#F2F6FA] disabled:cursor-default disabled:text-[#94A3B8] disabled:hover:bg-transparent';
  const act = 'cursor-pointer rounded border-0 bg-transparent px-1 py-0 text-[11.5px] font-medium text-[#005B96] hover:underline outline-none focus-visible:underline';
  const field = 'h-[28px] min-w-0 flex-1 rounded-[7px] border border-[#E2E5EC] px-2 text-[12px] outline-none focus:border-[#005B96]';
  const ok = 'h-[28px] cursor-pointer rounded-[7px] border-0 bg-[#005B96] px-3 text-[12px] font-semibold text-white hover:bg-[#014A81] disabled:cursor-default disabled:opacity-50';
  return (
    <span ref={box} className="relative inline-flex items-center gap-1.5" data-page-views>
      {active && (
        <span className="hidden max-w-[220px] items-center gap-1 truncate rounded-full border border-[#C9DCEA] bg-[#EFF5FA] px-2.5 py-[3px] text-[11.5px] font-medium text-[#014A81] lg:inline-flex" data-active-view={active.name}
          title={changed ? 'You changed this view since you opened it; save it again to keep the changes' : `You are looking at the saved view “${active.name}”`}>
          <span className="truncate">View: {active.name}</span>{changed && <span className="text-[#64748B]">· changed</span>}
        </span>
      )}
      <button type="button" className={btn} onClick={() => setOpen((o) => !o)} aria-haspopup="dialog" aria-expanded={open} title="Save this page as a named view (filters, search, layout), open a saved one, or go back to the default">
        <Bookmark size={13} aria-hidden style={{ color: '#005B96' }} />Views<ChevronDown size={12} aria-hidden />
      </button>
      {open && (
        <div role="dialog" aria-label="Views of this page" className="absolute right-0 top-[calc(100%+6px)] z-[80] w-[340px] rounded-[12px] border border-[#E2E5EC] bg-white p-1.5 text-[12px] font-normal text-[#0F172A] shadow-[0_14px_36px_-10px_rgba(15,23,42,.30)]" style={{ fontFamily: FONT }}>
          {saving ? (
            <form className="flex gap-1.5 px-1 py-1" onSubmit={(e) => { e.preventDefault(); if (name.trim() && name.trim() !== DEFAULT_NAME) save.mutate(); }}>
              <input autoFocus value={name} onChange={(e) => setName(e.target.value)} maxLength={120} placeholder="Name, e.g. Critical on internet hosts" aria-label="View name" data-view-name className={field} />
              <button type="submit" disabled={!name.trim() || save.isPending} className={ok}>Save</button>
              <button type="button" className={act} onClick={() => { setSaving(false); setName(''); }}>Cancel</button>
            </form>
          ) : (
            <button type="button" className={line} onClick={() => setSaving(true)} data-view-save title="Saves the filters, the search, the layout and the tile settings you see now under a name">
              <Plus size={14} aria-hidden className="text-[#005B96]" />Save current view as…
            </button>
          )}
          <p className="m-0 px-2 pb-0.5 pt-2 text-[10.5px] font-semibold uppercase tracking-[.05em] text-[#64748B]">Your saved views</p>
          <div className="max-h-[260px] overflow-y-auto">
            {views.isLoading ? <p className="m-0 px-2 py-2 text-[#64748B]">Loading…</p>
              : views.isError ? <p className="m-0 px-2 py-2 text-[#B45309]">Could not load saved views. <button type="button" className={act} onClick={() => views.refetch()}>Retry</button></p>
              : !listed.length ? <p className="m-0 px-2 py-2 text-[#64748B]">None yet. Set the filters and layout you want, then “Save current view as…”.</p>
              : listed.map((v) => (
                <div key={v.id} className={`rounded-[7px] px-2 py-[5px] ${v.id === viewId ? 'bg-[#EFF5FA]' : 'hover:bg-[#F6F8FB]'}`} data-saved-view={v.name}>
                  {renaming?.id === v.id ? (
                    <form className="flex gap-1.5" onSubmit={(e) => { e.preventDefault(); if (renaming.name.trim() && renaming.name.trim() !== DEFAULT_NAME) rename.mutate({ id: v.id, name: renaming.name.trim() }); }}>
                      <input autoFocus value={renaming.name} onChange={(e) => setRenaming({ id: v.id, name: e.target.value })} maxLength={120} aria-label="New name" className={field} />
                      <button type="submit" disabled={!renaming.name.trim() || rename.isPending} className={ok}>Rename</button>
                      <button type="button" className={act} onClick={() => setRenaming(null)}>Cancel</button>
                    </form>
                  ) : (
                    <>
                      <span className="flex items-center gap-1.5">
                        <span className="min-w-0 flex-1 truncate font-medium">{v.name}</span>
                        {v.id === viewId && <span className="shrink-0 text-[10.5px] font-semibold text-[#005B96]">open now</span>}
                        {mine && stable(mine.payload) === stable(v.payload) && <span className="shrink-0 text-[10.5px] font-semibold text-[#B45309]" title="Opens when you come to this page">my default</span>}
                        {!v.is_mine && <span className="shrink-0 text-[10.5px] text-[#94A3B8]">shared</span>}
                      </span>
                      {deleting === v.id ? (
                        <span className="flex items-center gap-1.5 pt-0.5 text-[11.5px] text-[#B91C1C]">Delete “{v.name}” for good?
                          <button type="button" className={`${act} !text-[#B91C1C]`} onClick={() => remove.mutate(v.id)} data-view-delete-yes>Delete</button>
                          <button type="button" className={act} onClick={() => setDeleting(null)}>Keep</button>
                        </span>
                      ) : (
                        <span className="flex flex-wrap items-center gap-x-2 pt-0.5">
                          <button type="button" className={act} onClick={() => { apply(v); setNote(`Opened “${v.name}”`); }} title="Show the page exactly as saved in this view" data-view-open>Open</button>
                          {v.is_mine && <button type="button" className={act} onClick={() => setRenaming({ id: v.id, name: v.name })} data-view-rename>Rename</button>}
                          {v.is_mine && <button type="button" className={act} onClick={() => setDeleting(v.id)} data-view-delete>Delete</button>}
                          <button type="button" className={act} onClick={() => makeDefault.mutate(v.payload as unknown as Payload)} title="Open this view whenever you come to this page" data-view-default>Set as my default</button>
                        </span>
                      )}
                    </>
                  )}
                </div>
              ))}
          </div>
          <div className="mt-1 flex flex-col border-t border-[#F1F3F7] pt-1">
            <button type="button" className={line} onClick={() => { void copyLink(); }} data-view-link title={active ? 'Copies a link that opens this saved view (it is shared with your organisation)' : 'Copies a link with the filters and search you see now'}>
              <Link2 size={14} aria-hidden className="text-[#005B96]" />Copy link to this view
            </button>
            <button type="button" className={line} onClick={backToDefault} data-view-reset title={mine ? 'Your default view for this page' : 'No filters, no search, the standard layout'}>
              <RotateCcw size={14} aria-hidden className="text-[#005B96]" />Back to default view
            </button>
          </div>
          {(note || failed) && <p role="status" className={`m-0 px-2 pb-1 pt-1 text-[11.5px] ${failed && !note ? 'text-[#B91C1C]' : 'text-[#047857]'}`}>{note || 'That did not save. Try again.'}</p>}
        </div>
      )}
    </span>
  );
}
