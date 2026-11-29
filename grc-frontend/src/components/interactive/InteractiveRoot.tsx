'use client';

/**
 * <InteractiveRoot> — mounted ONCE in the dashboard layout. Gives every page: the drill state
 * (useDrill), the page cross-filter (usePageFilters), the floating menu + peek (useOverlays), the Drill
 * Drawer itself and the kit's CSS. Pages never mount any of these themselves.
 *
 * Global keys handled here: Ctrl/⌘+K fires the `idash:global-search` window event (the global search
 * palette listens for it). `/` is handled by <SmartSearch>, Esc / Backspace / Alt+← by the drawer.
 */
import { useEffect, type ReactNode } from 'react';
import { DrillProvider } from '@/lib/interactive/drill';
import { NavBridge } from '@/lib/interactive/nav';   // importing it installs the history / scroll bookkeeping (docs/interactive/NAVIGATION.md)
import { PageFilterProvider } from '@/lib/interactive/pageFilters';
import { DrillDrawer } from './DrillDrawer';
import { ExportHost } from './ExportHost';
import { OverlayProvider } from './overlays';
import { DRILL_CSS } from './styles';

export const GLOBAL_SEARCH_EVENT = 'idash:global-search';

export function InteractiveRoot({ children }: { children: ReactNode }) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === 'k') {
        // only swallow the browser shortcut when something is listening
        if (window.dispatchEvent(new CustomEvent(GLOBAL_SEARCH_EVENT, { cancelable: true })) === false) e.preventDefault();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);
  return (
    <DrillProvider>
      <PageFilterProvider>
        <OverlayProvider>
          <style dangerouslySetInnerHTML={{ __html: DRILL_CSS }} />
          <NavBridge />
          {children}
          <DrillDrawer />
          <ExportHost />
        </OverlayProvider>
      </PageFilterProvider>
    </DrillProvider>
  );
}
