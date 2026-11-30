'use client';

// In-app EXECUTIVE report dashboard for the definition the Report Builder holds. Built to the
// same DENSITY and visual language as the Vulnerability / Inventory / Performance dashboards:
//   • a grid of many titled breakdown cards at once (not one toggled chart), each with a
//     one-line C-level description — donut for <=6 slices, else a share-list (label · count ·
//     share% · bar) modelled on Inventory's "External attack surface — By Type" list;
//   • a "Top N" ranked card for the richest dimension, mirroring the Vuln dashboard's
//     "Top 10 — Fix These First";
//   • an honest headline score (ScoreRing, reused from the dashboards' score-kit) where the
//     dataset has one — CIS pass rate today; skipped, never fabricated, otherwise.
//
// Counts come from /reporting/aggregate (exact, whole filtered set); the table is the first
// PREVIEW_ROWS rows from /reporting/query. "Print" prints just this block. A global Donut/Bars
// control sets every card's chart type (Donut by default).
import React, { createContext, useContext, useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import {
  Loader2, AlertCircle, Printer, X, BarChart3, PieChart as PieIcon, Table2,
} from 'lucide-react';
import {
  PieChart, Pie, Cell, Tooltip as RTooltip, ResponsiveContainer, BarChart, Bar, XAxis, YAxis, CartesianGrid,
} from 'recharts';
import { ScoreRing, scoreBand } from '@/components/dashboard/score-kit';
import { reportingApi, type ReportFilter } from '@/lib/api';
import { labelize } from './shared';
import { Drill, type Filters } from '@/components/interactive';
import { fmtCell, fmtDateTimeIn } from './dates';
import { fmtDuration, fmtSeconds, humanize } from '@/lib/hdFormat';
import { useWorkspaceTimeZone } from './TimeZoneSetting';
import {
  breakdownColumns, buildKpis, columnBlurb, coverageScore, datasetNoun, sliceName, topSlices,
  type Breakdowns, type Kpi, type Slice,
} from './reportInsights';

const PREVIEW_ROWS = 100;
// The single house card shadow (grc dashboards' tokens.css) — the one knob that makes cards "lift".
const CARD_SHADOW = 'shadow-[0_1px_2px_rgba(16,24,40,.06),0_4px_14px_rgba(16,24,40,.08)]';
const CARD = `rounded-[14px] border border-[#E2E5EC] bg-white ${CARD_SHADOW}`;
const PALETTE = ['#005B96', '#0ea5e9', '#14b8a6', '#f59e0b', '#8b5cf6', '#ef4444', '#64748b', '#84cc16'];
const NAMED_COLORS: Record<string, string> = {
  critical: '#991B1B', high: '#EA580C', medium: '#F59E0B', low: '#2563EB', info: '#64748B',
  passed: '#047857', failed: '#B91C1C', error: '#d97706', other: '#94a3b8', unknown: '#94a3b8',
};
const TONE_COLOR: Record<NonNullable<Kpi['tone']>, string> = {
  danger: '#B91C1C', warn: '#B45309', good: '#047857',
};
type ChartMode = 'donut' | 'bars';
// A breakdown card's share of a row: --per-row cards per line (set on the row from the card
// count, so rows come out even), growing to fill; narrow screens wrap to fewer per line.
const FILL_CARD = 'min-w-[300px] grow basis-[calc(100%/var(--per-row,3)_-_12px)]';
const perRow = (n: number) => (n <= 3 ? n : n % 4 === 0 ? 4 : 3);

export interface PreviewRequest {
  dataset: string;
  label: string;
  columns: string[];
  filters: ReportFilter[];
  logic: 'AND' | 'OR';
  assetCategories?: string[];
  assetIds?: number[]; // explicit asset picker; empty/undefined = every asset
  labels?: Record<string, string>; // column key -> header (dataset's own column names)
  // Bumped by "Update report" so an identical config still forces a fresh fetch after an
  // error (otherwise react-query serves the cached failure and the preview can't recover).
  nonce?: number;
}

interface TrendPoint { month: string; count: number }
interface PreviewData {
  total: number; rows: Record<string, unknown>[]; breakdowns: Breakdowns; cols: string[];
  trend: { column: string; points: TrendPoint[] } | null;
  /** column -> slice name -> the raw group value, so a clicked mark can be turned back into a filter */
  raws: Record<string, Record<string, unknown>>;
}

// ── drill-through: every figure and chart mark opens the rows behind it ───────────────────
// A mark = the report's own definition + one more filter (this column = this value), run through the same
// /reporting/query the table uses, so the row total equals the number on the mark.
export type MarkPick = { title: string; expect: number; filters: ReportFilter[] };
const PickCtx = createContext<{ pick: (col: string, name: string, n: number) => void; can: (col: string, name: string) => boolean; month: (column: string, ym: string, n: number, toYm?: string) => void }>({ pick: () => {}, can: () => false, month: () => {} });
/** The filter that selects one group value. Booleans: "No" must not swallow the NULL ("Unknown") rows. */
function filterFor(col: string, raw: unknown): ReportFilter[] {
  if (raw === null || raw === undefined || raw === '') return [{ col, op: 'empty' }];
  if (raw === false) return [{ col, op: 'eq', value: 'false' }, { col, op: 'notempty' }];
  return [{ col, op: 'eq', value: raw === true ? 'true' : String(raw) }];
}
function monthFilters(column: string, ym: string, toYm: string = ym): ReportFilter[] {
  const y = Number(ym.slice(0, 4)), m = Number(ym.slice(5, 7));
  const y2 = Number(toYm.slice(0, 4)), m2 = Number(toYm.slice(5, 7));
  const iso = (d: Date) => d.toISOString().slice(0, 10);
  // server: after D = on or after D+1 · before D = strictly before D
  return [{ col: column, op: 'after', value: iso(new Date(Date.UTC(y, m - 1, 0))) }, { col: column, op: 'before', value: iso(new Date(Date.UTC(y2, m2, 1))) }];
}
const markBtn = 'w-full cursor-pointer rounded-md border-0 bg-transparent p-0 text-left outline-none hover:bg-slate-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96]';
function Mark({ col, s, className = '', children }: { col: string; s: Slice; className?: string; children: React.ReactNode }) {
  const ctx = useContext(PickCtx);
  if (!ctx.can(col, s.name)) return <div className={className}>{children}</div>;
  return (
    <button type="button" className={`${markBtn} ${className}`} data-report-mark={`${col}=${s.name}`} data-count={s.value}
      title={`${s.name}: ${s.value.toLocaleString('en-US')} rows. Click to see them.`} aria-label={`${labelize(col)} ${s.name}: ${s.value} rows. Press Enter to open the rows.`}
      onClick={() => ctx.pick(col, s.name, s.value)}>{children}</button>
  );
}

function MarkRows({ req, mark, onClose }: { req: PreviewRequest; mark: MarkPick; onClose: () => void }) {
  const { data, isLoading, isError, refetch } = useQuery({
    queryKey: ['report-mark-rows', req, mark.filters],
    queryFn: async () => (await reportingApi.query({
      dataset: req.dataset, filters: [...req.filters, ...mark.filters], logic: 'AND', asset_categories: req.assetCategories, asset_ids: req.assetIds, limit: 200,
    })).data,
  });
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);
  return (
    <div className="no-print fixed inset-0 z-50 flex justify-end" role="dialog" aria-modal="true" aria-label={mark.title} data-report-rows>
      <div className="absolute inset-0 bg-slate-900/20" onClick={onClose} />
      <div className="relative flex h-full w-[min(880px,92vw)] flex-col bg-white shadow-2xl" data-tile data-tile-title={mark.title}>
        <div className="flex items-start justify-between gap-3 border-b border-slate-200 px-4 py-3">
          <div className="min-w-0">
            <div className="text-[11px] font-medium text-slate-500">{req.label} report › rows behind this mark</div>
            <h2 className="truncate text-sm font-semibold text-slate-900">{mark.title}</h2>
            <div className="mt-0.5 text-[12px] text-slate-600">
              {isLoading ? 'Loading…' : isError ? '' : <><b className="tabular-nums" data-report-rows-total={data?.total}>{(data?.total ?? 0).toLocaleString('en-US')}</b> row{data?.total === 1 ? '' : 's'}
                {data && data.total !== mark.expect && <span className="ml-2 text-amber-700">(the chart showed {mark.expect.toLocaleString('en-US')})</span>}
                {data && data.total > data.rows.length && <span className="ml-2 text-slate-400">showing the first {data.rows.length}</span>}</>}
            </div>
          </div>
          <button onClick={onClose} aria-label="Close" className="rounded-lg p-1.5 text-slate-500 hover:bg-slate-100"><X size={16} /></button>
        </div>
        <div className="min-h-0 flex-1 overflow-auto p-3">
          {isLoading ? <div className="flex items-center gap-2 text-sm text-slate-500"><Loader2 size={15} className="animate-spin" /> Loading rows…</div>
            : isError ? <div className="text-sm text-rose-700">Could not load these rows. <button className="font-semibold underline" onClick={() => refetch()}>Retry</button></div>
            : data && data.rows.length === 0 ? <div className="py-10 text-center text-sm text-slate-500">No rows match this mark.</div>
            : data ? <PreviewTable columns={req.columns} rows={data.rows} labels={req.labels} /> : null}
        </div>
      </div>
    </div>
  );
}

