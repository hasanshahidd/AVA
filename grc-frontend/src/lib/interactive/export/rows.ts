/**
 * The data behind a tile or a drill-down, as plain tables for CSV / Excel / print.
 *   fetchAllRows   every matching row (paged through entity.fetch — never only the rows on screen)
 *   recordsTable   rows -> DataTable with the header block (filters, generated at, total)
 *   shownOnTile    what the tile itself displays (its table, or its label/count pairs)
 */
import { chipsFor } from '../entities/describe';
import type { EntityDef, GroupCount } from '../entities/types';
import type { Filters } from '../filters';
import { stampText, type Cell, type DataTable } from './files';
import type { JobCtl } from './jobs';

export const ROW_CAP = 100_000;
const CHUNK = 500;

export type RowQuery = { q?: string; matchOn?: string[]; sort?: string };

export async function fetchAllRows(entity: EntityDef, filters: Filters, o: RowQuery = {}, ctl?: JobCtl): Promise<{ rows: unknown[]; total: number }> {
  const all: unknown[] = [];
  let total = Infinity;
  while (all.length < Math.min(total, ROW_CAP)) {
    ctl?.check();
    const page = await entity.fetch(filters, { skip: all.length, limit: CHUNK, sort: o.sort ?? entity.defaultSort, q: o.q, matchOn: o.matchOn });
    total = page.total;
    if (!page.rows.length) break;
    all.push(...page.rows);
    ctl?.progress(all.length, Math.min(total, ROW_CAP), `${all.length.toLocaleString()} of ${total.toLocaleString()} rows`);
  }
  return { rows: all, total: Number.isFinite(total) ? total : all.length };
}

export const filtersText = (entity: EntityDef | undefined, filters: Filters) => chipsFor(entity, filters).map((c) => c.text).join(' · ') || 'None';

export type Ctx = { tenant?: string; page?: string; path?: string[]; q?: string; extra?: [string, string][] };
/** The header block every data file starts with. */
export function metaBlock(entity: EntityDef | undefined, filters: Filters, total: string, ctx: Ctx = {}): [string, string][] {
  return [
    ...(ctx.page ? [['Page', ctx.page] as [string, string]] : []),
    ...(ctx.path?.length ? [['Drill path', ctx.path.join('  >  ')] as [string, string]] : []),
    ['Filters', filtersText(entity, filters)],
    ...(ctx.q ? [['Search', ctx.q] as [string, string]] : []),
    ...(ctx.extra ?? []),
    ['Total', total],
    ['Generated', `${stampText()}${ctx.tenant ? ` · ${ctx.tenant}` : ''} · CAIVA`],
  ];
}

export function recordsTable(entity: EntityDef, rows: unknown[], total: number, title: string, filters: Filters, ctx: Ctx = {}): DataTable {
  const shown = rows.length < total ? ` (first ${rows.length.toLocaleString()} exported)` : '';
  return {
    title,
    meta: metaBlock(entity, filters, `${total.toLocaleString()} ${total === 1 ? entity.label : entity.plural}${shown}`, ctx),
    headers: entity.columns.map((c) => c.label),
    rows: rows.map((r) => entity.columns.map((c) => c.text(r))),
  };
}

export function groupsTable(entity: EntityDef, groups: GroupCount[], by: string, title: string, filters: Filters, ctx: Ctx = {}): DataTable {
  const sum = groups.reduce((s, g) => s + g.count, 0);
  return {
    title,
    meta: metaBlock(entity, filters, `${groups.length.toLocaleString()} groups · ${sum.toLocaleString()} ${entity.plural}`, { ...ctx, extra: [...(ctx.extra ?? []).filter(([k]) => k !== 'Grouped by'), ['Grouped by', by]] }),
    headers: [by, entity.plural.charAt(0).toUpperCase() + entity.plural.slice(1), 'Share'],
    rows: groups.map((g) => [g.label, g.count, sum ? `${((g.count / sum) * 100).toFixed(1)}%` : '']),
  };
}

const text = (el: Element) => ((el as HTMLElement).innerText ?? el.textContent ?? '').replace(/\s+/g, ' ').trim();

/** What a tile displays, read from the screen: its table if it has one, else its label / value pairs. */
export function shownOnTile(tile: HTMLElement, title: string, ctx: Ctx = {}): DataTable {
  const meta: [string, string][] = [
    ...(ctx.page ? [['Page', ctx.page] as [string, string]] : []),
    ...(ctx.extra ?? []),
    ['Generated', `${stampText()}${ctx.tenant ? ` · ${ctx.tenant}` : ''} · CAIVA`],
  ];
  const table = Array.from(tile.querySelectorAll('table')).find((t) => t.rows.length > 1);
  if (table) {
    const all = Array.from(table.rows).map((r) => Array.from(r.cells).map((c) => text(c) as Cell));
    const head = table.tHead?.rows.length ? all.shift()! : all[0].map((_, i) => `Column ${i + 1}`);
    return { title, meta, headers: head.map((h, i) => String(h || (i === 0 ? 'Item' : `Column ${i + 1}`))), rows: all.filter((r) => r.some((c) => c !== '')) };
  }
  const seen = new Set<string>();
  const pairs: Cell[][] = [];
  tile.querySelectorAll<HTMLElement>('[data-drill][data-drill-count]').forEach((d) => {
    const key = d.getAttribute('data-drill')!;
    if (seen.has(key)) return;   // a bar segment and its legend row are the same datum
    seen.add(key);
    pairs.push([(d.getAttribute('aria-label') ?? text(d)).replace(/[:.] .*$/, '').replace(/\. Press Enter.*$/, ''), d.getAttribute('data-drill-count')]);
  });
  if (pairs.length) return { title, meta, headers: ['Item', 'Count'], rows: pairs };
  const lines = ((tile.innerText ?? '').split('\n').map((s) => s.trim()).filter(Boolean)).map((s) => [s] as Cell[]);
  return { title, meta, headers: ['Shown on the tile'], rows: lines, empty: 'This tile shows nothing right now' };
}
