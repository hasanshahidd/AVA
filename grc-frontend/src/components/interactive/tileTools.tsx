'use client';

/**
 * What the kit adds to every tile's "⋯" menu: Download (image, CSV, Excel, PDF), Copy image, Print,
 * Customize, Reset, Hide. <TileMenu> calls useTileTools; a page never builds these itself.
 * The tile's Source (entity + filters + title) is also registered here, so the page-level
 * "all tiles as one workbook" and "PDF with all rows" know what each tile stands for.
 */
import { useLayoutEffect, useRef, useState, type RefObject } from 'react';
import { ClipboardCopy, EyeOff, FileDown, FileSpreadsheet, FileText, Image as ImageIcon, Printer, RotateCcw, SlidersHorizontal } from 'lucide-react';
import type { EntityDef } from '@/lib/interactive/entities/types';
import type { Filters } from '@/lib/interactive/filters';
import { dataFile, pdfFile, picture, printOut, type Source } from '@/lib/interactive/export/actions';
import { ensureTileId, resetTile, tileIsCustom, tileTitle, uiStore, useCustom } from '@/lib/interactive/export/custom';
import type { MenuItem } from './ContextMenu';

const sources = new WeakMap<HTMLElement, () => Source>();
/** The registered Source of a tile element (undefined = a tile without a record list). */
export const sourceOfTile = (el: HTMLElement): Source | undefined => sources.get(el)?.();

const ic = (I: typeof FileDown) => <I size={13} aria-hidden />;

export function useTileTools(anchor: RefObject<HTMLElement>, o: { title?: string; entity?: EntityDef; filters: Filters }) {
  const { custom, update } = useCustom();
  const [tile, setTile] = useState<{ el: HTMLElement; id: string } | null>(null);
  const live = useRef(o);
  live.current = o;

  useLayoutEffect(() => {
    const el = anchor.current?.closest<HTMLElement>('[data-tile]');
    if (!el) return;
    setTile({ el, id: ensureTileId(el) });
    sources.set(el, () => ({ title: live.current.title ?? tileTitle(el), entity: live.current.entity, filters: live.current.filters, el }));
    return () => { sources.delete(el); };
  }, [anchor]);

  const source = (): Source => {
    const el = tile?.el ?? anchor.current?.closest<HTMLElement>('[data-tile]') ?? null;
    const shown = el?.querySelector<HTMLElement>('[data-title-orig]')?.textContent?.trim();   // a renamed tile exports under its new name
    return { title: shown || o.title || (el ? tileTitle(el) : 'Tile'), entity: o.entity, filters: o.filters, el };
  };
  const isCustom = !!tile && tileIsCustom(custom, tile.id);
  const items: MenuItem[] = [
    { label: 'Download image (PNG)', icon: ic(ImageIcon), onSelect: () => { void picture('png', source()); } },
    { label: 'Copy image', icon: ic(ClipboardCopy), hint: 'paste in slides', onSelect: () => { void picture('copy', source()); } },
    { label: 'Download CSV', icon: ic(FileText), hint: o.entity ? 'all rows' : 'as shown', onSelect: () => { void dataFile('csv', source()); } },
    { label: 'Download Excel', icon: ic(FileSpreadsheet), hint: o.entity ? 'all rows' : 'as shown', onSelect: () => { void dataFile('xlsx', source()); } },
    { label: 'Download PDF', icon: ic(FileDown), onSelect: () => { void pdfFile(source(), 'landscape'); } },
    { label: 'Print…', icon: ic(Printer), onSelect: () => { void printOut(source(), 'landscape'); } },
    { separator: true },
    { label: 'Customize…', icon: ic(SlidersHorizontal), onSelect: () => { if (!tile) return; const r = anchor.current!.getBoundingClientRect(); uiStore.set({ panel: { tileId: tile.id, x: r.right, y: r.bottom + 6 } }); } },
    ...(isCustom ? [{ label: 'Reset this tile', icon: ic(RotateCcw), onSelect: () => { if (tile) update((c) => resetTile(c, tile.id)); } } as MenuItem] : []),
    { label: 'Hide tile', icon: ic(EyeOff), hint: 'Customize layout', onSelect: () => { if (tile) update((c) => ({ ...c, hidden: [...(c.hidden ?? []).filter((h) => h !== tile.id), tile.id] })); } },
  ];
  return { items, isCustom };
}
