'use client';

/**
 * <Drill> — makes any element that shows data a control. The whole interaction language in one wrapper:
 *
 *   click               open the Drill Drawer with the records behind it (push one level when inside the drawer)
 *   Ctrl/⌘/Shift+click  cross-filter the page by it (toggle)
 *   right-click, Shift+F10, "⋯"   context menu: Drill down · Filter page · Exclude · Open in register · Copy · Export
 *   hover ~400 ms       peek card (count, top records, mini breakdown)
 *   Enter / Space       drill          Tab reaches it, focus ring, aria-label with the count
 *
 *   <Drill entity="findings" filters={{ severity: 'critical' }} count={58} label="Critical" variant="row" as="li">…</Drill>
 *
 * `filters` is the DATUM (what this element adds). The drill target = the page cross-filters overridden
 * by the datum (`scope="none"` uses the datum alone). Emits data-drill="<entity>:<datum>" (keys sorted),
 * data-drill-target (full target) and data-drill-count. With a stub entity it renders plain content.
 */
import { createContext, createElement, useContext, useEffect, useMemo, useRef, type CSSProperties, type ReactNode } from 'react';
import { useRouter } from 'next/navigation';
import { clean, encodeTarget, merge, type DrillTarget, type Filters } from '@/lib/interactive/filters';
import { getEntity, multiKeysOf, titleFor, type EntityDef, type EntityKey } from '@/lib/interactive/entities';
import { exportEntityCsv } from '@/lib/interactive/csv';
import { useDrill } from '@/lib/interactive/drill';
import { currentPageEntity, usePageFilters } from '@/lib/interactive/pageFilters';
import { nfmt } from '@/lib/interactive/tokens';
import type { MenuItem } from './ContextMenu';
import { useOverlays } from './overlays';

export const PEEK_DELAY_MS = 400;
/** True for everything rendered inside the Drill Drawer: a click there goes one level deeper. */
export const InDrawer = createContext(false);

export type DrillProps = {
  entity: EntityKey;
  filters?: Filters;
  /** What Ctrl+click / "Filter page by this" adds to the page filter, when it differs from `filters`
   *  (a trend bar drills to "first detected that week, any state" but cross-filters by the week only). */
  pageDatum?: Filters;
  /** Drawer title. Default: the entity's wording of the target filters. */
  title?: string;
  /** The number this element shows — used in the tooltip/aria-label and the peek. 0 still drills (to an honest empty state). */
  count?: number | null;
  /** What the element is, for assistive tech and menus: "Critical", "8–30 days". */
  label?: string;
  variant?: 'row' | 'cell' | 'mark' | 'text' | 'none';
  as?: string;
  /** 'page' (default) merges the page cross-filters under the datum; 'none' uses the datum alone. */
  scope?: 'page' | 'none';
  /** Ctrl+click filter for a scope 'none' element whose records are another entity than the page filter's
   *  (a findings card on Risk Posture filters the page by its hosts). */
  pageFilter?: Filters;
  /** Extra context-menu items (module actions: Create ticket, Assign…), appended after a separator. */
  actions?: MenuItem[];
  /** Show a small "⋯" button on hover/focus that opens the context menu (for rows with room). */
  more?: boolean;
  peek?: boolean;
  disabled?: boolean;
  className?: string; style?: CSSProperties; children?: ReactNode;
  [attr: `data-${string}`]: string | undefined;
};

