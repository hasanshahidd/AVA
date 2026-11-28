'use client';

/**
 * Interactive charts — HTML/CSS (crisp inside CSS-zoomed pages, where recharts text blurs) plus one
 * SVG donut drawn at 1:1. EVERY datum is a <Drill>: click drills, Ctrl+click cross-filters, right-click
 * opens the menu, hover peeks. Same look as the Performance dashboard's hand-rolled charts.
 *
 *   const parts: Datum[] = [{ key: 'critical', label: 'Critical', n: 58, c: '#991B1B', filters: { severity: 'critical' } }, …]
 *   <StackBar entity="findings" parts={parts} label="Open findings by severity" />
 *   <LegendRows entity="findings" parts={parts} total={1124} fill />
 *   <StatRows entity="findings" rows={…} />      <BarList entity="findings" rows={…} stacked />
 *   <HeatGrid entity="findings" rows={…} cols={…} value={(r, c) => n} />      <Donut entity="findings" parts={parts} />
 *
 * A Datum's `filters` is what that mark adds to the drill target (see <Drill>).
 */
import type { ReactNode } from 'react';
import type { EntityKey } from '@/lib/interactive/entities';
import type { Filters } from '@/lib/interactive/filters';
import { T, alpha, nfmt } from '@/lib/interactive/tokens';
import { Drill } from './Drill';

export type Datum = {
  key: string; label: string; n: number; filters: Filters;
  c?: string;                 // mark colour
  node?: ReactNode;           // richer label than `label` (which stays the accessible / tooltip name)
  hint?: string;              // muted suffix after the label
  of?: number;                // denominator for the share column (omit = no share)
  value?: string;             // preformatted value instead of the count
  title?: string;             // drawer title override
  count?: number;             // rows the drill opens, when `n` is a bar length / weight and not a count
};

const pctOf = (n: number, d: number) => (d > 0 ? Math.round((n / d) * 100) : 0);
/** Share label that never shows a real, non-zero part as "0%". */
export const share = (n: number, d: number) => (!d ? '' : n > 0 && pctOf(n, d) === 0 ? '<1%' : `${pctOf(n, d)}%`);

/* ---------- 100% stacked horizontal bar ---------- */
type Scope = 'page' | 'none';
export function StackBar({ entity, parts, label, height = 12, scope }: { entity: EntityKey; parts: Datum[]; label: string; height?: number; scope?: Scope }) {
  const total = parts.reduce((s, p) => s + p.n, 0);
  const shown = parts.filter((p) => p.n > 0);
  return (
    <div role="group" aria-label={label} className="flex w-full rounded-[6px]" style={{ height, gap: 2, background: total ? undefined : T.track }}>
      {shown.map((p, i) => (
        <Drill key={p.key} as="span" variant="mark" entity={entity} scope={scope} filters={p.filters} count={p.n} label={p.label} title={p.title}
          className={`block ${i === 0 ? 'rounded-l-[6px]' : ''} ${i === shown.length - 1 ? 'rounded-r-[6px]' : ''}`}
          style={{ flex: `${p.n} 1 0px`, minWidth: 6, background: p.c ?? T.base }} />
      ))}
    </div>
  );
}

/* ---------- legend rows: key · label · count · share ---------- */
export function LegendRows({ entity, parts, total, fill, scope, cols = 1 }: { entity: EntityKey; parts: Datum[]; total: number; fill?: boolean; scope?: Scope; cols?: number }) {
  return (
    <ul className={`m-0 list-none gap-0.5 p-0 ${cols > 1 ? 'grid gap-x-5' : 'flex flex-col'} ${fill ? 'flex-1 justify-between' : ''}`} style={cols > 1 ? { gridTemplateColumns: `repeat(${cols}, minmax(0,1fr))` } : undefined}>
      {parts.map((p) => (
        <Drill key={p.key} as="li" variant="row" entity={entity} scope={scope} filters={p.filters} count={p.n} label={p.label} title={p.title}
          className="flex min-w-0 items-center gap-2 py-[3px] text-[12px]">
          <i aria-hidden className="inline-block h-[9px] w-[9px] shrink-0 rounded-[2px]" style={{ background: p.c ?? T.base }} />
          <span className="min-w-0 truncate text-[#334155]">{p.node ?? p.label}{p.hint && <span className="text-[#94A3B8]"> · {p.hint}</span>}</span>
          <b className="ml-auto font-semibold tabular-nums text-[#0F172A]">{p.value ?? nfmt(p.n)}</b>
          <span className="w-[34px] text-right text-[11px] tabular-nums text-[#94A3B8]">{share(p.n, total)}</span>
        </Drill>
      ))}
    </ul>
  );
}

