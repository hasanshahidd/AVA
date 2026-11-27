'use client';

/**
 * One floating context menu and one peek card for the whole app, positioned in viewport pixels and
 * portalled to <body> — so they are never clipped by a card and never scaled by a CSS `zoom` wrapper.
 *
 *   const { showMenu, showPeek, hidePeek } = useOverlays();
 *   showMenu(e.clientX, e.clientY, items)        showPeek(x, y, target, count?)
 */
import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from 'react';
import type { DrillTarget } from '@/lib/interactive/filters';
import { ContextMenu, type MenuItem } from './ContextMenu';
import { PeekCard } from './PeekCard';

type Api = {
  showMenu: (x: number, y: number, items: MenuItem[], label?: string) => void;
  showPeek: (x: number, y: number, target: DrillTarget, count?: number | null, hint?: string) => void;
  hidePeek: () => void;
  menuOpen: boolean;
};
const Ctx = createContext<Api | null>(null);

export function OverlayProvider({ children }: { children: ReactNode }) {
  const [menu, setMenu] = useState<{ x: number; y: number; items: MenuItem[]; label?: string } | null>(null);
  const [peek, setPeek] = useState<{ x: number; y: number; target: DrillTarget; count?: number | null; hint?: string } | null>(null);
  const showMenu = useCallback((x: number, y: number, items: MenuItem[], label?: string) => { setPeek(null); setMenu({ x, y, items, label }); }, []);
  const showPeek = useCallback((x: number, y: number, target: DrillTarget, count?: number | null, hint?: string) => setPeek({ x, y, target, count, hint }), []);
  const hidePeek = useCallback(() => setPeek(null), []);
  const closeMenu = useCallback(() => setMenu(null), []);
  const api = useMemo(() => ({ showMenu, showPeek, hidePeek, menuOpen: !!menu }), [showMenu, showPeek, hidePeek, menu]);
  return (
    <Ctx.Provider value={api}>
      {children}
      {menu && <ContextMenu {...menu} onClose={closeMenu} />}
      {peek && !menu && <PeekCard {...peek} />}
    </Ctx.Provider>
  );
}

export function useOverlays(): Api {
  const v = useContext(Ctx);
  if (!v) throw new Error('useOverlays must be used inside <InteractiveRoot> (mounted in the dashboard layout).');
  return v;
}
