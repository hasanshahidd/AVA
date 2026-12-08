'use client';

/** Insights: cards against the previous period, requests and errors over time by source, steps by kind, tokens in
 *  and out, latency percentiles by model, spend and tokens by model and by source, and the data-health checks. Tokens
 *  and cost come from the spans, or from the source's metrics when its spans carry none. */
import { useMemo } from 'react';
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { Area, AreaChart, Bar, BarChart, CartesianGrid, Tooltip, XAxis, YAxis } from 'recharts';
import { T, focusRing } from '@/lib/interactive/tokens';
import { QK, getInsights, type Insights, type Range } from './_api';
import {
  AXIS, Box, Chart, DENSE, Empty, Failed, ItemLinks, KIND_COLOR, KIND_LABEL, KpiTile, Legend, Loading, PALETTE, TD, TH, TIP,
  btn, compact, ms, pct, primary, tickOf, tipLabel, usd, type Kpi,
} from './_ui';

function kpis(d: Insights): Kpi[] {
  const t = d.totals;
  const p = d.previous;
  return [
    { label: 'Traces', value: compact(t.traces), now: t.traces, before: p.traces, goodUp: null, hint: 'One trace = one turn of an agent (or one gateway request)' },
    { label: 'Sessions', value: compact(t.sessions ?? 0), sub: `${compact(d.sources.length)} source${d.sources.length === 1 ? '' : 's'} sending` },
    { label: 'Error rate', value: pct(t.error_rate), now: t.error_rate, before: p.error_rate, goodUp: false, hint: `${t.errors.toLocaleString()} turns with a failed step` },
    { label: 'Latency p50', value: ms(t.p50_ms), now: t.p50_ms, before: p.p50_ms, goodUp: false },
    { label: 'Latency p95', value: ms(t.p95_ms), now: t.p95_ms, before: p.p95_ms, goodUp: false },
    { label: 'Tokens', value: compact(t.tokens), now: t.tokens, before: p.tokens, goodUp: null,
      hint: `${t.tokens_in.toLocaleString()} in, ${t.tokens_out.toLocaleString()} out${t.cache_read ? `, ${t.cache_read.toLocaleString()} read from cache` : ''}` },
    { label: 'Cost', value: usd(t.cost_usd), now: t.cost_usd, before: p.cost_usd, goodUp: false, hint: 'Sent by the tool, else priced from the model price list' },
  ];
}

function ServiceChart({ d, data, name }: { d: Insights; data: Record<string, number | string>[]; name: string }) {
  return (
    <Chart name={name}>
      <AreaChart data={data} margin={{ top: 8, right: 12, bottom: 0, left: 0 }}>
        <CartesianGrid stroke="#EEF1F5" vertical={false} />
        <XAxis dataKey="t" tick={AXIS} tickLine={false} axisLine={false} tickFormatter={tickOf(d.bucket, d.range)} minTickGap={28} />
        <YAxis tick={AXIS} tickLine={false} axisLine={false} width={36} allowDecimals={false} />
        <Tooltip labelFormatter={tipLabel} contentStyle={TIP} />
        {d.timeline.services.map((s, i) => (
          <Area key={s} type="monotone" dataKey={s} stackId="1" stroke={PALETTE[i % PALETTE.length]} fill={PALETTE[i % PALETTE.length]} fillOpacity={0.18} strokeWidth={1.5} isAnimationActive={false} />
        ))}
      </AreaChart>
    </Chart>
  );
}

function StepsChart({ d }: { d: Insights }) {
  return (
    <Chart name="steps">
      <BarChart data={d.timeline.points} margin={{ top: 8, right: 12, bottom: 0, left: 0 }}>
        <CartesianGrid stroke="#EEF1F5" vertical={false} />
        <XAxis dataKey="t" tick={AXIS} tickLine={false} axisLine={false} tickFormatter={tickOf(d.bucket, d.range)} minTickGap={28} />
        <YAxis tick={AXIS} tickLine={false} axisLine={false} width={36} allowDecimals={false} />
        <Tooltip labelFormatter={tipLabel} contentStyle={TIP} />
        {(['invoke_agent', 'chat', 'execute_tool', 'other'] as const).map((k) => (
          <Bar key={k} dataKey={k} name={KIND_LABEL[k]} stackId="k" fill={KIND_COLOR[k]} isAnimationActive={false} />
        ))}
      </BarChart>
    </Chart>
  );
}

