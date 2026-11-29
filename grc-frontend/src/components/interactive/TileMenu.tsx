'use client';

/**
 * <TileMenu> — the "⋯" button of a tile: View as table · Export CSV · Focus · Copy link (+ your own items).
 *
 *   <TileMenu entity="findings" filters={{}} title="Findings by severity" />
 *
 * The target is the tile's whole record set: `filters` merged over the page cross-filters.
 * Focus expands the nearest ancestor carrying `data-tile` (the dashboard <Card> does) to the full
 * window; Esc or the same menu item restores it. Works inside CSS-zoomed pages.
 */
import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { MoreHorizontal } from 'lucide-react';
import { useDrill } from '@/lib/interactive/drill';
import { getEntity, titleFor, type EntityKey } from '@/lib/interactive/entities';
import type { Filters } from '@/lib/interactive/filters';
import type { MenuItem } from './ContextMenu';
import { useDrillTarget } from './Drill';
import { useOverlays } from './overlays';
import { useTileTools } from './tileTools';

/** Dispatched on a tile's "⋯" button with `detail: { x, y }` to open its menu at that point (right-click on the tile). */
export const TILE_MENU_EVENT = 'idash:tile-menu';

export function TileMenu({ entity: entityKey, filters, title, actions, scope, className = '' }: {
  /** Omit for a tile with no record list behind it: it still gets image, print, PDF, customize. */
  entity?: EntityKey; filters?: Filters; title?: string; actions?: MenuItem[]; scope?: 'page' | 'none'; className?: string;
}) {
  const entity = entityKey ? getEntity(entityKey) : undefined;
  const drill = useDrill();
  const overlays = useOverlays();
  const target = useDrillTarget(entityKey ?? 'findings', filters, scope);
  const btn = useRef<HTMLButtonElement>(null);
  const [focused, setFocused] = useState<HTMLElement | null>(null);
  const has = !!entity?.implemented;
  // Download (image, CSV, Excel, PDF) · Copy image · Print · Customize · Reset · Hide — docs/interactive/KIT.md §10
  const tools = useTileTools(btn, { title, entity: has ? entity : undefined, filters: has ? target.filters : {} });

  useEffect(() => {
    if (!focused) return;
    focused.setAttribute('data-tile-focus', '');
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape' && !document.querySelector('[data-idash-menu],[data-drill-drawer]')) setFocused(null); };
    window.addEventListener('keydown', esc);
    return () => { focused.removeAttribute('data-tile-focus'); window.removeEventListener('keydown', esc); };
  }, [focused]);

  const name = title ?? (has ? titleFor(entity, target.filters) : 'Tile');
  // `at` = the pointer position of a right-click on the tile (AutoTiles sends it); without it the menu hangs from the "⋯"
  const open = (at?: { x: number; y: number }) => {
    const r = btn.current!.getBoundingClientRect();
    overlays.showMenu(at ? at.x : r.right - 208, at ? at.y : r.bottom + 4, [
      ...(has ? [{ label: 'View as table', onSelect: () => drill.open({ ...target, title: name }) }] : []),
      { label: focused ? 'Exit focus' : 'Focus', hint: focused ? 'Esc' : undefined, onSelect: () => setFocused(focused ? null : btn.current!.closest<HTMLElement>('[data-tile]')) },
      ...(has ? [{ label: 'Copy link', onSelect: () => { void navigator.clipboard?.writeText(drill.linkFor({ ...target, title: name })); } }] : []),
      { separator: true as const },
      ...tools.items,
      ...(actions?.length ? [{ separator: true as const }, ...actions] : []),
    ], `${name} — tile menu`);
  };
  // right-click anywhere on the tile opens this same menu at the pointer (the event is dispatched by AutoTiles)
  const openRef = useRef(open);
  openRef.current = open;
  useEffect(() => {
    const b = btn.current;
    if (!b) return;
    const on = (e: Event) => openRef.current((e as CustomEvent<{ x: number; y: number }>).detail);
    b.addEventListener(TILE_MENU_EVENT, on);
    return () => b.removeEventListener(TILE_MENU_EVENT, on);
  }, []);
  return (
    <>
      <button ref={btn} type="button" onClick={(e) => { e.stopPropagation(); open(); }} aria-haspopup="menu" aria-label={`${name}: tile menu`} title="View as table · Focus · Download · Print · Customize" data-tile-menu data-custom={tools.isCustom ? '' : undefined}
        className={`relative grid h-[24px] w-[24px] shrink-0 cursor-pointer place-items-center rounded-full border-0 bg-transparent text-[#64748B] hover:bg-[#F6F7FB] hover:text-[#0F172A] outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#005B96] ${className}`}>
        <MoreHorizontal size={15} aria-hidden />
      </button>
      {focused && createPortal(<div aria-hidden onClick={() => setFocused(null)} className="fixed inset-0 z-[65] bg-[rgba(15,23,42,.45)]" />, document.body)}
    </>
  );
}
