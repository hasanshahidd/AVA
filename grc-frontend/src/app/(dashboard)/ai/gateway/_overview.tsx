'use client';

/** Overview tab: totals against the previous period, traffic split by key / model / app / user, latency and
 *  errors, tokens in vs out, cost, the top keys / apps / users / models, the slowest requests and recent errors.
 *  Clicking a row opens the request log filtered to it, or the request itself. */
import { useMemo, type ReactElement } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Area, AreaChart, CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { ArrowDownRight, ArrowUpRight } from 'lucide-react';
import { T, focusRing, utc } from '@/lib/interactive/tokens';
import { Box, DENSE } from '../../admin/ai-guardrails/_box';
import {
  QK, errText, errorLabel, getOverview, type Breakdown, type Metric, type Overview, type Range, type RequestRow,
  type SplitBy, type Totals,
} from './_api';
import { Empty, Failed, Loading, OutcomeChip, Segmented, TD, TH, compact, ms, pct, usd, when } from './_ui';

export const RANGES = [{ value: '24h', label: '24 h' }, { value: '7d', label: '7 days' }, { value: '30d', label: '30 days' }] as const;
const METRICS = [{ value: 'requests', label: 'Requests' }, { value: 'tokens', label: 'Tokens' }, { value: 'cost', label: 'Cost' }] as const;
const SPLITS = [{ value: 'model', label: 'Model' }, { value: 'key', label: 'Key' }, { value: 'app', label: 'App' }, { value: 'user', label: 'User' }] as const;
const PALETTE = ['#005B96', '#0EA5E9', '#7C3AED', '#F59E0B', '#10B981'];
const OTHER = '#94A3B8';
const IN_C = '#005B96';
const OUT_C = '#0EA5E9';
const AXIS = { fontSize: 11, fill: '#64748B' };
const TIP = { fontSize: 12, borderRadius: 8 };

type Kpi = { label: string; value: string; now: number | null; before: number | null; goodUp: boolean | null; hint?: string; sub?: string };

function delta(now: number | null, before: number | null) {
  if (now == null || before == null || before === 0) return null;
  return (now - before) / before;
}

function KpiTile({ k }: { k: Kpi }) {
  const d = delta(k.now, k.before);
  const good = d == null || d === 0 || k.goodUp == null ? null : (d > 0) === k.goodUp;
  return (
    <div className="flex min-w-0 flex-col gap-0.5 rounded-xl border bg-white px-3 py-2" style={{ borderColor: T.border }} data-kpi={k.label} title={k.hint}>
      <span className="truncate text-[11px] font-semibold uppercase tracking-[.04em]" style={{ color: T.muted }}>{k.label}</span>
      <span className="truncate text-[19px] font-bold leading-tight tabular-nums" style={{ color: T.text }}>{k.value}</span>
      <span className="flex items-center gap-0.5 truncate text-[11px] tabular-nums" style={{ color: good == null ? T.muted : good ? T.success : T.danger }}>
        {k.sub ?? (d == null ? 'no earlier data' : <>{d > 0 ? <ArrowUpRight size={12} aria-hidden /> : <ArrowDownRight size={12} aria-hidden />}
          {Math.abs(d * 100).toFixed(d !== 0 && Math.abs(d) < 0.1 ? 1 : 0)}% vs previous</>)}
      </span>
    </div>
  );
}

