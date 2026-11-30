'use client';

/**
 * <DrawerTools> — "Download ▾" of the Drill Drawer. The drill-down exports as richly as the page:
 * the panel exactly as shown (PNG / clipboard), ALL rows behind it (CSV, Excel, PDF, print) with the
 * breadcrumb path, search and group-by written on the export, and the whole drill path as one pack.
 * It also tells <PageTools> what is open, so a page download includes the drill-down.
 */
import { useEffect, useRef, type RefObject } from 'react';
import { ChevronDown, ClipboardCopy, Download, FileDown, FileSpreadsheet, FileText, Image as ImageIcon, Layers, Printer } from 'lucide-react';
import { getEntity, titleFor } from '@/lib/interactive/entities';
import { dataFile, pagePdf, pathWorkbook, pdfFile, picture, printOut, type Source } from '@/lib/interactive/export/actions';
import type { DrillTarget } from '@/lib/interactive/filters';
import type { MenuItem } from './ContextMenu';
import { useOverlays } from './overlays';
import { setDrawerSource } from './PageTools';

const ic = (I: typeof FileDown) => <I size={13} aria-hidden />;

export function DrawerTools({ stack, title, pageName, q, matchOn, sort, group, groupLabel, panel, className = '' }: {
  stack: DrillTarget[]; title: string; pageName: string;
  q?: string; matchOn?: string[]; sort?: string; group?: string; groupLabel?: string;
  panel: RefObject<HTMLElement>; className?: string;
}) {
  const overlays = useOverlays();
  const btn = useRef<HTMLButtonElement>(null);
  const live = useRef<() => Source[]>(() => []);
  live.current = () => stack.map((t, i) => {
    const entity = getEntity(t.entity);
    const top = i === stack.length - 1;
    const names = stack.slice(0, i + 1).map((x) => x.title ?? titleFor(getEntity(x.entity), x.filters));
    return {
      title: top ? title : names[i], entity, filters: t.filters, path: [pageName, ...names],
      ...(top ? { query: { q: q || undefined, matchOn, sort: sort || undefined }, group: group || undefined, groupLabel: group ? groupLabel : undefined, el: panel.current } : {}),
    };
  });
  useEffect(() => {
    setDrawerSource(() => { const levels = live.current(); return { top: levels[levels.length - 1], levels }; });
    return () => setDrawerSource(null);
  }, []);

  const open = () => {
    const levels = live.current(), s = levels[levels.length - 1];
    const r = btn.current!.getBoundingClientRect();
    const items: MenuItem[] = [
      { label: 'Image of this panel (PNG)', icon: ic(ImageIcon), onSelect: () => { void picture('png', s); } },
      { label: 'Copy image', icon: ic(ClipboardCopy), hint: 'paste in slides', onSelect: () => { void picture('copy', s); } },
      { label: 'CSV', icon: ic(FileText), hint: 'all rows', onSelect: () => { void dataFile('csv', s); } },
      ...(s.group ? [{ label: `CSV of the groups (by ${s.groupLabel?.toLowerCase()})`, icon: ic(FileText), onSelect: () => { void dataFile('csv', s, { groups: true }); } } as MenuItem] : []),
      { label: 'Excel', icon: ic(FileSpreadsheet), hint: s.group ? 'rows + groups' : 'all rows', onSelect: () => { void dataFile('xlsx', s); } },
      { label: 'PDF', icon: ic(FileDown), hint: 'panel + all rows', onSelect: () => { void pdfFile(s, 'portrait'); } },
      { label: 'Print…', icon: ic(Printer), hint: 'panel + all rows', onSelect: () => { void printOut(s, 'portrait'); } },
      { separator: true },
      { label: 'Drill path as Excel pack', icon: ic(Layers), hint: `${levels.length} level${levels.length === 1 ? '' : 's'}`, onSelect: () => { void pathWorkbook(levels); } },
      { label: 'Drill path as PDF pack', icon: ic(Layers), hint: 'page + every level', onSelect: () => { void pagePdf({ levels }); } },
    ];
    overlays.showMenu(r.right - 268, r.bottom + 4, items, `${title} — download or print`);
  };

  return (
    <button ref={btn} type="button" onClick={open} aria-haspopup="menu" data-drawer-download title="Download or print this drill-down: image, CSV, Excel, PDF, the whole drill path" className={className}>
      <Download size={13} aria-hidden />Download<ChevronDown size={12} aria-hidden />
    </button>
  );
}