function TokensChart({ d }: { d: Insights }) {
  return (
    <Chart name="tokens">
      <AreaChart data={d.timeline.points} margin={{ top: 8, right: 12, bottom: 0, left: 0 }}>
        <CartesianGrid stroke="#EEF1F5" vertical={false} />
        <XAxis dataKey="t" tick={AXIS} tickLine={false} axisLine={false} tickFormatter={tickOf(d.bucket, d.range)} minTickGap={28} />
        <YAxis tick={AXIS} tickLine={false} axisLine={false} width={44} tickFormatter={(v) => compact(Number(v))} />
        <Tooltip labelFormatter={tipLabel} contentStyle={TIP} formatter={(v, n) => [compact(Number(v)), String(n)]} />
        <Area type="monotone" dataKey="tokens_in" name="Tokens in" stroke="#005B96" fill="#005B96" fillOpacity={0.16} strokeWidth={1.5} isAnimationActive={false} />
        <Area type="monotone" dataKey="tokens_out" name="Tokens out" stroke="#0EA5E9" fill="#0EA5E9" fillOpacity={0.16} strokeWidth={1.5} isAnimationActive={false} />
      </AreaChart>
    </Chart>
  );
}

function CostChart({ d }: { d: Insights }) {
  return (
    <Chart name="cost">
      <BarChart data={d.timeline.points} margin={{ top: 8, right: 12, bottom: 0, left: 0 }}>
        <CartesianGrid stroke="#EEF1F5" vertical={false} />
        <XAxis dataKey="t" tick={AXIS} tickLine={false} axisLine={false} tickFormatter={tickOf(d.bucket, d.range)} minTickGap={28} />
        <YAxis tick={AXIS} tickLine={false} axisLine={false} width={48} tickFormatter={(v) => usd(Number(v))} />
        <Tooltip labelFormatter={tipLabel} contentStyle={TIP} formatter={(v) => [usd(Number(v)), 'Cost']} />
        <Bar dataKey="cost_usd" name="Cost" fill="#7C3AED" isAnimationActive={false} />
      </BarChart>
    </Chart>
  );
}

function Health({ d }: { d: Insights }) {
  return (
    <ul className="divide-y" style={{ borderColor: T.line }}>
      {d.health.map((h) => {
        const c = h.pct == null ? T.faint : h.pct === 0 ? T.success : h.pct < 0.2 ? T.warning : T.danger;
        return (
          <li key={h.key} className="flex items-start gap-3 px-4 py-2" data-health={h.key}>
            <span className="w-12 shrink-0 text-right text-[13px] font-bold tabular-nums" style={{ color: c }}>{h.pct == null ? '—' : pct(h.pct, 0)}</span>
            <div className="min-w-0">
              <p className="text-[12.5px] font-semibold" style={{ color: T.text }}>{h.label}</p>
              <p className="text-[11.5px]" style={{ color: T.muted }}>{h.hint}</p>
            </div>
          </li>
        );
      })}
    </ul>
  );
}