function kpis(t: Totals, p: Totals): Kpi[] {
  const rpm = t.rpm_avg ?? 0;
  return [
    { label: 'Requests', value: compact(t.requests), now: t.requests, before: p.requests, goodUp: null },
    { label: 'Requests / min', value: rpm >= 10 ? compact(Math.round(rpm)) : rpm.toFixed(rpm ? 2 : 0), now: null, before: null, goodUp: null,
      sub: `peak ${compact(t.rpm_peak ?? 0)} in one minute`, hint: 'Average over the range; the peak is the busiest single minute' },
    { label: 'Error rate', value: pct(t.error_rate), now: t.error_rate, before: p.error_rate, goodUp: false,
      hint: `${t.errors.toLocaleString()} errors, ${t.blocked.toLocaleString()} blocked by guardrails` },
    { label: 'Latency p50', value: ms(t.p50_ms), now: t.p50_ms, before: p.p50_ms, goodUp: false },
    { label: 'Latency p95', value: ms(t.p95_ms), now: t.p95_ms, before: p.p95_ms, goodUp: false },
    { label: 'Tokens', value: compact(t.tokens_in + t.tokens_out), now: t.tokens_in + t.tokens_out, before: p.tokens_in + p.tokens_out,
      goodUp: null, hint: `${t.tokens_in.toLocaleString()} in, ${t.tokens_out.toLocaleString()} out` },
    { label: 'Cost', value: usd(t.cost_usd), now: t.cost_usd, before: p.cost_usd, goodUp: false,
      hint: t.unpriced_requests ? `${t.unpriced_requests.toLocaleString()} requests used a model without a price and are not in this sum` : undefined },
  ];
}

const tickOf = (bucket: 'hour' | 'day', range: Range) => (v: string) => {
  const d = utc(v);
  if (!d) return '';
  return bucket === 'day' || range === '7d'
    ? d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
    : d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
};
const tipLabel = (v: unknown) => utc(String(v))?.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) ?? '';
const fmtMetric = (m: Metric) => (v: number) => (m === 'cost' ? usd(v) : compact(v));

function Chart({ name, children }: { name: string; children: ReactElement }) {
  return <div className="h-[180px] min-w-0 px-1 pb-2" data-chart={name}><ResponsiveContainer width="100%" height="100%">{children}</ResponsiveContainer></div>;
}

function Legend({ items }: { items: { label: string; color: string; dashed?: boolean }[] }) {
  return (
    <ul className="flex flex-wrap gap-x-3 gap-y-1 px-4 pt-2 text-[11.5px]" style={{ color: T.ink2 }}>
      {items.map((i) => (
        <li key={i.label} className="flex min-w-0 items-center gap-1.5">
          <span className="h-0.5 w-3.5 shrink-0 rounded" style={{ background: i.dashed ? `repeating-linear-gradient(90deg, ${i.color} 0 3px, transparent 3px 5px)` : i.color }} aria-hidden />
          <span className="max-w-[160px] truncate" title={i.label}>{i.label}</span>
        </li>
      ))}
    </ul>
  );
}

function TrafficChart({ d, metric }: { d: Overview; metric: Metric }) {
  const split = d.split;
  if (!split) return null;
  const color = (g: string, i: number) => (g === 'Other' ? OTHER : PALETTE[i % PALETTE.length]);
  return (
    <Chart name="traffic">
      <AreaChart data={split.timeline} margin={{ top: 8, right: 12, bottom: 0, left: 0 }}>
        <CartesianGrid stroke="#EEF1F5" vertical={false} />
        <XAxis dataKey="t" tick={AXIS} tickLine={false} axisLine={false} tickFormatter={tickOf(d.bucket, d.range)} minTickGap={28} />
        <YAxis tick={AXIS} tickLine={false} axisLine={false} width={44} tickFormatter={fmtMetric(metric)} allowDecimals={metric === 'cost'} />
        <Tooltip labelFormatter={tipLabel} formatter={(v, n) => [fmtMetric(metric)(Number(v)), String(n)]} contentStyle={TIP} />
        {split.groups.map((g, i) => (
          <Area key={g} type="monotone" dataKey={g} stackId="1" stroke={color(g, i)} fill={color(g, i)} fillOpacity={0.18} strokeWidth={1.5} isAnimationActive={false} />
        ))}
      </AreaChart>
    </Chart>
  );
}