async function loadPreview(req: PreviewRequest, filterable: Record<string, string>): Promise<PreviewData> {
  const cols = breakdownColumns(req.dataset, filterable);
  const base = {
    dataset: req.dataset, filters: req.filters, logic: req.logic, asset_categories: req.assetCategories,
    asset_ids: req.assetIds,
  };
  const [q, tl, ...counts] = await Promise.all([
    reportingApi.query({ ...base, limit: PREVIEW_ROWS }),
    // The month-by-month trend is garnish too: no time axis or a failure just hides the card.
    reportingApi.timeline(base).catch(() => null),
    // A failed breakdown just drops that card; it must not blank the whole preview.
    ...cols.map((c) => reportingApi.countBy({ ...base, group_by: [c] }).catch(() => null)),
  ]);
  const breakdowns: Breakdowns = {};
  const raws: PreviewData['raws'] = {};
  cols.forEach((c, i) => {
    const res = counts[i]?.data;
    if (!res || res.warnings?.skipped_group_by?.includes(c)) return;
    breakdowns[c] = res.rows.map((r) => ({ name: sliceName(r[c]), value: Number(r.m_n) || 0 }));
    raws[c] = Object.fromEntries(res.rows.map((r) => [sliceName(r[c]), r[c]]));
  });
  const t = tl?.data;
  const trend = t?.column && t.points.some((p) => p.count > 0) ? { column: t.column, points: t.points } : null;
  return { total: q.data.total, rows: q.data.rows, breakdowns, cols: cols.filter((c) => c in breakdowns), trend, raws };
}

