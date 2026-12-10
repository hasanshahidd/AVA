'use client';

/** Overview tab: totals against the previous period, traffic split by key / model / app / user, latency and
 *  errors, tokens in vs out, cost, the top keys / apps / users / models, the slowest requests and recent errors.
 *  Clicking a row opens the request log filtered to it, or the request itself. */
import type { ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Area, AreaChart, CartesianGrid, Tooltip, XAxis, YAxis } from 'recharts';
import {
  AXIS, BreakdownTable, Chart, CostChart, KpiTile, LATENCY_LEGEND, LatencyErrorChart, Legend, TIP, TOKENS_LEGEND,
  TokensChart, kpis, tickOf, tipLabel,
} from '@/components/ai/charts';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Box, DENSE } from '../../admin/ai-guardrails/_box';
import { QK, errText, errorLabel, getOverview, type Breakdown, type Metric, type Overview, type Range, type RequestRow, type SplitBy } from './_api';
import { Empty, Failed, Loading, OutcomeChip, Segmented, TD, TH, compact, ms, usd, when } from '@/components/ai/ui';
import { BrandLogo } from '@/components/ui/BrandLogo';

export const RANGES = [{ value: '24h', label: '24 h' }, { value: '7d', label: '7 days' }, { value: '30d', label: '30 days' }] as const;
const METRICS = [{ value: 'requests', label: 'Requests' }, { value: 'tokens', label: 'Tokens' }, { value: 'cost', label: 'Cost' }] as const;
const SPLITS = [{ value: 'model', label: 'Model' }, { value: 'key', label: 'Key' }, { value: 'app', label: 'App' }, { value: 'user', label: 'User' }] as const;
const PALETTE = ['#005B96', '#0EA5E9', '#7C3AED', '#F59E0B', '#10B981'];
const OTHER = '#94A3B8';

const fmtMetric = (m: Metric) => (v: number) => (m === 'cost' ? usd(v) : compact(v));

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

/** A toolbar group's visible name, so each switch says what it changes. */
function Labeled({ text, children }: { text: string; children: ReactNode }) {
  return <span className="inline-flex items-center gap-1.5"><span className="text-[11px] font-semibold uppercase tracking-[.04em]" style={{ color: T.muted }}>{text}</span>{children}</span>;
}

function RequestList({ title, rows, empty, onOpen, kind }: {
  title: string; rows: RequestRow[]; empty: string; onOpen: (id: number) => void; kind: 'slow' | 'error';
}) {
  return (
    <Box title={title}>
      {rows.length ? (
        <table className={`w-full table-fixed border-collapse ${DENSE}`}>
          <colgroup><col style={{ width: 126 }} /><col /><col style={{ width: kind === 'slow' ? 92 : 220 }} /></colgroup>
          <thead><tr><th className={TH}>When</th><th className={TH}>Key · route</th><th className={`${TH} ${kind === 'slow' ? 'text-right' : ''}`}>{kind === 'slow' ? 'Latency' : 'Error'}</th></tr></thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id} className="cursor-pointer border-b border-[#EEF1F4] last:border-0 hover:bg-[#F8FAFC]" onClick={() => onOpen(r.id)}>
                <td className={`${TD} tabular-nums`}>
                  <button type="button" onClick={(e) => { e.stopPropagation(); onOpen(r.id); }} aria-label={`Open request ${r.request_id}`}
                    className={`text-left hover:underline ${focusRing}`} style={{ color: T.base }}>{when(r.created_at)}</button>
                </td>
                <td className={`${TD} truncate`} title={`${r.key_name ?? ''} · ${r.route ?? ''}`}>{r.key_name ?? '—'} <span style={{ color: T.muted }}>· {r.route ?? '—'}</span></td>
                <td className={`${TD} ${kind === 'slow' ? 'whitespace-nowrap text-right tabular-nums' : 'truncate'}`}>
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
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2" data-overview-controls>
      <Labeled text="Period"><Segmented label="Time range" value={range} options={RANGES} onChange={setRange} /></Labeled>
      <Labeled text="Show"><Segmented label="Measure" value={metric} options={METRICS} onChange={setMetric} /></Labeled>
      <Labeled text="Split by"><Segmented label="Split the chart by" value={by} options={SPLITS} onChange={setBy} /></Labeled>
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
              <Legend items={LATENCY_LEGEND} />
              <LatencyErrorChart timeline={d.timeline} bucket={d.bucket} range={d.range} />
            </Box>
            <Box title="Tokens in vs out">
              <Legend items={TOKENS_LEGEND} />
              <TokensChart timeline={d.timeline} bucket={d.bucket} range={d.range} />
            </Box>
            <Box title="Cost over time" sub={`${usd(d.totals.cost_usd)} in this range`}>
              <CostChart timeline={d.timeline} bucket={d.bucket} range={d.range} />
            </Box>
          </div>
          <div className="grid min-w-0 gap-3 md:grid-cols-2">
            <BreakdownTable title={`Top keys by ${rankBy}`} rows={d.breakdown.key} onPick={pick('key')} />
            <BreakdownTable title={`Top apps by ${rankBy}`} rows={d.breakdown.app} onPick={pick('app')} />
            <BreakdownTable title={`Top users by ${rankBy}`} rows={d.breakdown.user} onPick={pick('user')} />
            <BreakdownTable title={`Top models by ${rankBy}`} rows={d.breakdown.model} onPick={pick('model')}
              mark={(r) => <BrandLogo kind="model" id={r.label} name={r.label} size={16} decorative />} />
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
