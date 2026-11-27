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
import { exportEntityCsv } from '@/lib/interactive/csv';
import { useDrill } from '@/lib/interactive/drill';
import { getEntity, titleFor, type EntityKey } from '@/lib/interactive/entities';
import type { Filters } from '@/lib/interactive/filters';
import type { MenuItem } from './ContextMenu';
import { useDrillTarget } from './Drill';
import { useOverlays } from './overlays';

export function TileMenu({ entity: entityKey, filters, title, actions, scope, className = '' }: {
  entity: EntityKey; filters?: Filters; title?: string; actions?: MenuItem[]; scope?: 'page' | 'none'; className?: string;
}) {
  const entity = getEntity(entityKey);
  const drill = useDrill();
  const overlays = useOverlays();
  const target = useDrillTarget(entityKey, filters, scope);
  const btn = useRef<HTMLButtonElement>(null);
  const [focused, setFocused] = useState<HTMLElement | null>(null);

  useEffect(() => {
    if (!focused) return;
    focused.setAttribute('data-tile-focus', '');
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape' && !document.querySelector('[data-idash-menu],[data-drill-drawer]')) setFocused(null); };
    window.addEventListener('keydown', esc);
    return () => { focused.removeAttribute('data-tile-focus'); window.removeEventListener('keydown', esc); };
  }, [focused]);

  if (!entity?.implemented) return null;
  const name = title ?? titleFor(entity, target.filters);
  const open = () => {
    const r = btn.current!.getBoundingClientRect();
    overlays.showMenu(r.right - 208, r.bottom + 4, [
      { label: 'View as table', onSelect: () => drill.open({ ...target, title: name }) },
      { label: 'Export CSV', onSelect: () => { void exportEntityCsv(entity, target.filters, { name }); } },
      { label: focused ? 'Exit focus' : 'Focus', hint: focused ? 'Esc' : undefined, onSelect: () => setFocused(focused ? null : btn.current!.closest<HTMLElement>('[data-tile]')) },
      { label: 'Copy link', onSelect: () => { void navigator.clipboard?.writeText(drill.linkFor({ ...target, title: name })); } },
      ...(actions?.length ? [{ separator: true as const }, ...actions] : []),
    ], `${name} — tile menu`);
  };
  return (
    <>
      <button ref={btn} type="button" onClick={open} aria-haspopup="menu" aria-label={`${name}: tile menu`} title="View as table · Export CSV · Focus · Copy link" data-tile-menu
        className={`grid h-[24px] w-[24px] shrink-0 cursor-pointer place-items-center rounded-full border-0 bg-transparent text-[#64748B] hover:bg-[#F6F7FB] hover:text-[#0F172A] outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#005B96] ${className}`}>
        <MoreHorizontal size={15} aria-hidden />
      </button>
      {focused && createPortal(<div aria-hidden onClick={() => setFocused(null)} className="fixed inset-0 z-[65] bg-[rgba(15,23,42,.45)]" />, document.body)}
    </>
  );
}