const sliceColor = (s: Slice, i: number) => NAMED_COLORS[s.name.toLowerCase()] ?? PALETTE[i % PALETTE.length];
const pct = (v: number, total: number) => (total > 0 ? Math.round((v / total) * 100) : 0);
const sumOf = (slices: Slice[]) => slices.reduce((s, d) => s + d.value, 0);

// Seconds columns the files write as "1s" / "12m" (reporting_router._DURATION_COLUMNS).
const DURATION_COLUMNS = new Set(['resolution_time', 'first_response_time', 'user_resolution_time']);
// Help Desk average / median times stored as hours: "2m" / "3.7h", the dashboard's unit and the file's
// (backend reporting_router._HOUR_COLUMNS).
const HOUR_COLUMNS = new Set(['avg_first_response_hours', 'median_first_response_hours', 'avg_resolution_hours', 'median_resolution_hours']);

// Help Desk datasets store code words ("incident", "supplier", "service_request"); the preview shows
// them as the files do (backend reporting_router._hd_code_cell).
export const isHdDataset = (dataset: string) => /^(helpdesk_|hd_std_)/.test(dataset);
const CODE_WORD = /^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$/;

function cellText(v: unknown, timeZone?: string, col?: string, codes?: boolean): string {
  if (v === null || v === undefined || v === '') return '—';
  if (col && DURATION_COLUMNS.has(col)) return fmtSeconds(v) ?? String(v);
  if (col && HOUR_COLUMNS.has(col) && typeof v === 'number') return fmtDuration(v);
  if (codes && typeof v === 'string' && CODE_WORD.test(v)) return humanize(v);
  if (typeof v === 'boolean') return v ? 'Yes' : 'No';
  if (typeof v === 'string') return fmtCell(v, timeZone);
  return typeof v === 'object' ? JSON.stringify(v) : String(v);
}

function filterSummary(req: PreviewRequest): string {
  const n = req.assetIds?.length ?? 0;
  const picked = n ? `${n} selected asset${n === 1 ? '' : 's'}` : '';
  if (!req.filters.length) return picked || 'No filters — every row';
  const parts = req.filters.map((f) => `${labelize(f.col)} ${f.op} ${f.value ?? ''}`.trim());
  return [picked, parts.join(req.logic === 'OR' ? '  OR  ' : '  AND  ')].filter(Boolean).join(' · ');
}

// ── Executive summary band — bordered-left accent, with an honest headline ScoreRing where the
//    dataset has a derivable score (reuses the dashboards' score-kit); mirrors the Performance header. ──
function SummaryBand({ req, total, noun, when, score, views, scope }: {
  req: PreviewRequest; total: number; noun: string; when: string; score: number | null; views: number; scope?: Filters | null;
}) {
  const T = (txt: string) => (scope ? <Drill entity="assets" scope="none" filters={scope} count={total} label="Assets in this report" variant="text" as="span">{txt}</Drill> : txt);
  const band = score == null ? null : scoreBand(score);
  const fact = (value: React.ReactNode, label: string) => (
    <div className="text-center">
      <div className="text-[19px] font-bold leading-none tabular-nums text-[#0F172A]">{value}</div>
      <div className="mt-1 text-[10px] font-semibold uppercase tracking-wide text-slate-500">{label}</div>
    </div>
  );
  return (
    <section className={`flex flex-wrap items-center gap-x-6 gap-y-3 px-4 py-3.5 ${CARD}`} style={{ borderLeft: '3px solid var(--color-base)' }}>
      <div className="min-w-0 flex-1 basis-[260px]">
        <p className="m-0 text-[10.5px] font-semibold uppercase tracking-[.07em] text-slate-500">Report preview</p>
        <h3 className="m-0 mt-0.5 text-[17px] font-semibold leading-tight text-[#0F172A]">{req.label} report</h3>
        <p className="m-0 mt-1 text-[12px] leading-[1.5] text-slate-500">
          <b className="font-semibold text-[#0F172A]">{T(total.toLocaleString('en-US'))}</b> {total === 1 ? noun.replace(/s$/, '') : noun}
          {' · '}{filterSummary(req)}{' · '}Generated {when}
        </p>
      </div>
      {band ? (
        <div className="flex items-center gap-3 border-slate-200 sm:border-l sm:pl-6">
          <ScoreRing score={score} size={64} />
          <div>
            <p className="m-0 text-[10.5px] font-semibold uppercase tracking-[.07em] text-slate-500">Pass rate</p>
            <span className={`mt-1.5 inline-block rounded-full border px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${band.pill}`}>{band.label}</span>
          </div>
        </div>
      ) : (
        // No derivable score for this dataset — fill the right with real at-a-glance facts
        // instead of leaving the band empty.
        <div className="flex items-center gap-6 border-slate-200 sm:border-l sm:pl-6">
          {fact(T(total.toLocaleString('en-US')), noun)}
          {fact(views, views === 1 ? 'breakdown' : 'breakdowns')}
          {fact(req.columns.length, 'columns')}
        </div>
      )}
    </section>
  );
}