/** The default context-menu items for a datum — exported so custom controls can offer the same menu. */
export function useDrillMenu() {
  const drill = useDrill();
  const pf = usePageFilters();
  const router = useRouter();
  const inDrawer = useContext(InDrawer);
  return (entity: EntityDef, datum: Filters, target: DrillTarget, opts: { label?: string; count?: number | null; actions?: MenuItem[] } = {}): MenuItem[] => {
    const multi = multiKeysOf(entity);
    const keys = Object.keys(datum);
    const one = keys.length === 1 ? keys[0] : null;
    const facet = one ? entity.facets.find((f) => f.key === one) : undefined;
    const canExclude = !!facet && (facet.type === 'enum' || facet.type === 'bool') && !inDrawer;
    const selected = pf.selection(datum, multi) === 'selected';
    const items: MenuItem[] = [
      { label: inDrawer ? 'Drill deeper' : 'Drill down', hint: 'Click', onSelect: () => (inDrawer ? drill.push(target) : drill.open(target)) },
      ...(keys.length && !inDrawer ? [{ label: selected ? 'Remove from page filter' : 'Filter page by this', hint: 'Ctrl+click', checked: selected || undefined, onSelect: () => pf.toggle(datum, multi) } as MenuItem] : []),
      ...(canExclude ? [{ label: 'Exclude this', onSelect: () => pf.exclude(one!, datum[one!], facet!.type === 'bool') } as MenuItem] : []),
      { separator: true },
      { label: 'Open in register', onSelect: () => router.push(entity.toRegisterUrl(target.filters)) },
      { label: 'Copy value', onSelect: () => { void navigator.clipboard?.writeText(`${opts.label ?? titleFor(entity, target.filters)}${opts.count != null ? `: ${opts.count}` : ''}`); } },
      { label: 'Copy link', onSelect: () => { void navigator.clipboard?.writeText(drill.linkFor(target)); } },
      { label: 'Export these rows (CSV)', onSelect: () => { void exportEntityCsv(entity, target.filters, { name: target.title ?? titleFor(entity, target.filters) }); } },
    ];
    return opts.actions?.length ? [...items, { separator: true }, ...opts.actions] : items;
  };
}

