'use client';

/**
 * The kit's charts, made personal. These wrap the charts of ./charts.tsx (same names, same props) and
 * apply what the viewer chose in the tile's "⋯" -> Customize: chart form, sort, top-N, legend, values.
 * Pages keep importing { StackBar, LegendRows, BarList, StatRows, Donut } from '@/components/interactive'
 * and change nothing. Every form still drills, cross-filters, peeks and has the context menu.
 *
 * Forms that fit the data: parts of a whole (StackBar / Donut) <-> stacked bar · donut · bars · table ·
 * number; a bar list <-> bars · donut · table; stat rows <-> rows · bars · table. A HeatGrid stays a grid.
 */
import { useLayoutEffect, useRef, useState, type ComponentProps, type ReactNode } from 'react';
import type { EntityKey } from '@/lib/interactive/entities';
import { enc } from '@/lib/interactive/filters';
import { ensureTileId, prefsOf, useCustom, type Form, type TilePrefs } from '@/lib/interactive/export/custom';
import { T, nfmt } from '@/lib/interactive/tokens';
import * as Raw from './charts';
import { Drill } from './Drill';

type Datum = Raw.Datum;
export const FORM_LABEL: Record<Form, string> = { stack: 'Stacked bar', donut: 'Donut', bar: 'Bars', table: 'Table', number: 'Number', rows: 'Rows' };
/** Forms offered for each kind of chart (the first is that chart's own form). */
export const FORMS: Record<string, Form[]> = {
  stack: ['stack', 'donut', 'bar', 'table', 'number'],
  donut: ['donut', 'stack', 'bar', 'table', 'number'],
  bars: ['bar', 'donut', 'table'],
  stats: ['rows', 'bar', 'table'],
};

function useTilePrefs(): [React.RefObject<HTMLDivElement>, TilePrefs] {
  const ref = useRef<HTMLDivElement>(null);
  const [id, setId] = useState<string | null>(null);
  const { custom } = useCustom();
  useLayoutEffect(() => { const t = ref.current?.closest<HTMLElement>('[data-tile]'); if (t) setId(ensureTileId(t)); }, []);
  return [ref, prefsOf(custom, id)];
}

/** Sort and top-N. Returns the rows to show and how many were left out. */
export function shape(rows: Datum[], p: TilePrefs): { rows: Datum[]; more: number } {
  let out = rows;
  if (p.sort === 'value') out = [...rows].sort((a, b) => b.n - a.n);
  else if (p.sort === 'name') out = [...rows].sort((a, b) => a.label.localeCompare(b.label));
  const top = p.top && p.top > 0 ? p.top : 0;
  return top && out.length > top ? { rows: out.slice(0, top), more: out.length - top } : { rows: out, more: 0 };
}
const PALETTE = ['#005B96', '#0E9488', '#B45309', '#7C3AED', '#BE185D', '#475569', '#2563EB', '#65A30D'];
const coloured = (rows: Datum[]) => rows.map((r, i) => (r.c ? r : { ...r, c: PALETTE[i % PALETTE.length] }));
const More = ({ n }: { n: number }) => (n ? <p className="m-0 pt-1 text-[11px] text-[#94A3B8]" data-tile-more>+ {nfmt(n)} more not shown (top-N)</p> : null);

