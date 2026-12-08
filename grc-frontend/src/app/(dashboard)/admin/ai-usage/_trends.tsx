'use client';

/** Trends tab: CAIVA's own AI calls against the previous period, calls over time, latency and errors, tokens in vs
 *  out, cost, the top features / modules / users / models, the slowest calls and recent errors. A row opens the
 *  call log filtered to it, or the call itself. */
import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Bar, BarChart, CartesianGrid, Tooltip, XAxis, YAxis } from 'recharts';
import {
  AXIS, BreakdownTable, Chart, CostChart, KpiTile, LATENCY_LEGEND, LatencyErrorChart, Legend, TIP, TOKENS_LEGEND,
  TokensChart, kpis, tickOf, tipLabel, type Breakdown,
} from '@/components/ai/charts';
import { Empty, Failed, Loading, OutcomeChip, Segmented, TD, TH, compact, errText, ms, usd, when } from '@/components/ai/ui';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Box, DENSE } from '../ai-guardrails/_box';
import { QK, getOverview, type CallRow, type Dim, type Metric, type Overview, type Range } from './_api';
import { RANGES } from './_requests';

const METRICS = [{ value: 'requests', label: 'Calls' }, { value: 'tokens', label: 'Tokens' }, { value: 'cost', label: 'Cost' }] as const;

function CallsChart({ d }: { d: Overview }) {
  return (
    <Chart name="calls">
      <BarChart data={d.timeline} margin={{ top: 8, right: 12, bottom: 0, left: 0 }}>
        <CartesianGrid stroke="#EEF1F5" vertical={false} />
        <XAxis dataKey="t" tick={AXIS} tickLine={false} axisLine={false} tickFormatter={tickOf(d.bucket, d.range)} minTickGap={28} />
        <YAxis tick={AXIS} tickLine={false} axisLine={false} width={44} tickFormatter={(v) => compact(Number(v))} allowDecimals={false} />
        <Tooltip labelFormatter={tipLabel} contentStyle={TIP}
          formatter={(v, n) => [Number(v).toLocaleString(), n === 'requests' ? 'Calls' : n === 'errors' ? 'Errors' : 'Blocked']} />
        <Bar dataKey="requests" fill="#005B96" isAnimationActive={false} />
        <Bar dataKey="errors" fill="#B91C1C" isAnimationActive={false} />
        <Bar dataKey="blocked" fill="#F59E0B" isAnimationActive={false} />
      </BarChart>
    </Chart>
  );
}