/* ---------- label · value · share rows, for counts that are not parts of one whole ---------- */
export function StatRows({ entity, rows, fill, scope }: { entity: EntityKey; rows: Datum[]; fill?: boolean; scope?: Scope }) {
  return (
    <ul className={`m-0 flex list-none flex-col p-0 ${fill ? 'flex-1 justify-between' : ''}`}>
      {rows.map((r) => (
        <li key={r.key} className="border-b border-[#F1F3F7] last:border-0">
          <Drill as="div" variant="row" entity={entity} scope={scope} filters={r.filters} count={r.count ?? r.n} label={r.label} title={r.title}
            className="flex items-baseline gap-1.5 py-[6px] text-[12px]">
            <span className="min-w-0 flex-1 truncate text-[#334155]">{r.node ?? r.label}{r.hint && <span className="text-[#94A3B8]"> {r.hint}</span>}</span>
            <b className="min-w-[28px] shrink-0 text-right font-semibold tabular-nums text-[#0F172A]" style={r.c && r.n ? { color: r.c } : undefined}>{r.value ?? nfmt(r.n)}</b>
            <span className="w-[30px] shrink-0 text-right text-[11px] tabular-nums text-[#94A3B8]">{r.of ? share(r.n, r.of) : ''}</span>
          </Drill>
        </li>
      ))}
    </ul>
  );
}

/* ---------- labelled horizontal bars (`stacked` = label + value above a full-width bar, for narrow cards) ---------- */
export function BarList({ entity, rows, max, color = T.base, labelWidth = 132, stacked, fill, scope }: {
  entity: EntityKey; rows: Datum[]; max?: number; color?: string; labelWidth?: number; stacked?: boolean; fill?: boolean; scope?: Scope;
}) {
  const top = max ?? Math.max(1, ...rows.map((r) => r.n));
  const track = (r: Datum, size: string) => (
    <span className={`relative block h-[8px] shrink-0 rounded-[4px] bg-[#EEF1F5] ${size}`}>
      <i className="absolute inset-y-0 left-0 block rounded-[4px]" style={{ width: `${Math.min(100, (r.n / top) * 100)}%`, minWidth: r.n > 0 ? 3 : 0, background: r.c ?? color }} />
    </span>
  );
  return (
    <ul className={`m-0 flex list-none flex-col p-0 ${stacked ? 'gap-1.5' : 'gap-[3px]'} ${fill ? 'flex-1 justify-between' : ''}`}>
      {rows.map((r) => (
        <Drill key={r.key} as="li" variant="row" entity={entity} scope={scope} filters={r.filters} count={r.count ?? r.n} label={r.label} title={r.title}
          className={stacked ? 'flex flex-col gap-1.5 py-[5px] text-[12px]' : 'flex items-center gap-2.5 py-[4px] text-[12px]'}>
          {stacked ? (
            <>
              <span className="flex items-baseline gap-2"><span className="min-w-0 flex-1 truncate text-[#334155]">{r.node ?? r.label}</span><b className="shrink-0 font-semibold tabular-nums text-[#0F172A]">{r.value ?? nfmt(r.n)}</b></span>
              {track(r, 'w-full')}
            </>
          ) : (
            <>
              <span className="min-w-0 truncate text-[#334155]" style={{ flex: `0 1 ${labelWidth}px` }}>{r.node ?? r.label}</span>
              {track(r, 'min-w-[40px] flex-1')}
              <b className="w-[46px] shrink-0 text-right font-semibold tabular-nums text-[#0F172A]">{r.value ?? nfmt(r.n)}</b>
            </>
          )}
        </Drill>
      ))}
    </ul>
  );
}

/* ---------- heat grid: rows × columns, every cell, row total and column header drills ----------
   table-fixed: exactly the card's width. The row header + total hold fixed widths, the columns share
   the rest. Cell tint scales with the value; the number is always printed (never colour alone). */