// ── KPI stat tiles: big tone-coloured number, thin tone accent, hover-lift (house tile style) ──
function KpiCards({ kpis, drillOf }: { kpis: Kpi[]; drillOf?: (label: string) => Filters | null }) {
  const ctx = useContext(PickCtx);
  return (
    // auto-fit so the tiles always stretch to fill the row — no empty trailing column
    // when a dataset has 4 KPIs instead of 5.
    <div className="grid gap-3" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))' }}>
      {kpis.map((k) => {
        const color = k.tone ? TONE_COLOR[k.tone] : 'var(--color-base)';
        return (
          <div key={k.label} {...(k.pick && ctx.can(k.pick.col, k.pick.name) ? { role: 'button', tabIndex: 0, 'data-report-mark': `${k.pick.col}=${k.pick.name}`, 'data-count': k.pick.n, title: `${k.label}: ${k.value}. Click to see the rows.`, onClick: () => ctx.pick(k.pick!.col, k.pick!.name, k.pick!.n), onKeyDown: (e: React.KeyboardEvent) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); ctx.pick(k.pick!.col, k.pick!.name, k.pick!.n); } } } : {})}
            className={`relative flex flex-col overflow-hidden px-4 py-3.5 transition hover:-translate-y-px hover:shadow-[0_8px_22px_rgba(16,24,40,.12)] ${k.pick ? 'cursor-pointer' : ''} ${CARD}`}>
            <span className="absolute inset-x-0 top-0 h-[3px]" style={{ background: color }} />
            <div className="text-[26px] font-bold leading-none tabular-nums" style={{ color: k.tone ? color : '#0F172A' }}>
              {drillOf?.(k.label) ? <Drill entity="assets" scope="none" filters={drillOf(k.label)!} count={Number(k.value.replace(/,/g, '')) || 0} label={`${k.label} (report scope)`} variant="text" as="span">{k.value}</Drill> : k.value}
            </div>
            <div className="mt-2 truncate text-[11px] font-semibold uppercase tracking-wide text-slate-500">{k.label}</div>
          </div>
        );
      })}
    </div>
  );
}

function Legend({ data, total, col }: { data: Slice[]; total: number; col: string }) {
  return (
    <ul className="min-w-0 flex-1 space-y-1.5 text-[12px]">
      {data.map((s, i) => (
        <li key={s.name}>
          <Mark col={col} s={s} className="flex items-center gap-2">
            <span className="h-2.5 w-2.5 flex-none rounded-[3px]" style={{ background: sliceColor(s, i) }} />
            <span className="min-w-0 flex-1 truncate capitalize text-slate-600">{s.name}</span>
            <span className="font-semibold tabular-nums text-slate-800">{s.value.toLocaleString('en-US')}</span>
            <span className="w-9 text-right tabular-nums text-slate-400">{pct(s.value, total)}%</span>
          </Mark>
        </li>
      ))}
    </ul>
  );
}

function Donut({ data, total, col }: { data: Slice[]; total: number; col: string }) {
  const ctx = useContext(PickCtx);
  return (
    <div className="flex flex-1 items-center gap-4">
      <div className="relative h-36 w-36 flex-none">
        <ResponsiveContainer width="100%" height="100%">
          <PieChart>
            <Pie data={data} dataKey="value" nameKey="name" innerRadius={44} outerRadius={66} paddingAngle={2} stroke="none"
              onClick={(d: any) => { const name = String(d?.name ?? d?.payload?.name ?? ''); if (ctx.can(col, name)) ctx.pick(col, name, Number(d?.value ?? d?.payload?.value ?? 0)); }}>
              {data.map((s, i) => <Cell key={s.name} fill={sliceColor(s, i)} style={{ cursor: ctx.can(col, s.name) ? 'pointer' : 'default' }} />)}
            </Pie>
            <RTooltip formatter={(v, n) => [`${Number(v).toLocaleString('en-US')} (${pct(Number(v), total)}%)`, String(n)]} />
          </PieChart>
        </ResponsiveContainer>
        <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center">
          <span className="text-lg font-bold tabular-nums text-slate-800">{total.toLocaleString('en-US')}</span>
          <span className="text-[10px] uppercase tracking-wide text-slate-400">total</span>
        </div>
      </div>
      <Legend data={data} total={total} col={col} />
    </div>
  );
}

// Share-list — label · count · share% · filled bar, in two columns when there are many rows.
// Modelled on Inventory's "External attack surface — By Type" list.
function BarsList({ data, total, col }: { data: Slice[]; total: number; col: string }) {
  const max = Math.max(1, ...data.map((d) => d.value));
  return (
    <ul className={`grid flex-1 content-start gap-x-6 gap-y-2.5 ${data.length > 8 ? 'sm:grid-cols-2' : ''}`}>
      {data.map((s, i) => (
        <li key={s.name} className="min-w-0">
          <Mark col={col} s={s} className="block">
          <div className="flex items-center justify-between gap-2 text-[12px]">
            <span className="min-w-0 truncate capitalize text-slate-600">{s.name}</span>
            <span className="flex-none tabular-nums">
              <b className="font-semibold text-slate-800">{s.value.toLocaleString('en-US')}</b>
              <span className="ml-1 text-slate-400">{pct(s.value, total)}%</span>
            </span>
          </div>
          <div className="mt-1 h-2 w-full overflow-hidden rounded-full bg-slate-100">
            <div className="h-full rounded-full" style={{ width: `${Math.max(2, (s.value / max) * 100)}%`, background: sliceColor(s, i) }} />
          </div>
          </Mark>
        </li>
      ))}
    </ul>
  );
}