function CallList({ title, rows, empty, onOpen, kind }: {
  title: string; rows: CallRow[]; empty: string; onOpen: (id: number) => void; kind: 'slow' | 'error';
}) {
  return (
    <Box title={title}>
      {rows.length ? (
        <table className={`w-full table-fixed border-collapse ${DENSE}`}>
          <colgroup><col style={{ width: 126 }} /><col /><col style={{ width: kind === 'slow' ? 76 : 170 }} /></colgroup>
          <thead><tr><th className={TH}>When</th><th className={TH}>Feature · model</th><th className={`${TH} ${kind === 'slow' ? 'text-right' : ''}`}>{kind === 'slow' ? 'Latency' : 'Error'}</th></tr></thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id} className="cursor-pointer border-b border-[#EEF1F4] last:border-0 hover:bg-[#F8FAFC]" onClick={() => onOpen(r.id)}>
                <td className={`${TD} tabular-nums`}>
                  <button type="button" onClick={(e) => { e.stopPropagation(); onOpen(r.id); }} aria-label={`Open AI call ${r.id}`}
                    className={`text-left hover:underline ${focusRing}`} style={{ color: T.base }}>{when(r.created_at)}</button>
                </td>
                <td className={`${TD} truncate`} title={`${r.feature_label} · ${r.model ?? ''}`}>{r.feature_label} <span style={{ color: T.muted }}>· {r.model ?? '—'}</span></td>
                <td className={`${TD} ${kind === 'slow' ? 'text-right tabular-nums' : 'truncate'}`}>
                  {kind === 'slow' ? ms(r.latency_ms) : (
                    <span className="inline-flex max-w-full items-center gap-1.5">
                      <OutcomeChip outcome={r.outcome} />
                      <span className="truncate" title={r.error_class ?? undefined}>{r.error_class ?? ''}</span>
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

export function TrendsTab({ openCalls, openCall }: { openCalls: (f: Record<string, string>) => void; openCall: (id: number) => void }) {
  const [range, setRange] = useState<Range>('24h');
  const [metric, setMetric] = useState<Metric>('requests');
  const q = useQuery({ queryKey: QK.overview(range, metric), queryFn: () => getOverview(range, metric), refetchInterval: 60_000 });
  const d = q.data;
  const controls = (
    <div className="flex flex-wrap items-center gap-2" data-trend-controls>
      <Segmented label="Time range" value={range} options={RANGES} onChange={setRange} />
      <Segmented label="Rank the top lists by" value={metric} options={METRICS} onChange={setMetric} />
    </div>
  );
  if (q.isError) return <div className="flex flex-col gap-3">{controls}<Failed message={errText(q.error, 'view')} onRetry={() => q.refetch()} /></div>;
  if (!d) return <div className="flex flex-col gap-3">{controls}<Loading what="the AI call trends" /></div>;
  const rankBy = (METRICS.find((m) => m.value === metric)?.label ?? 'Calls').toLowerCase();
  // The user dimension labels calls without a user "(system)", which is also the filter value the server accepts.
  const pick = (dim: Dim) => (r: Breakdown) => openCalls({ range, [dim]: String(r.id ?? (dim === 'user' ? r.label : '')) });
  return (
    <div className="flex flex-col gap-3 pb-4" data-ai-calls-trends>
      {controls}
      <div className="grid grid-cols-4 gap-2 xl:grid-cols-7">{kpis(d.totals, d.previous, 'Calls').map((k) => <KpiTile key={k.label} k={k} />)}</div>
      {d.totals.requests === 0 && d.previous.requests === 0 ? (
        <Box title="No AI calls yet">
          <Empty title="No CAIVA feature has called an AI model in this period.">Calls show here within a minute of a feature using AI.</Empty>
        </Box>
      ) : (
        <>
          <div className="grid min-w-0 gap-3 lg:grid-cols-2">
            <Box title="Calls over time">
              <Legend items={[{ label: 'Calls', color: '#005B96' }, { label: 'Errors', color: '#B91C1C' }, { label: 'Blocked by a guardrail', color: '#F59E0B' }]} />
              <CallsChart d={d} />
            </Box>
            <Box title="Latency and errors">
              <Legend items={LATENCY_LEGEND} />
              <LatencyErrorChart timeline={d.timeline} bucket={d.bucket} range={d.range} />
            </Box>
            <Box title="Tokens in vs out">
              <Legend items={TOKENS_LEGEND} />
              <TokensChart timeline={d.timeline} bucket={d.bucket} range={d.range} />
            </Box>
            <Box title="Cost over time" sub={d.totals.unpriced_requests
              ? `${usd(d.totals.cost_usd)} in this range; ${d.totals.unpriced_requests.toLocaleString()} calls used a model without a price.`
              : `${usd(d.totals.cost_usd)} in this range`}>
              <CostChart timeline={d.timeline} bucket={d.bucket} range={d.range} />
            </Box>
          </div>
          <div className="grid min-w-0 gap-3 md:grid-cols-2 xl:grid-cols-4">
            <BreakdownTable title={`Top features by ${rankBy}`} rows={d.breakdown.feature} onPick={pick('feature')} what="calls" />
            <BreakdownTable title={`Top modules by ${rankBy}`} rows={d.breakdown.module} onPick={pick('module')} what="calls" />
            <BreakdownTable title={`Top users by ${rankBy}`} rows={d.breakdown.user} onPick={pick('user')} what="calls" />
            <BreakdownTable title={`Top models by ${rankBy}`} rows={d.breakdown.model} onPick={pick('model')} what="calls" />
          </div>
          <div className="grid min-w-0 gap-3 lg:grid-cols-2">
            <CallList title="Slowest calls" kind="slow" rows={d.slowest} onOpen={openCall} empty="No successful calls in this range." />
            <CallList title="Recent errors" kind="error" rows={d.recent_errors} onOpen={openCall} empty="No errors in this range." />
          </div>
        </>
      )}
    </div>
  );
}