function HealthChart({ d }: { d: Overview }) {
  const data = useMemo(() => d.timeline.map((p) => ({ t: p.t, p95: p.p95_ms, p50: p.p50_ms, err: p.requests ? +(p.error_rate * 100).toFixed(2) : null })), [d.timeline]);
  return (
    <Chart name="health">
      <LineChart data={data} margin={{ top: 8, right: 4, bottom: 0, left: 0 }}>
        <CartesianGrid stroke="#EEF1F5" vertical={false} />
        <XAxis dataKey="t" tick={AXIS} tickLine={false} axisLine={false} tickFormatter={tickOf(d.bucket, d.range)} minTickGap={28} />
        <YAxis yAxisId="ms" tick={AXIS} tickLine={false} axisLine={false} width={48} tickFormatter={(v) => ms(Number(v))} />
        <YAxis yAxisId="pct" orientation="right" tick={AXIS} tickLine={false} axisLine={false} width={34} tickFormatter={(v) => `${v}%`} domain={[0, 'auto']} />
        <Tooltip labelFormatter={tipLabel} contentStyle={TIP} formatter={(v, n) => (n === 'Error rate' ? [`${v}%`, n] : [ms(Number(v)), String(n)])} />
        <Line yAxisId="ms" type="monotone" dataKey="p95" name="p95 latency" stroke="#005B96" strokeWidth={1.75} dot={false} connectNulls isAnimationActive={false} />
        <Line yAxisId="ms" type="monotone" dataKey="p50" name="p50 latency" stroke="#0EA5E9" strokeWidth={1.5} strokeDasharray="4 3" dot={false} connectNulls isAnimationActive={false} />
        <Line yAxisId="pct" type="monotone" dataKey="err" name="Error rate" stroke="#B91C1C" strokeWidth={1.5} dot={false} connectNulls isAnimationActive={false} />
      </LineChart>
    </Chart>
  );
}

function TokensChart({ d }: { d: Overview }) {
  return (
    <Chart name="tokens">
      <AreaChart data={d.timeline} margin={{ top: 8, right: 12, bottom: 0, left: 0 }}>
        <CartesianGrid stroke="#EEF1F5" vertical={false} />
        <XAxis dataKey="t" tick={AXIS} tickLine={false} axisLine={false} tickFormatter={tickOf(d.bucket, d.range)} minTickGap={28} />
        <YAxis tick={AXIS} tickLine={false} axisLine={false} width={44} tickFormatter={(v) => compact(Number(v))} />
        <Tooltip labelFormatter={tipLabel} contentStyle={TIP} formatter={(v, n) => [compact(Number(v)), String(n)]} />
        <Area type="monotone" dataKey="tokens_in" name="Tokens in (prompt)" stroke={IN_C} fill={IN_C} fillOpacity={0.16} strokeWidth={1.5} isAnimationActive={false} />
        <Area type="monotone" dataKey="tokens_out" name="Tokens out (reply)" stroke={OUT_C} fill={OUT_C} fillOpacity={0.16} strokeWidth={1.5} isAnimationActive={false} />
      </AreaChart>
    </Chart>
  );
}

function CostChart({ d }: { d: Overview }) {
  return (
    <Chart name="cost">
      <AreaChart data={d.timeline} margin={{ top: 8, right: 12, bottom: 0, left: 0 }}>
        <CartesianGrid stroke="#EEF1F5" vertical={false} />
        <XAxis dataKey="t" tick={AXIS} tickLine={false} axisLine={false} tickFormatter={tickOf(d.bucket, d.range)} minTickGap={28} />
        <YAxis tick={AXIS} tickLine={false} axisLine={false} width={52} tickFormatter={(v) => usd(Number(v))} />
        <Tooltip labelFormatter={tipLabel} contentStyle={TIP} formatter={(v) => [usd(Number(v)), 'Cost']} />
        <Area type="monotone" dataKey="cost_usd" name="Cost" stroke="#7C3AED" fill="#7C3AED" fillOpacity={0.14} strokeWidth={1.5} isAnimationActive={false} />
      </AreaChart>
    </Chart>
  );
}