// One breakdown dimension: title + C-level blurb + donut or share-list, per the global
// Donut/Bars control.
function BreakdownCard({ col, slices, noun, mode }: { col: string; slices: Slice[]; noun: string; mode: ChartMode }) {
  const data = topSlices(slices);
  const total = sumOf(data);
  const type = mode;
  return (
    <div className={`${FILL_CARD} flex flex-col p-4 break-inside-avoid ${CARD}`}>
      <div className="mb-3">
        <h3 className="text-sm font-semibold text-slate-800">By {labelize(col)}</h3>
        <p className="mt-0.5 text-[11px] leading-snug text-slate-500">{columnBlurb(col, noun)}</p>
      </div>
      {data.length === 0
        ? <p className="flex flex-1 items-center justify-center py-8 text-xs text-slate-400">No data for this breakdown</p>
        : type === 'donut' ? <Donut data={data} total={total} col={col} /> : <BarsList data={data} total={total} col={col} />}
    </div>
  );
}

// Ranked "Top N" of the richest dimension — rank · label · bar · count · share%.
// Mirrors the Vuln dashboard's "Top 10 — Fix These First".
function TopNCard({ col, slices, noun }: { col: string; slices: Slice[]; noun: string }) {
  const total = sumOf(slices);
  const ranked = [...slices].filter((s) => s.value > 0).sort((a, b) => b.value - a.value).slice(0, 10);
  const max = Math.max(1, ...ranked.map((s) => s.value));
  return (
    <div className={`${FILL_CARD} flex flex-col p-4 break-inside-avoid ${CARD}`}>
      <div className="mb-3">
        <h3 className="text-sm font-semibold text-slate-800">Top {ranked.length} — By {labelize(col)}</h3>
        <p className="mt-0.5 text-[11px] leading-snug text-slate-500">The most frequent {labelize(col).toLowerCase()} values across the {noun}.</p>
      </div>
      <ol className="flex flex-1 flex-col justify-center gap-2">
        {ranked.map((s, i) => (
          <li key={s.name}>
            <Mark col={col} s={s} className="flex items-center gap-2.5 text-[12px]">
            <span className="w-4 flex-none text-right font-mono text-[11px] text-slate-400">{i + 1}</span>
            <span className="w-28 flex-none truncate capitalize text-slate-700" title={s.name}>{s.name}</span>
            <span className="h-2 flex-1 overflow-hidden rounded-full bg-slate-100">
              <span className="block h-full rounded-full" style={{ width: `${Math.max(3, (s.value / max) * 100)}%`, background: 'var(--color-base)' }} />
            </span>
            <b className="w-11 flex-none text-right font-semibold tabular-nums text-slate-800">{s.value.toLocaleString('en-US')}</b>
            <span className="w-9 flex-none text-right tabular-nums text-slate-400">{pct(s.value, total)}%</span>
            </Mark>
          </li>
        ))}
      </ol>
    </div>
  );
}

// Month-by-month trend: how many records were added each month on the dataset's own date.
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const monthLabel = (ym: string) => `${MONTHS[Number(ym.slice(5, 7)) - 1] ?? ym} ${ym.slice(2, 4)}`;

