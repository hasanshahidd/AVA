'use client';

/** Overview pieces shared by the customer gateway (/ai/gateway) and CAIVA's own AI calls (/admin/ai-usage): KPI
 *  tiles against the previous period, latency and errors, tokens in vs out, cost over time, and a top-N table. */
import type { ReactNode } from 'react';
import { useMemo, type ReactElement } from 'react';
import { Area, AreaChart, CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { ArrowDownRight, ArrowUpRight } from 'lucide-react';
import { Box, DENSE } from '@/app/(dashboard)/admin/ai-guardrails/_box';
import { T, focusRing, utc } from '@/lib/interactive/tokens';
import { TD, TH, compact, ms, pct, usd } from './ui';

export type Totals = {
  requests: number; errors: number; blocked: number; error_rate: number; tokens_in: number; tokens_out: number;
  cost_usd: number; unpriced_requests: number; p50_ms: number | null; p95_ms: number | null;
  rpm_avg?: number; rpm_peak?: number;
};

/** The Cost tile: "no price set" when nothing priced was spent but some calls had an unpriced model, "< $0.0001" for a real but tiny cost (never "$0.0000"). */
const costTile = (t: Totals) =>
  !t.cost_usd && t.unpriced_requests > 0 ? 'no price set' : t.cost_usd > 0 && t.cost_usd < 0.0001 ? '< $0.0001' : usd(t.cost_usd);

export type Point = Totals & { t: string };
export type Breakdown = Totals & { id: string | number | null; label: string; provider?: string | null };
export type Bucket = 'hour' | 'day';
export type Kpi = { label: string; value: string; now: number | null; before: number | null; goodUp: boolean | null; hint?: string; sub?: string };

export const IN_C = '#005B96';
export const OUT_C = '#0EA5E9';
export const AXIS = { fontSize: 11, fill: '#64748B' };
export const TIP = { fontSize: 12, borderRadius: 8 };

function delta(now: number | null, before: number | null) {
  if (now == null || before == null || before === 0) return null;
  return (now - before) / before;
}

export function KpiTile({ k }: { k: Kpi }) {
  const d = delta(k.now, k.before);
  const good = d == null || d === 0 || k.goodUp == null ? null : (d > 0) === k.goodUp;
  return (
    <div className="flex min-w-0 flex-col gap-0.5 rounded-xl border bg-white px-3 py-2" style={{ borderColor: T.border }} data-kpi={k.label} title={k.hint}>
      <span className="truncate text-[11px] font-semibold uppercase tracking-[.04em]" style={{ color: T.muted }}>{k.label}</span>
      <span className="truncate text-[19px] font-bold leading-tight tabular-nums" style={{ color: T.text }}>{k.value}</span>
      <span className="flex min-w-0 items-center gap-0.5 text-[11px] leading-snug tabular-nums" style={{ color: good == null ? T.muted : good ? T.success : T.danger }}>
        {k.sub ?? (d == null ? 'no earlier data' : <>{d > 0 ? <ArrowUpRight size={12} aria-hidden /> : <ArrowDownRight size={12} aria-hidden />}
          {Math.abs(d * 100).toFixed(d !== 0 && Math.abs(d) < 0.1 ? 1 : 0)}% vs previous</>)}
      </span>
    </div>
  );
}

/** The seven headline tiles; noun names what is counted ("Requests", "Calls"). */
export function kpis(t: Totals, p: Totals, noun = 'Requests'): Kpi[] {
  const rpm = t.rpm_avg ?? 0;
  const lower = noun.toLowerCase();
  return [
    { label: noun, value: compact(t.requests), now: t.requests, before: p.requests, goodUp: null },
    { label: `${noun} / min`, value: rpm >= 10 ? compact(Math.round(rpm)) : rpm.toFixed(rpm ? 2 : 0), now: null, before: null, goodUp: null,
      sub: `peak ${compact(t.rpm_peak ?? 0)} in one minute`, hint: 'Average over the range; the peak is the busiest single minute' },
    { label: 'Error rate', value: pct(t.error_rate), now: t.error_rate, before: p.error_rate, goodUp: false,
      hint: `${t.errors.toLocaleString()} errors, ${t.blocked.toLocaleString()} blocked by guardrails` },
    { label: 'Latency p50', value: ms(t.p50_ms), now: t.p50_ms, before: p.p50_ms, goodUp: false },
    { label: 'Latency p95', value: ms(t.p95_ms), now: t.p95_ms, before: p.p95_ms, goodUp: false },
    { label: 'Tokens', value: compact(t.tokens_in + t.tokens_out), now: t.tokens_in + t.tokens_out, before: p.tokens_in + p.tokens_out,
      goodUp: null, hint: `${t.tokens_in.toLocaleString()} in, ${t.tokens_out.toLocaleString()} out` },
    { label: 'Cost', value: costTile(t), now: t.cost_usd, before: p.cost_usd, goodUp: false,
      hint: t.unpriced_requests ? `${t.unpriced_requests.toLocaleString()} ${lower} used a model without a price and are not in this sum` : undefined },
  ];
}

export const tickOf = (bucket: Bucket, range: string) => (v: string) => {
  const d = utc(v);
  if (!d) return '';
  return bucket === 'day' || range === '7d'
    ? d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
    : d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
};
export const tipLabel = (v: unknown) => utc(String(v))?.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) ?? '';