function TableForm({ entity, rows, scope }: { entity: EntityKey; rows: Datum[]; scope?: 'page' | 'none' }) {
  const total = rows.reduce((s, r) => s + r.n, 0);
  return (
    <table className="w-full border-collapse text-[12px]" data-tile-form="table">
      <thead><tr className="text-left text-[10.5px] font-semibold uppercase tracking-[.04em] text-[#64748B]">
        <th className="border-b border-[#E2E5EC] py-[5px] pr-2 font-semibold">Item</th>
        <th className="border-b border-[#E2E5EC] py-[5px] text-right font-semibold">Count</th>
        <th className="w-[48px] border-b border-[#E2E5EC] py-[5px] text-right font-semibold">Share</th>
      </tr></thead>
      <tbody>
        {rows.map((r) => (
          <tr key={r.key} className="border-b border-[#F1F3F7] last:border-0">
            <td className="p-0" colSpan={3}>
              <Drill as="div" variant="row" entity={entity} filters={r.filters} count={r.n} label={r.label} title={r.title} scope={scope} className="flex items-center gap-2 py-[5px]">
                {r.c && <i aria-hidden className="inline-block h-[9px] w-[9px] shrink-0 rounded-[2px]" style={{ background: r.c }} />}
                <span className="min-w-0 flex-1 truncate text-[#334155]">{r.node ?? r.label}</span>
                <b className="shrink-0 text-right font-semibold tabular-nums text-[#0F172A]">{r.value ?? nfmt(r.n)}</b>
                <span className="w-[48px] shrink-0 text-right text-[11px] tabular-nums text-[#94A3B8]">{Raw.share(r.n, r.of ?? total)}</span>
              </Drill>
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** One figure for parts of a whole. It drills when every part filters the same single key (then the union is exact). */
function NumberForm({ entity, rows, label, scope }: { entity: EntityKey; rows: Datum[]; label: string; scope?: 'page' | 'none' }) {
  const total = rows.reduce((s, r) => s + r.n, 0);
  const keys = new Set(rows.flatMap((r) => Object.keys(r.filters)));
  const one = keys.size === 1 && rows.every((r) => Object.keys(r.filters).length === 1) ? Array.from(keys)[0] : null;
  const body = (
    <>
      <span className="block text-[34px] font-semibold leading-[1.05] tabular-nums text-[#0F172A]">{nfmt(total)}</span>
      <span className="mt-1 block text-[11.5px] text-[#64748B]">{label}</span>
    </>
  );
  return (
    <div className="flex flex-1 flex-col items-start justify-center" data-tile-form="number">
      {one ? <Drill entity={entity} variant="text" scope={scope} filters={{ [one]: enc.list(rows.map((r) => r.filters[one])) }} count={total} label={label} className="border-0 bg-transparent p-0 text-left">{body}</Drill> : <div>{body}</div>}
    </div>
  );
}

function Form_({ form, entity, rows, label, scope, more, stacked }: { form: Form; entity: EntityKey; rows: Datum[]; label: string; scope?: 'page' | 'none'; more: number; stacked?: boolean }) {
  const extra = { scope } as object;   // `scope` exists on the charts once agent A's branch is merged; harmless before
  let body: ReactNode;
  if (form === 'donut') {
    const total = rows.reduce((s, r) => s + r.n, 0);
    body = <div className="flex flex-1 items-center justify-center py-1" data-tile-form="donut"><Raw.Donut entity={entity} parts={coloured(rows)} label={label} center={<span className="text-[18px] font-semibold tabular-nums text-[#0F172A]">{nfmt(total)}</span>} {...extra} /></div>;
  } else if (form === 'bar') body = <Raw.BarList entity={entity} rows={rows} stacked={stacked} {...extra} />;
  else if (form === 'table') body = <TableForm entity={entity} rows={rows} scope={scope} />;
  else if (form === 'number') body = <NumberForm entity={entity} rows={rows} label={label} scope={scope} />;
  else if (form === 'rows') body = <Raw.StatRows entity={entity} rows={rows} {...extra} />;
  else body = <Raw.StackBar entity={entity} parts={rows} label={label} {...extra} />;
  return <>{body}<More n={more} /></>;
}
const wrap = (kind: string, ref: React.RefObject<HTMLDivElement>, children: ReactNode) => <div ref={ref} data-tile-chart={kind} style={{ display: 'contents' }}>{children}</div>;
const scopeOf = (p: object) => (p as { scope?: 'page' | 'none' }).scope;

export function StackBar(props: ComponentProps<typeof Raw.StackBar>) {
  const [ref, p] = useTilePrefs();
  const s = shape(props.parts, p);
  const form = p.form && FORMS.stack.includes(p.form) ? p.form : 'stack';
  return wrap('stack', ref, form === 'stack' ? <><Raw.StackBar {...props} parts={s.rows} /><More n={s.more} /></> : <Form_ form={form} entity={props.entity} rows={s.rows} label={props.label} scope={scopeOf(props)} more={s.more} />);
}

export function Donut(props: ComponentProps<typeof Raw.Donut>) {
  const [ref, p] = useTilePrefs();
  const s = shape(props.parts, p);
  const form = p.form && FORMS.donut.includes(p.form) ? p.form : 'donut';
  return wrap('donut', ref, form === 'donut' ? <><Raw.Donut {...props} parts={s.rows} /><More n={s.more} /></> : <Form_ form={form} entity={props.entity} rows={s.rows} label={props.label} scope={scopeOf(props)} more={s.more} />);
}

export function BarList(props: ComponentProps<typeof Raw.BarList>) {
  const [ref, p] = useTilePrefs();
  const s = shape(props.rows, p);
  const form = p.form && FORMS.bars.includes(p.form) ? p.form : 'bar';
  return wrap('bars', ref, form === 'bar' ? <><Raw.BarList {...props} rows={s.rows} /><More n={s.more} /></> : <Form_ form={form} entity={props.entity} rows={s.rows} label="Total" scope={scopeOf(props)} more={s.more} />);
}

export function StatRows(props: ComponentProps<typeof Raw.StatRows>) {
  const [ref, p] = useTilePrefs();
  const s = shape(props.rows, p);
  const form = p.form && FORMS.stats.includes(p.form) ? p.form : 'rows';
  return wrap('stats', ref, form === 'rows' ? <><Raw.StatRows {...props} rows={s.rows} /><More n={s.more} /></> : <Form_ form={form} entity={props.entity} rows={s.rows} label="Total" scope={scopeOf(props)} more={s.more} stacked />);
}

/** The legend follows the tile: hidden when switched off, or when the chart was turned into a form that names its own rows. */
export function LegendRows(props: ComponentProps<typeof Raw.LegendRows>) {
  const [ref, p] = useTilePrefs();
  const s = shape(props.parts, p);
  const selfNamed = p.form === 'bar' || p.form === 'table' || p.form === 'rows';
  const show = p.legend ?? !selfNamed;
  return wrap('legend', ref, show ? <Raw.LegendRows {...props} parts={s.rows} /> : null);
}

export function HeatGrid(props: ComponentProps<typeof Raw.HeatGrid>) {
  const [ref] = useTilePrefs();
  return wrap('grid', ref, <Raw.HeatGrid {...props} />);
}