function TrendCard({ trend, noun }: { trend: { column: string; points: TrendPoint[] }; noun: string }) {
  const ctx = useContext(PickCtx);
  const pts = trend.points.map((p) => ({ ...p, label: monthLabel(p.month) }));
  const inPeriod = pts.reduce((s, p) => s + p.count, 0);
  const last = pts[pts.length - 1]?.count ?? 0;
  const prev = pts[pts.length - 2]?.count ?? 0;
  const delta = last - prev;
  // the period's figures open every record of the period (first to last month)
  const periodBtn = (txt: string, title: string) => (pts.length ? <button type="button" title={title} onClick={() => ctx.month(trend.column, String(pts[0].month), inPeriod, String(pts[pts.length - 1].month))}
    className="cursor-pointer border-0 bg-transparent p-0 font-[inherit] text-inherit underline decoration-dotted underline-offset-[3px]">{txt}</button> : txt);
  return (
    <div className={`flex min-w-[320px] flex-[2_1_560px] flex-col p-4 break-inside-avoid ${CARD}`}>
      <div className="mb-2 flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="text-sm font-semibold text-slate-800">Trend: new {noun} per month</h3>
          <p className="mt-0.5 text-[11px] leading-snug text-slate-500">
            Last {periodBtn(String(pts.length), `Open the ${inPeriod} ${noun} of these ${pts.length} months`)} months, by {labelize(trend.column).toLowerCase()}.
          </p>
        </div>
        <div className="flex gap-5 text-right">
          <div>
            <div className="text-[18px] font-bold leading-none tabular-nums text-slate-800">{periodBtn(inPeriod.toLocaleString('en-US'), `Open the ${inPeriod} ${noun} of the period`)}</div>
            <div className="mt-1 text-[10px] font-semibold uppercase tracking-wide text-slate-500">in period</div>
          </div>
          <div>
            <div className="text-[18px] font-bold leading-none tabular-nums" style={{ color: delta > 0 ? '#B45309' : delta < 0 ? '#047857' : '#0F172A' }}>
              {/* the change opens the latest month's records (the side that moved) */}
              {pts.length ? <button type="button" title={`The ${last} ${noun} of ${pts[pts.length - 1].label} (against ${prev} the month before)`} onClick={() => ctx.month(trend.column, String(pts[pts.length - 1].month), last)}
                className="cursor-pointer border-0 bg-transparent p-0 font-[inherit] text-inherit underline decoration-dotted underline-offset-[3px]">{delta > 0 ? '+' : ''}{delta.toLocaleString('en-US')}</button> : '0'}
            </div>
            <div className="mt-1 text-[10px] font-semibold uppercase tracking-wide text-slate-500">vs last month</div>
          </div>
        </div>
      </div>
      <div className="h-48 w-full flex-1">
        <ResponsiveContainer width="100%" height="100%">
          <BarChart data={pts} margin={{ top: 6, right: 4, bottom: 0, left: -18 }}>
            <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="#E2E8F0" />
            <XAxis dataKey="label" tick={{ fontSize: 11, fill: '#64748B' }} tickLine={false} axisLine={{ stroke: '#E2E8F0' }} />
            <YAxis allowDecimals={false} tick={{ fontSize: 11, fill: '#64748B' }} tickLine={false} axisLine={false} />
            <RTooltip cursor={{ fill: 'rgba(0,91,150,.06)' }} formatter={(v) => [Number(v).toLocaleString('en-US'), `New ${noun}`]} />
            <Bar dataKey="count" fill="#005B96" radius={[4, 4, 0, 0]} maxBarSize={36} cursor="pointer"
              onClick={(d: any) => { const pt = d?.payload ?? d; if (pt?.month) ctx.month(trend.column, String(pt.month), Number(pt.count) || 0); }} />
          </BarChart>
        </ResponsiveContainer>
      </div>
    </div>
  );
}

function MixSeg({ col, s, total, color }: { col: string; s: Slice; total: number; color: string }) {
  const ctx = useContext(PickCtx);
  const can = ctx.can(col, s.name);
  return (
    <span role={can ? 'button' : undefined} tabIndex={can ? 0 : undefined} data-report-mark={can ? `${col}=${s.name}` : undefined} data-count={s.value}
      title={`${s.name}: ${s.value.toLocaleString('en-US')} (${pct(s.value, total)}%)${can ? '. Click to see the rows.' : ''}`}
      onClick={can ? () => ctx.pick(col, s.name, s.value) : undefined}
      onKeyDown={can ? (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); ctx.pick(col, s.name, s.value); } } : undefined}
      style={{ width: `${(s.value / total) * 100}%`, background: color, cursor: can ? 'pointer' : 'default' }} />
  );
}

