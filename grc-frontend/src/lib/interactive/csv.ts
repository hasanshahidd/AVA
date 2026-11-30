/** CSV export of an entity's FILTERED set (every page, not only the rows on screen). */
import type { Filters } from './filters';
import type { EntityDef } from './entities/types';

export const EXPORT_CAP = 10_000;
const CHUNK = 500;

// Excel-safe cell: quoted, and a leading = + - @ (formula injection) is defused with an apostrophe.
const cell = (v: string) => `"${(/^[=+\-@\t\r]/.test(v) ? `'${v}` : v).replace(/"/g, '""')}"`;

export function toCsv(headers: string[], rows: string[][]): string {
  return [headers, ...rows].map((r) => r.map((c) => cell(c ?? '')).join(',')).join('\r\n');
}

export function downloadText(filename: string, text: string, mime = 'text/csv;charset=utf-8') {
  const url = URL.createObjectURL(new Blob(['﻿', text], { type: mime }));
  const a = Object.assign(document.createElement('a'), { href: url, download: filename });
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** Fetch every matching row (in chunks, capped at EXPORT_CAP) and download it. Returns the row count. */
export async function exportEntityCsv(entity: EntityDef, filters: Filters, opts: { q?: string; matchOn?: string[]; sort?: string; name?: string } = {}): Promise<{ rows: number; total: number }> {
  const all: unknown[] = [];
  let total = Infinity;
  while (all.length < Math.min(total, EXPORT_CAP)) {
    const page = await entity.fetch(filters, { skip: all.length, limit: CHUNK, sort: opts.sort ?? entity.defaultSort, q: opts.q, matchOn: opts.matchOn });
    total = page.total;
    if (!page.rows.length) break;
    all.push(...page.rows);
  }
  const csv = toCsv(entity.columns.map((c) => c.label), all.map((r) => entity.columns.map((c) => c.text(r))));
  const stamp = new Date().toISOString().slice(0, 10);
  downloadText(`${(opts.name ?? entity.plural).replace(/[^\w.-]+/g, '_').slice(0, 80)}_${stamp}.csv`, csv);
  return { rows: all.length, total: Number.isFinite(total) ? total : all.length };
}