export function Chart({ name, children }: { name: string; children: ReactElement }) {
  return <div className="h-[180px] min-w-0 px-1 pb-2" data-chart={name}><ResponsiveContainer width="100%" height="100%">{children}</ResponsiveContainer></div>;
}

export function Legend({ items }: { items: { label: string; color: string; dashed?: boolean }[] }) {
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

type Series = { timeline: Point[]; bucket: Bucket; range: string };

export const LATENCY_LEGEND = [{ label: 'p95 latency', color: '#005B96' }, { label: 'p50 latency', color: '#0EA5E9', dashed: true }, { label: 'Error rate', color: '#B91C1C' }];

export function LatencyErrorChart({ timeline, bucket, range }: Series) {
  const data = useMemo(() => timeline.map((p) => ({ t: p.t, p95: p.p95_ms, p50: p.p50_ms, err: p.requests ? +(p.error_rate * 100).toFixed(2) : null })), [timeline]);
  // Traffic in a single bucket gives a line of one point, which draws nothing: show the points then.
  const dot = data.filter((p) => p.err != null).length < 2 ? { r: 3 } : false;
  return (
    <Chart name="health">
      <LineChart data={data} margin={{ top: 8, right: 4, bottom: 0, left: 0 }}>
        <CartesianGrid stroke="#EEF1F5" vertical={false} />
        <XAxis dataKey="t" tick={AXIS} tickLine={false} axisLine={false} tickFormatter={tickOf(bucket, range)} minTickGap={28} />
        <YAxis yAxisId="ms" tick={AXIS} tickLine={false} axisLine={false} width={48} tickFormatter={(v) => ms(Number(v))} />
        <YAxis yAxisId="pct" orientation="right" tick={AXIS} tickLine={false} axisLine={false} width={34} tickFormatter={(v) => `${v}%`} domain={[0, 'auto']} />
        <Tooltip labelFormatter={tipLabel} contentStyle={TIP} formatter={(v, n) => (n === 'Error rate' ? [`${v}%`, n] : [ms(Number(v)), String(n)])} />
        <Line yAxisId="ms" type="monotone" dataKey="p95" name="p95 latency" stroke="#005B96" strokeWidth={1.75} dot={dot} connectNulls isAnimationActive={false} />
        <Line yAxisId="ms" type="monotone" dataKey="p50" name="p50 latency" stroke="#0EA5E9" strokeWidth={1.5} strokeDasharray="4 3" dot={dot} connectNulls isAnimationActive={false} />
        <Line yAxisId="pct" type="monotone" dataKey="err" name="Error rate" stroke="#B91C1C" strokeWidth={1.5} dot={dot} connectNulls isAnimationActive={false} />
      </LineChart>
    </Chart>
  );
}

export const TOKENS_LEGEND = [{ label: 'Tokens in (prompt)', color: IN_C }, { label: 'Tokens out (reply)', color: OUT_C }];

export function TokensChart({ timeline, bucket, range }: Series) {
  return (
    <Chart name="tokens">
      <AreaChart data={timeline} margin={{ top: 8, right: 12, bottom: 0, left: 0 }}>
        <CartesianGrid stroke="#EEF1F5" vertical={false} />
        <XAxis dataKey="t" tick={AXIS} tickLine={false} axisLine={false} tickFormatter={tickOf(bucket, range)} minTickGap={28} />
        <YAxis tick={AXIS} tickLine={false} axisLine={false} width={44} tickFormatter={(v) => compact(Number(v))} />
        <Tooltip labelFormatter={tipLabel} contentStyle={TIP} formatter={(v, n) => [compact(Number(v)), String(n)]} />
        <Area type="monotone" dataKey="tokens_in" name="Tokens in (prompt)" stroke={IN_C} fill={IN_C} fillOpacity={0.16} strokeWidth={1.5} isAnimationActive={false} />
        <Area type="monotone" dataKey="tokens_out" name="Tokens out (reply)" stroke={OUT_C} fill={OUT_C} fillOpacity={0.16} strokeWidth={1.5} isAnimationActive={false} />
      </AreaChart>
    </Chart>
  );
}

export function CostChart({ timeline, bucket, range }: Series) {
  return (
    <Chart name="cost">
      <AreaChart data={timeline} margin={{ top: 8, right: 12, bottom: 0, left: 0 }}>
        <CartesianGrid stroke="#EEF1F5" vertical={false} />
        <XAxis dataKey="t" tick={AXIS} tickLine={false} axisLine={false} tickFormatter={tickOf(bucket, range)} minTickGap={28} />
        <YAxis tick={AXIS} tickLine={false} axisLine={false} width={52} tickFormatter={(v) => usd(Number(v))} />
        <Tooltip labelFormatter={tipLabel} contentStyle={TIP} formatter={(v) => [usd(Number(v)), 'Cost']} />
        <Area type="monotone" dataKey="cost_usd" name="Cost" stroke="#7C3AED" fill="#7C3AED" fillOpacity={0.14} strokeWidth={1.5} isAnimationActive={false} />
      </AreaChart>
    </Chart>
  );
}

/** A top-N table (name, calls, tokens, cost); clicking a name opens the log filtered to it. */
export function BreakdownTable({ title, rows, onPick, what = 'requests', mark }: {
  title: string; rows: Breakdown[]; onPick: (r: Breakdown) => void; what?: string; mark?: (r: Breakdown) => ReactNode;
}) {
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
                  <button type="button" onClick={() => onPick(r)} title={`Open the ${what} of ${r.label}`}
                    className={`flex max-w-full items-center gap-1.5 text-left font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>{mark?.(r)}<span className="truncate">{r.label}</span></button>
                  {r.provider && <span className="block truncate text-[10.5px]" style={{ color: T.muted }}>{r.provider}</span>}
                </td>
                <td className={`${TD} text-right tabular-nums`} title={`${pct(r.error_rate, 0)} errors`}>{compact(r.requests)}</td>
                <td className={`${TD} text-right tabular-nums`}>{compact(r.tokens_in + r.tokens_out)}</td>
                <td className={`${TD} text-right tabular-nums`}>{usd(r.cost_usd)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : <p className="px-4 py-5 text-[12px]" style={{ color: T.muted }}>No {what} in this range.</p>}
    </Box>
  );
}