export type GridRow = { key: string; label: string; c: string; ink?: string; filters: Filters; total?: number };
export type GridCol = { key: string; label: string; filters: Filters; total?: number; full?: string };
export function HeatGrid({ entity, rows, cols, value, corner = '', caption, totalLabel = 'Total', cellTitle }: {
  entity: EntityKey; rows: GridRow[]; cols: GridCol[]; value: (row: GridRow, col: GridCol) => number;
  corner?: string; caption: string; totalLabel?: string;
  /** Drawer title of a cell; default = the entity's wording of the merged filters. */
  cellTitle?: (row: GridRow, col: GridCol) => string;
}) {
  const max = Math.max(1, ...rows.flatMap((r) => cols.map((c) => value(r, c))));
  const head = 'px-[1px] pb-1 text-center align-bottom text-[10px] font-semibold text-[#64748B] whitespace-nowrap';
  return (
    <table className="h-full w-full table-fixed" style={{ borderCollapse: 'separate', borderSpacing: 2 }}>
      <caption className="sr-only">{caption}</caption>
      <colgroup><col style={{ width: 68 }} />{cols.map((c) => <col key={c.key} />)}<col style={{ width: 40 }} /></colgroup>
      <thead>
        <tr>
          <th scope="col" className={`${head} !text-left`} style={{ background: 'transparent', border: 0 }}>{corner}</th>
          {cols.map((c) => (
            <th key={c.key} scope="col" className={head} style={{ background: 'transparent', border: 0, padding: '0 0 3px' }}>
              <Drill entity={entity} filters={c.filters} count={c.total ?? rows.reduce((s, r) => s + value(r, c), 0)} label={c.full ?? c.label} variant="text"
                className="w-full border-0 bg-transparent px-0 py-[2px] text-[10px] font-semibold text-[#64748B]">{c.label}</Drill>
            </th>
          ))}
          <th scope="col" className={`${head} !text-right`} style={{ background: 'transparent', border: 0, paddingRight: 2 }}>{totalLabel}</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => {
          const rowTotal = r.total ?? cols.reduce((s, c) => s + value(r, c), 0);
          return (
            <tr key={r.key}>
              <th scope="row" style={{ padding: 0, background: 'transparent', border: 0, textAlign: 'left' }}>
                <Drill entity={entity} filters={r.filters} count={rowTotal} label={r.label} variant="text"
                  className="inline-flex w-full items-center gap-1.5 whitespace-nowrap border-0 bg-transparent p-0 py-[3px] text-left text-[12px] font-medium text-[#334155]">
                  <i aria-hidden className="inline-block h-[9px] w-[9px] shrink-0 rounded-[2px]" style={{ background: r.c }} />{r.label}
                </Drill>
              </th>
              {cols.map((c) => {
                const n = value(r, c);
                return (
                  <td key={c.key} style={{ padding: 0, border: 0, height: 1 }}>
                    <Drill entity={entity} filters={{ ...r.filters, ...c.filters }} count={n} label={`${r.label}, ${c.full ?? c.label}`} title={cellTitle?.(r, c)} variant="cell"
                      className="block h-full min-h-[26px] w-full rounded-[6px] border-0 px-[1px] py-[5px] text-center text-[12px] tabular-nums"
                      style={{ fontWeight: n ? 600 : 400, background: n ? alpha(r.c, 0.1 + 0.18 * (n / max)) : T.subtle, color: n ? (r.ink ?? T.text) : T.faint }}>
                      {n ? nfmt(n) : '·'}
                    </Drill>
                  </td>
                );
              })}
              <td style={{ padding: 0, border: 0 }}>
                <Drill entity={entity} filters={r.filters} count={rowTotal} label={`${r.label}, all`} variant="text"
                  className="block w-full border-0 bg-transparent py-[5px] pl-0 pr-[2px] text-right text-[12px] font-semibold tabular-nums text-[#0F172A]">{nfmt(rowTotal)}</Drill>
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

/* ---------- SVG donut, drawn at 1:1 (no viewBox scaling), each slice a <Drill> ---------- */
export function Donut({ entity, parts, size = 132, thickness = 18, label, center }: {
  entity: EntityKey; parts: Datum[]; size?: number; thickness?: number; label: string; center?: ReactNode;
}) {
  const total = parts.reduce((s, p) => s + p.n, 0);
  const r = size / 2 - 2, r0 = r - thickness, cx = size / 2, cy = size / 2;
  const pt = (rad: number, a: number) => `${(cx + rad * Math.sin(a)).toFixed(2)} ${(cy - rad * Math.cos(a)).toFixed(2)}`;
  const shown = parts.filter((p) => p.n > 0);
  const gap = shown.length > 1 ? 0.02 : 0;   // radians between slices
  let at = 0;
  return (
    <div className="relative shrink-0" style={{ width: size, height: size }}>
      <svg width={size} height={size} role="group" aria-label={label} className="block" style={{ overflow: 'visible' }}>
        {!total && <circle cx={cx} cy={cy} r={r - thickness / 2} fill="none" stroke={T.track} strokeWidth={thickness} />}
        {shown.map((p) => {
          const span = (p.n / total) * Math.PI * 2;
          const a0 = at + gap / 2, a1 = Math.max(a0 + 0.004, at + span - gap / 2);
          at += span;
          const big = a1 - a0 > Math.PI ? 1 : 0;
          const full = shown.length === 1;
          const d = full
            ? `M ${pt(r, 0)} A ${r} ${r} 0 1 1 ${pt(r, Math.PI)} A ${r} ${r} 0 1 1 ${pt(r, Math.PI * 2 - 0.0001)} L ${pt(r0, Math.PI * 2 - 0.0001)} A ${r0} ${r0} 0 1 0 ${pt(r0, Math.PI)} A ${r0} ${r0} 0 1 0 ${pt(r0, 0)} Z`
            : `M ${pt(r, a0)} A ${r} ${r} 0 ${big} 1 ${pt(r, a1)} L ${pt(r0, a1)} A ${r0} ${r0} 0 ${big} 0 ${pt(r0, a0)} Z`;
          return <Drill key={p.key} as="path" variant="mark" entity={entity} filters={p.filters} count={p.n} label={p.label} title={p.title} {...({ d, fill: p.c ?? T.base } as object)} />;
        })}
      </svg>
      {center != null && <div className="pointer-events-none absolute inset-0 grid place-items-center text-center">{center}</div>}
    </div>
  );
}