// "At a glance": every breakdown as one 100% stacked bar, so the whole mix reads in one card.
function MixCard({ cols, breakdowns }: { cols: string[]; breakdowns: Breakdowns }) {
  return (
    <div className={`flex min-w-[300px] flex-[1_1_340px] flex-col p-4 break-inside-avoid ${CARD}`}>
      <div className="mb-3">
        <h3 className="text-sm font-semibold text-slate-800">At a glance</h3>
        <p className="mt-0.5 text-[11px] leading-snug text-slate-500">Each breakdown as one bar: how the records split.</p>
      </div>
      <ul className="flex flex-1 flex-col justify-around gap-3">
        {cols.map((c) => {
          const data = topSlices(breakdowns[c] ?? []).filter((s) => s.value > 0);
          const total = sumOf(data);
          if (!total) return null;
          const lead = [...data].sort((a, b) => b.value - a.value).slice(0, 3);
          return (
            <li key={c}>
              <div className="mb-1 text-[11.5px] font-semibold text-slate-700">{labelize(c)}</div>
              <div className="flex h-3 w-full overflow-hidden rounded-full bg-slate-100">
                {data.map((s, i) => (
                  <MixSeg key={s.name} col={c} s={s} total={total} color={sliceColor(s, i)} />
                ))}
              </div>
              <div className="mt-1 flex flex-wrap gap-x-3 text-[11px] text-slate-500">
                {lead.map((s) => (
                  <Mark key={s.name} col={c} s={s} className="!w-auto capitalize">
                    {s.name} <b className="font-semibold text-slate-700">{pct(s.value, total)}%</b>
                  </Mark>
                ))}
              </div>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

function PreviewTable({ columns, rows, labels, codes }: { columns: string[]; rows: Record<string, unknown>[]; labels?: Record<string, string>; codes?: boolean }) {
  const timeZone = useWorkspaceTimeZone();
  return (
    <div className={`overflow-hidden ${CARD}`}>
      <div className="flex items-center justify-between border-b border-slate-200 bg-slate-50/70 px-4 py-2.5">
        <h3 className="text-sm font-semibold text-slate-800">Detailed records</h3>
        <span className="text-[11px] tabular-nums text-slate-500">{rows.length.toLocaleString('en-US')} shown</span>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full border-collapse text-[12px]">
          <thead>
            <tr>
              {columns.map((c) => (
                <th key={c} className="whitespace-nowrap border-b border-slate-200 bg-slate-50 px-3 py-2.5 text-left font-semibold text-slate-600">{labels?.[c] ?? labelize(c)}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.length === 0 && (
              <tr><td colSpan={Math.max(1, columns.length)} className="px-3 py-6 text-center text-slate-400">No rows match the selected filters.</td></tr>
            )}
            {rows.map((r, i) => (
              <tr key={i} className={i % 2 ? 'bg-slate-50/60' : 'bg-white'}>
                {columns.map((c) => (
                  <td key={c} className="max-w-[260px] truncate border-t border-slate-100 px-3 py-1.5 text-slate-700">{cellText(r[c], timeZone, c, codes)}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

// Print only the report block: copy it (plus the page's stylesheets) into a hidden iframe and
// print that. shortcut: relies on the app's CSS being re-fetchable by the iframe; if a deploy
// ever inlines styles differently, switch to a dedicated /reports/print route.
function printReport(el: HTMLElement, title: string) {
  const frame = document.createElement('iframe');
  frame.style.cssText = 'position:fixed;right:0;bottom:0;width:0;height:0;border:0';
  document.body.appendChild(frame);
  const doc = frame.contentDocument;
  const win = frame.contentWindow;
  if (!doc || !win) { frame.remove(); return; }
  const styles = Array.from(document.querySelectorAll('link[rel="stylesheet"], style'))
    .map((n) => (n instanceof HTMLLinkElement ? `<link rel="stylesheet" href="${n.href}">` : n.outerHTML))
    .join('');
  const safeTitle = title.replace(/[<>&"]/g, '');
  frame.onload = () => {
    win.focus();
    win.print();
    setTimeout(() => frame.remove(), 1500);
  };
  doc.open();
  doc.write(
    `<!doctype html><html><head><meta charset="utf-8"><title>${safeTitle}</title>${styles}` +
    '<style>@page{size:A4 landscape;margin:10mm}body{background:#fff;margin:0;padding:12px;-webkit-print-color-adjust:exact;print-color-adjust:exact}' +
    'svg{max-width:100%;height:auto}.no-print{display:none!important}.overflow-x-auto{overflow:visible!important}.report-canvas{zoom:1!important}' +
    'tr,.break-inside-avoid{break-inside:avoid}</style></head>' +
    `<body>${el.outerHTML}</body></html>`,
  );
  doc.close();
}

// Global chart-type control (Donut / Bars).
function ModeToggle({ mode, setMode }: { mode: ChartMode; setMode: (m: ChartMode) => void }) {
  const opts: { id: ChartMode; icon: typeof PieIcon; label: string }[] = [
    { id: 'donut', icon: PieIcon, label: 'Donut' },
    { id: 'bars', icon: BarChart3, label: 'Bars' },
  ];
  return (
    <div className="no-print inline-flex overflow-hidden rounded-lg border border-slate-200" role="group" aria-label="Chart style">
      {opts.map((o) => (
        <button key={o.id} onClick={() => setMode(o.id)} title={`${o.label} charts`} aria-pressed={mode === o.id}
          className="inline-flex items-center gap-1 px-2.5 py-1.5 text-[12px] font-medium"
          style={mode === o.id ? { background: 'var(--color-base)', color: '#fff' } : { color: '#64748b' }}>
          <o.icon size={13} /> {o.label}
        </button>
      ))}
    </div>
  );
}

export default function ReportPreview({
  req, filterable, onClose,
}: { req: PreviewRequest; filterable: Record<string, string>; onClose: () => void }) {
  const rootRef = useRef<HTMLDivElement>(null);
  const workspaceTz = useWorkspaceTimeZone();
  const [chartMode, setChartMode] = useState<ChartMode>('donut');
  const [view, setView] = useState<'dashboard' | 'records'>('dashboard');
  const [mark, setMark] = useState<MarkPick | null>(null);

  const { data, isLoading, isError } = useQuery({
    queryKey: ['report-preview', req, filterable],
    queryFn: () => loadPreview(req, filterable),
    staleTime: 0,
  });

  const noun = datasetNoun(req.dataset);
  const kpis = data ? buildKpis(req.dataset, data.total, data.breakdowns, data.cols, noun) : [];
  // An asset report with no row filter covers the register (or the picked assets): its totals open those assets.
  const allCats = !req.assetCategories?.length || ['credential', 'uncredential', 'easm', 'pci'].every((c) => req.assetCategories!.includes(c));   // every category = no category limit
  const assetScope: Filters | null = req.dataset === 'assets' && !req.filters.length && allCats
    ? { scope: 'all', ...(req.assetIds?.length ? { id: req.assetIds.join(',') } : {}) } : null;
  const kpiDrill = (label: string): Filters | null => (!assetScope ? null : label === 'Total assets' ? assetScope : label === 'PCI scope' ? { ...assetScope, pci: '1' } : null);
  const score = data ? coverageScore(req.dataset, data.breakdowns) : null;
  // The richest dimension (>6 distinct values) becomes the dedicated Top-N ranked card; the
  // rest render as breakdown cards — so the two are additive, never the same column twice.
  const rankCol = data
    ? data.cols
        .map((c) => ({ c, n: (data.breakdowns[c] ?? []).filter((s) => s.value > 0).length }))
        .filter((x) => x.n > 6)
        .sort((a, b) => b.n - a.n)[0]?.c ?? null
    : null;
  const gridCols = data ? data.cols.filter((c) => c !== rankCol) : [];
  const when = fmtDateTimeIn(new Date(), workspaceTz);
  // A mark adds one AND-ed filter to the report's own definition. With OR logic that would change the meaning
  // of the report, and "Other" is a remainder of several values: those marks stay plain.
  const andOk = req.logic !== 'OR' || req.filters.length === 0;
  const picker = {
    can: (col: string, name: string) => andOk && !!data && !!data.raws[col] && name in data.raws[col],
    pick: (col: string, name: string, n: number) => { if (data && data.raws[col] && name in data.raws[col]) setMark({ title: `${req.label} · ${labelize(col)}: ${name}`, expect: n, filters: filterFor(col, data.raws[col][name]) }); },
    month: (column: string, ym: string, n: number, toYm?: string) => { if (andOk) setMark({ title: `${req.label} · ${labelize(column)} in ${monthLabel(ym)}${toYm && toYm !== ym ? ` – ${monthLabel(toYm)}` : ''}`, expect: n, filters: monthFilters(column, ym, toYm) }); },
  };

  return (
    <PickCtx.Provider value={picker}>
    <div className="space-y-3">
      {mark && <MarkRows req={req} mark={mark} onClose={() => setMark(null)} />}
      <div className="no-print flex flex-wrap items-center justify-between gap-2">
        <div role="tablist" aria-label="Report view" className="inline-flex overflow-hidden rounded-lg border border-slate-200">
          {([
            { id: 'dashboard', icon: BarChart3, label: 'Dashboard' },
            { id: 'records', icon: Table2, label: `Detailed records${data ? ` (${data.total.toLocaleString('en-US')})` : ''}` },
          ] as const).map((t) => (
            <button
              key={t.id}
              role="tab"
              aria-selected={view === t.id}
              onClick={() => setView(t.id)}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 text-[13px] font-medium"
              style={view === t.id ? { background: 'var(--color-base)', color: '#fff' } : { color: '#64748b' }}
            >
              <t.icon size={14} /> {t.label}
            </button>
          ))}
        </div>
        <div className="flex items-center gap-2">
          {view === 'dashboard' && <ModeToggle mode={chartMode} setMode={setChartMode} />}
          <button
            onClick={() => rootRef.current && printReport(rootRef.current, `${req.label} report`)}
            disabled={!data}
            title="Print this dashboard (or save it as PDF from the print dialog)"
            className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] px-3 py-1.5 text-sm font-medium text-[var(--color-text)] hover:bg-[var(--color-subtle)] disabled:opacity-60"
          >
            <Printer size={14} /> Print
          </button>
          <button onClick={onClose} aria-label="Close preview"
            className="rounded-lg p-1.5 text-[var(--color-muted)] hover:bg-[var(--color-subtle)]"><X size={15} /></button>
        </div>
      </div>

      {isLoading && (
        <div className="flex items-center gap-2 text-sm text-[var(--color-muted)]">
          <Loader2 size={15} className="animate-spin" /> Building preview…
        </div>
      )}
      {isError && (
        <div className="flex items-center gap-2 text-sm text-[var(--color-danger)]">
          <AlertCircle size={15} /> Could not build the preview. Your session may have expired or the server is unavailable — reload the page, then click Update report.
        </div>
      )}

      {data && (
        // Density scale to match the Vulnerability / Inventory dashboards (which render inside a
        // zoom:0.8 wrapper) — otherwise the reporting canvas reads visibly "zoomed in" vs them.
        // Reset to 1 for print (see printReport) so the PDF stays full size.
        <div ref={rootRef} className="report-canvas space-y-4 [zoom:0.8]">
          <SummaryBand req={req} total={data.total} noun={noun} when={when} score={score} views={data.cols.length} scope={assetScope} />
          {view === 'dashboard' && <KpiCards kpis={kpis} drillOf={kpiDrill} />}
          {view === 'dashboard' && (data.trend || data.cols.length > 0) && (
            // Trend + at-a-glance mix share one row; each card grows to fill it.
            <div className="flex flex-wrap items-stretch gap-3">
              {data.trend && <TrendCard trend={data.trend} noun={noun} />}
              {data.cols.length > 0 && <MixCard cols={data.cols} breakdowns={data.breakdowns} />}
            </div>
          )}
          {view === 'dashboard' && data.cols.length > 0 && (
            // Cards grow to fill every row, so no row is ever left half empty.
            <div
              className="flex flex-wrap items-stretch gap-3"
              style={{ '--per-row': perRow(gridCols.length + (rankCol ? 1 : 0)) } as React.CSSProperties}
            >
              {gridCols.map((c) => (
                <BreakdownCard key={c} col={c} slices={data.breakdowns[c] ?? []} noun={noun} mode={chartMode} />
              ))}
              {rankCol && <TopNCard col={rankCol} slices={data.breakdowns[rankCol] ?? []} noun={noun} />}
            </div>
          )}
          {view === 'records' && <PreviewTable columns={req.columns} rows={data.rows} labels={req.labels} codes={isHdDataset(req.dataset)} />}
          {view === 'records' && data.total > data.rows.length && (
            <p className="text-[11px] text-[var(--color-muted)]">
              Showing the first {data.rows.length.toLocaleString('en-US')} of {data.total.toLocaleString('en-US')} rows — download Excel for the full set.
            </p>
          )}
        </div>
      )}
    </div>
    </PickCtx.Provider>
  );
}