export function Drill({ entity: entityKey, filters, pageDatum, title, count, label, variant = 'row', as = 'button', scope = 'page', pageFilter, actions, more, peek = true, disabled, className = '', style, children, ...rest }: DrillProps) {
  const entity = getEntity(entityKey);
  const drill = useDrill();
  const pf = usePageFilters();
  const overlays = useOverlays();
  const inDrawer = useContext(InDrawer);
  const buildMenu = useDrillMenu();
  const router = useRouter();
  const timer = useRef<number | null>(null);
  const el = useRef<HTMLElement | null>(null);

  const datum = useMemo(() => clean(filters), [filters]);
  const xf = useMemo(() => (pageDatum ? clean(pageDatum) : datum), [pageDatum, datum]);
  const pageScoped = scope === 'page' && !inDrawer;
  const target = useMemo<DrillTarget>(() => ({ entity: entityKey, filters: pageScoped ? merge(pf.filters, datum) : datum, ...(title ? { title } : {}) }),
    [entityKey, pageScoped, pf.filters, datum, title]);
  const stopPeek = () => { if (timer.current) window.clearTimeout(timer.current); timer.current = null; el.current?.removeAttribute('data-peek'); overlays.hidePeek(); };
  useEffect(() => () => { if (timer.current) window.clearTimeout(timer.current); }, []);

  if (!entity?.implemented || disabled) {
    // A number whose exact records cannot be named (its basis differs from the list) is still a control: it opens
    // the register of what it is about, and its tooltip says that the list is not filtered to this figure.
    const href = entity?.implemented && (as === 'button' || as === 'span') && !inDrawer ? entity.toRegisterUrl({}) : null;
    if (!href) return createElement(as === 'button' ? 'span' : as, { className, style, ...rest }, children);
    return createElement('a', {
      href, className: `idr ${className}`, style, 'data-variant': variant === 'row' ? 'text' : variant, 'data-drill-fallback': '',
      title: `${label ?? title ?? entity!.plural}: opens the ${entity!.plural} register. This figure is counted on a different basis, so the list is not filtered to it.`,
      onClick: (e: React.MouseEvent) => { e.stopPropagation(); if (e.ctrlKey || e.metaKey || e.shiftKey) return; e.preventDefault(); router.push(href); },
      ...rest,
    }, children);
  }

  const multi = multiKeysOf(entity);
  const sel = pageScoped ? pf.selection(xf, multi) : null;
  const what = label ?? title ?? titleFor(entity, target.filters);
  const openMenu = (x: number, y: number) => { stopPeek(); overlays.showMenu(x, y, buildMenu(entity, pageScoped ? xf : {}, target, { label: what, count, actions }), what); };
  const go = () => { stopPeek(); if (inDrawer) drill.push(target); else drill.open(target); };

  const props = {
    ref: el,
    className: `idr ${className}`, style,
    'data-variant': variant,
    'data-drill': encodeTarget({ entity: entityKey, filters: datum }),
    'data-drill-target': encodeTarget({ entity: entityKey, filters: target.filters }),
    'data-drill-count': count == null ? undefined : String(count),
    'data-selected': sel === 'selected' ? '' : undefined,
    'data-dimmed': sel === 'dimmed' ? '' : undefined,
    'aria-label': `${what}${count != null ? `: ${nfmt(count)} ${count === 1 ? entity.label : entity.plural}` : ''}. Press Enter to open the list.`,
    'aria-pressed': sel === 'selected' ? true : undefined,
    // says what a click opens (owner, 30 Nov: "I can't tell what is clickable")
    title: `Open ${count != null ? `the ${nfmt(count)} ` : ''}${what.replace(/^./, (c) => c.toLowerCase())}`,
    'aria-haspopup': 'dialog',
    'aria-keyshortcuts': 'Enter Shift+F10',
    ...(as === 'button' ? { type: 'button' } : { role: 'button', tabIndex: 0 }),
    onClick: (e: React.MouseEvent) => {
      if ((e.target as HTMLElement).closest('[data-idr-more]')) return;
      e.preventDefault(); e.stopPropagation();
      if ((e.ctrlKey || e.metaKey || e.shiftKey) && pageScoped && Object.keys(xf).length) { stopPeek(); pf.toggle(xf, multi); }
      else if ((e.ctrlKey || e.metaKey || e.shiftKey) && pageFilter && Object.keys(pageFilter).length) { stopPeek(); pf.toggle(clean(pageFilter)); }
      else if ((e.ctrlKey || e.metaKey || e.shiftKey) && !pageScoped && currentPageEntity() === entityKey && Object.keys(datum).length) { stopPeek(); pf.toggle(datum, multi); }
      else go();
    },
    onContextMenu: (e: React.MouseEvent) => {
      e.preventDefault(); e.stopPropagation();
      // keyboard-invoked (Shift+F10 / Menu key) arrives with no pointer position: anchor to the element
      const r = (e.currentTarget as HTMLElement).getBoundingClientRect();
      const kb = e.clientX === 0 && e.clientY === 0;
      openMenu(kb ? r.left + 12 : e.clientX, kb ? r.bottom : e.clientY);
    },
    onKeyDown: (e: React.KeyboardEvent) => {
      if (e.target !== e.currentTarget) return;
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); if ((e.ctrlKey || e.metaKey || e.shiftKey) && pageScoped) pf.toggle(xf, multi); else go(); }
    },
    onMouseEnter: peek ? (e: React.MouseEvent) => {
      const { clientX, clientY } = e;
      if (timer.current) window.clearTimeout(timer.current);
      timer.current = window.setTimeout(() => { el.current?.setAttribute('data-peek', ''); overlays.showPeek(clientX, clientY, target, count); }, PEEK_DELAY_MS);
    } : undefined,
    onMouseLeave: peek ? stopPeek : undefined,
    onMouseDown: peek ? stopPeek : undefined,
    ...rest,
  };

  return createElement(as, props as Record<string, unknown>, children, more ? (
    <span key="more" data-idr-more role="button" tabIndex={-1} aria-label={`More actions for ${what}`} title="More actions"
      className="idr-more ml-1 inline-grid h-[18px] w-[18px] shrink-0 cursor-pointer place-items-center rounded text-[13px] leading-none text-[#64748B] hover:bg-[#E2E8F0] hover:text-[#0F172A]"
      onClick={(e) => { e.preventDefault(); e.stopPropagation(); const r = e.currentTarget.getBoundingClientRect(); openMenu(r.left, r.bottom + 4); }}>⋯</span>
  ) : null);
}

/** For custom elements that cannot be wrapped: the same target a <Drill> would build. */
export function useDrillTarget(entity: EntityKey, filters?: Filters, scope: 'page' | 'none' = 'page'): DrillTarget {
  const pf = usePageFilters();
  const key = JSON.stringify(clean(filters));
  return useMemo(() => ({ entity, filters: scope === 'page' ? merge(pf.filters, clean(JSON.parse(key))) : clean(JSON.parse(key)) }), [entity, key, scope, pf.filters]);
}
