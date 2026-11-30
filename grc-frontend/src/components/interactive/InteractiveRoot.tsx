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
  // Truncated text is always readable on hover (V4 F32): every ellipsis-clipped label without a title gets its
  // full text as one. Scans only the elements styled to truncate, throttled after DOM changes.
  useEffect(() => {
    let t = 0;
    const scan = () => {
      t = 0;
      document.querySelectorAll<HTMLElement>('.truncate,.text-ellipsis,[style*="text-overflow"],[style*="ellipsis"]').forEach((el) => {
        if (el.closest('[title]') || el.scrollWidth <= el.clientWidth + 1) return;
        const text = (el.textContent ?? '').replace(/\s+/g, ' ').trim();
        if (text) el.title = text;
      });
    };
    const kick = () => { if (!t) t = window.setTimeout(scan, 400); };
    const mo = new MutationObserver(kick);
    mo.observe(document.body, { childList: true, subtree: true, characterData: true });
    window.addEventListener('resize', kick);
    kick();
    return () => { mo.disconnect(); window.removeEventListener('resize', kick); if (t) window.clearTimeout(t); };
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