export function InsightsTab({ range, sourceId, openSessions, goConnect }: { range: Range; sourceId: number | null; openSessions: () => void; goConnect: () => void }) {
  const q = useQuery({ queryKey: QK.insights(range, sourceId), queryFn: () => getInsights(range, sourceId) });
  const d = q.data;
  const svc = useMemo(() => (d ? d.timeline.services.map((s, i) => ({ label: s, color: PALETTE[i % PALETTE.length] })) : []), [d]);
  if (q.isLoading) return <Loading what="insights" />;
  if (q.isError || !d) return <Failed message="Could not load the insights." onRetry={() => q.refetch()} />;
  if (!d.sources.length && !d.totals.traces) {
    return (
      <Box title="No AI telemetry yet">
        <Empty title="Nothing has been received yet"
          action={<button type="button" className={primary} style={{ background: T.base }} onClick={goConnect}>Connect a tool</button>}>
          Create an ingest key, then point Claude Code, GitHub Copilot, Cursor, an SDK app or an OpenTelemetry Collector at this tenant.
          Requests through the AI gateway appear here as soon as they are made.
        </Empty>
      </Box>
    );
  }
  return (
    <div className="flex flex-col gap-3" data-obs-insights>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 xl:grid-cols-7">{kpis(d).map((k) => <KpiTile key={k.label} k={k} />)}</div>
      <div className="grid gap-3 xl:grid-cols-2">
        <Box title="Requests over time" sub="Traces per source"><Legend items={svc} /><ServiceChart d={d} data={d.timeline.requests_by_service} name="requests" /></Box>
        <Box title="Errors over time" sub="Turns with a failed step, per source"><Legend items={svc} /><ServiceChart d={d} data={d.timeline.errors_by_service} name="errors" /></Box>
        <Box title="Steps over time" sub="Agent invocations, model calls and tool calls">
          <Legend items={(['invoke_agent', 'chat', 'execute_tool', 'other'] as const).map((k) => ({ label: KIND_LABEL[k], color: KIND_COLOR[k] }))} /><StepsChart d={d} />
        </Box>
        <Box title="Tokens over time" sub="Prompt (in) and reply (out)"><Legend items={[{ label: 'Tokens in', color: '#005B96' }, { label: 'Tokens out', color: '#0EA5E9' }]} /><TokensChart d={d} /></Box>
      </div>
      <div className="grid gap-3 xl:grid-cols-2">
        <Box title="Latency by model" sub="Model-call duration percentiles">
          {d.latency_by_model.length ? (
            <table className={`w-full ${DENSE}`}>
              <thead><tr><th className={TH}>Model</th><th className={`${TH} text-right`}>Calls</th><th className={`${TH} text-right`}>p50</th><th className={`${TH} text-right`}>p90</th><th className={`${TH} text-right`}>p95</th><th className={`${TH} text-right`}>p99</th></tr></thead>
              <tbody>{d.latency_by_model.map((r) => (
                <tr key={r.model} className="border-t" style={{ borderColor: T.line }}>
                  <td className={`${TD} max-w-[240px] truncate font-semibold`} title={r.model}>{r.model}</td>
                  <td className={`${TD} text-right tabular-nums`}>{compact(r.calls)}</td>
                  {[r.p50_ms, r.p90_ms, r.p95_ms, r.p99_ms].map((v, i) => <td key={i} className={`${TD} text-right tabular-nums`}>{ms(v)}</td>)}
                </tr>))}</tbody>
            </table>
          ) : <Empty title="No model calls in this range" />}
        </Box>
        <Box title="Spend and tokens by model">
          {d.by_model.length ? (
            <table className={`w-full ${DENSE}`}>
              <thead><tr><th className={TH}>Model</th><th className={`${TH} text-right`}>Calls</th><th className={`${TH} text-right`}>Tokens in</th><th className={`${TH} text-right`}>Tokens out</th><th className={`${TH} text-right`}>Errors</th><th className={`${TH} text-right`}>Cost</th></tr></thead>
              <tbody>{d.by_model.map((r) => (
                <tr key={r.model} className="border-t" style={{ borderColor: T.line }}>
                  <td className={`${TD} max-w-[240px] truncate font-semibold`} title={r.model}>{r.model}</td>
                  <td className={`${TD} text-right tabular-nums`}>{r.spans ? compact(r.spans) : '—'}</td>
                  <td className={`${TD} text-right tabular-nums`}>{compact(r.tokens_in)}</td>
                  <td className={`${TD} text-right tabular-nums`}>{compact(r.tokens_out)}</td>
                  <td className={`${TD} text-right tabular-nums`} style={{ color: r.errors ? T.danger : undefined }}>{compact(r.errors)}</td>
                  <td className={`${TD} text-right tabular-nums`}>{usd(r.cost_usd)}</td>
                </tr>))}</tbody>
            </table>
          ) : <Empty title="No model usage in this range" />}
        </Box>
      </div>
      <div className="grid gap-3 xl:grid-cols-[2fr_1fr]">
        <Box title="By source" sub="Each tool or app sending telemetry, with its AI item and host"
          right={<button type="button" className={btn} style={{ borderColor: T.border }} onClick={openSessions}>Open sessions</button>}>
          <table className={`w-full ${DENSE}`}>
            <thead><tr><th className={TH}>Source</th><th className={TH}>Linked to</th><th className={`${TH} text-right`}>Traces</th><th className={`${TH} text-right`}>Errors</th><th className={`${TH} text-right`}>Tokens</th><th className={`${TH} text-right`}>Cost</th></tr></thead>
            <tbody>{d.by_source.map((r) => (
              <tr key={`${r.source_id ?? 'gw'}`} className="border-t" style={{ borderColor: T.line }}>
                <td className={`${TD} font-semibold`}>
                  {r.source_id ? <Link href={`/ai/observability?tab=sessions&source=${r.source_id}`} className={`hover:underline ${focusRing}`} style={{ color: T.text }}>{r.label}</Link> : r.label}
                </td>
                <td className={TD}><ItemLinks aiItemRef={r.ai_item_ref} hostId={r.host_asset_id} hostName={r.host_name} /></td>
                <td className={`${TD} text-right tabular-nums`}>{compact(r.traces)}</td>
                <td className={`${TD} text-right tabular-nums`} style={{ color: r.errors ? T.danger : undefined }}>{compact(r.errors)}</td>
                <td className={`${TD} text-right tabular-nums`}>{compact(r.tokens)}</td>
                <td className={`${TD} text-right tabular-nums`}>{usd(r.cost_usd)}</td>
              </tr>))}</tbody>
          </table>
          {!d.by_source.length && <Empty title="No traces in this range">Sources that only send metrics count towards tokens and cost above.</Empty>}
        </Box>
        <Box title="Data health" sub="Share of the incoming data missing a field the views need"><Health d={d} /></Box>
      </div>
      <Box title="Cost over time"><CostChart d={d} /></Box>
    </div>
  );
}