function BreakdownTable({ title, rows, onPick }: { title: string; rows: Breakdown[]; onPick: (r: Breakdown) => void }) {
  return (
    <Box title={title}>
      {rows.length ? (
        <table className={`w-full table-fixed border-collapse ${DENSE}`}>
          <colgroup><col /><col style={{ width: 56 }} /><col style={{ width: 62 }} /><col style={{ width: 62 }} /></colgroup>
          <thead><tr><th className={TH}>Name</th><th className={`${TH} text-right`}>Calls</th><th className={`${TH} text-right`}>Tokens</th><th className={`${TH} text-right`}>Cost</th></tr></thead>
          <tbody>
            {rows.map((r) => (
              <tr key={String(r.id ?? r.label)} className="border-b border-[#EEF1F4] last:border-0">
                <td className={TD}>
                  <button type="button" onClick={() => onPick(r)} title={`Open the requests of ${r.label}`}
                    className={`block max-w-full truncate text-left font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>{r.label}</button>
                  {r.provider && <span className="block truncate text-[10.5px]" style={{ color: T.muted }}>{r.provider}</span>}
                </td>
                <td className={`${TD} text-right tabular-nums`} title={`${pct(r.error_rate, 0)} errors`}>{compact(r.requests)}</td>
                <td className={`${TD} text-right tabular-nums`}>{compact(r.tokens_in + r.tokens_out)}</td>
                <td className={`${TD} text-right tabular-nums`}>{usd(r.cost_usd)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : <p className="px-4 py-5 text-[12px]" style={{ color: T.muted }}>No requests in this range.</p>}
    </Box>
  );
}

function RequestList({ title, rows, empty, onOpen, kind }: {
  title: string; rows: RequestRow[]; empty: string; onOpen: (id: number) => void; kind: 'slow' | 'error';
}) {
  return (
    <Box title={title}>
      {rows.length ? (
        <table className={`w-full table-fixed border-collapse ${DENSE}`}>
          <colgroup><col style={{ width: 126 }} /><col /><col style={{ width: kind === 'slow' ? 76 : 170 }} /></colgroup>
          <thead><tr><th className={TH}>When</th><th className={TH}>Key · route</th><th className={`${TH} ${kind === 'slow' ? 'text-right' : ''}`}>{kind === 'slow' ? 'Latency' : 'Error'}</th></tr></thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id} className="cursor-pointer border-b border-[#EEF1F4] last:border-0 hover:bg-[#F8FAFC]" onClick={() => onOpen(r.id)}>
                <td className={`${TD} tabular-nums`}>
                  <button type="button" onClick={(e) => { e.stopPropagation(); onOpen(r.id); }} aria-label={`Open request ${r.request_id}`}
                    className={`text-left hover:underline ${focusRing}`} style={{ color: T.base }}>{when(r.created_at)}</button>
                </td>
                <td className={`${TD} truncate`} title={`${r.key_name ?? ''} · ${r.route ?? ''}`}>{r.key_name ?? '—'} <span style={{ color: T.muted }}>· {r.route ?? '—'}</span></td>
                <td className={`${TD} ${kind === 'slow' ? 'text-right tabular-nums' : 'truncate'}`}>
                  {kind === 'slow' ? ms(r.latency_ms) : (
                    <span className="inline-flex max-w-full items-center gap-1.5">
                      <OutcomeChip outcome={r.outcome} code={r.status_code} />
                      <span className="truncate" title={errorLabel(r.error_class)}>{errorLabel(r.error_class)}</span>
                    </span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : <p className="px-4 py-5 text-[12px]" style={{ color: T.muted }}>{empty}</p>}
    </Box>
  );
}

export function OverviewTab({ range, setRange, by, setBy, metric, setMetric, openRequests, openRequest, hasRoutes, goRoutes }: {
  range: Range; setRange: (r: Range) => void; by: SplitBy; setBy: (b: SplitBy) => void; metric: Metric; setMetric: (m: Metric) => void;
  openRequests: (f: Record<string, string>) => void; openRequest: (id: number) => void; hasRoutes: boolean | null; goRoutes: () => void;
}) {
  const q = useQuery({ queryKey: QK.overview(range, by, metric), queryFn: () => getOverview(range, by, metric), refetchInterval: 60_000 });
  const d = q.data;
  const controls = (
    <div className="flex flex-wrap items-center gap-2" data-overview-controls>
      <Segmented label="Time range" value={range} options={RANGES} onChange={setRange} />
      <Segmented label="Measure" value={metric} options={METRICS} onChange={setMetric} />
      <Segmented label="Split the chart by" value={by} options={SPLITS} onChange={setBy} />
    </div>
  );
  if (q.isError) return <div className="flex flex-col gap-3">{controls}<Failed message={errText(q.error, 'view')} onRetry={() => q.refetch()} /></div>;
  if (!d) return <div className="flex flex-col gap-3">{controls}<Loading what="the gateway overview" /></div>;
  const none = d.totals.requests === 0 && d.previous.requests === 0;
  const metricName = METRICS.find((m) => m.value === metric)?.label ?? 'Requests';
  const rankBy = metricName.toLowerCase();
  const splitName = SPLITS.find((s) => s.value === by)?.label.toLowerCase() ?? 'model';
  const pick = (dim: SplitBy) => (r: Breakdown) => openRequests(
    dim === 'key' ? { key_id: String(r.id ?? '') } : dim === 'model' ? { model: String(r.id ?? '') }
      : dim === 'user' ? { q: String(r.id ?? '') } : { app_tag: r.label });
  return (
    <div className="flex flex-col gap-3 pb-4" data-ai-gateway-overview>
      {controls}
      <div className="grid grid-cols-4 gap-2 xl:grid-cols-7">{kpis(d.totals, d.previous).map((k) => <KpiTile key={k.label} k={k} />)}</div>
      {none ? (
        <Box title="No traffic yet">
          <Empty title="No app has called the gateway in this period."
            action={hasRoutes === false
              ? <button type="button" onClick={goRoutes} className={`text-[12.5px] font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>Add a route first</button>
              : undefined}>
            Create a key on the Keys tab and point an app at the gateway (Settings → Connect your app). Calls show here within a minute.
          </Empty>
        </Box>
      ) : (
        <>
          <div className="grid min-w-0 gap-3 lg:grid-cols-2">
            <Box title={`${metricName} by ${splitName}`} sub={d.totals.unpriced_requests && metric === 'cost'
              ? `${d.totals.unpriced_requests.toLocaleString()} requests used a model without a price: set prices in Administration → AI model connections.` : undefined}>
              <Legend items={(d.split?.groups ?? []).map((g, i) => ({ label: g, color: g === 'Other' ? OTHER : PALETTE[i % PALETTE.length] }))} />
              <TrafficChart d={d} metric={metric} />
            </Box>
            <Box title="Latency and errors">
              <Legend items={[{ label: 'p95 latency', color: '#005B96' }, { label: 'p50 latency', color: '#0EA5E9', dashed: true }, { label: 'Error rate', color: '#B91C1C' }]} />
              <HealthChart d={d} />
            </Box>
            <Box title="Tokens in vs out">
              <Legend items={[{ label: 'Tokens in (prompt)', color: IN_C }, { label: 'Tokens out (reply)', color: OUT_C }]} />
              <TokensChart d={d} />
            </Box>
            <Box title="Cost over time" sub={`${usd(d.totals.cost_usd)} in this range`}>
              <CostChart d={d} />
            </Box>
          </div>
          <div className="grid min-w-0 gap-3 md:grid-cols-2 xl:grid-cols-4">
            <BreakdownTable title={`Top keys by ${rankBy}`} rows={d.breakdown.key} onPick={pick('key')} />
            <BreakdownTable title={`Top apps by ${rankBy}`} rows={d.breakdown.app} onPick={pick('app')} />
            <BreakdownTable title={`Top users by ${rankBy}`} rows={d.breakdown.user} onPick={pick('user')} />
            <BreakdownTable title={`Top models by ${rankBy}`} rows={d.breakdown.model} onPick={pick('model')} />
          </div>
          <div className="grid min-w-0 gap-3 lg:grid-cols-2">
            <RequestList title="Slowest requests" kind="slow" rows={d.slowest} onOpen={openRequest} empty="No successful requests in this range." />
            <RequestList title="Recent errors" kind="error" rows={d.recent_errors} onOpen={openRequest} empty="No errors in this range." />
          </div>
        </>
      )}
    </div>
  );
}
