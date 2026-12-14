'use client';

/** Dashboard (was Insights): cards against the previous period (plus Claude Code's active time and CLI sessions when sent), requests
 *  and errors over time by source, steps by kind, tokens and cost over time by model (tokens also in and out), latency
 *  percentiles by model, spend and tokens by model and by source, and the data-health checks. Tokens and cost come
 *  from the spans, or from the source's metrics when its spans carry none. Policy hits (the PC usage rules' hits) close
 *  the page. */
import { useMemo, useState, type CSSProperties } from 'react';
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { Area, AreaChart, Bar, BarChart, CartesianGrid, Tooltip, XAxis, YAxis } from 'recharts';
import { T, focusRing } from '@/lib/interactive/tokens';
import { QK, getInsights, type Filters, type Insights, type Range, type Totals } from './_api';
import { PolicyHits } from './_rules';
import { StillReading, useReadingNote } from './_reading';
import {
  AXIS, Box, Chart, DENSE, Empty, Failed, ItemLinks, KIND_COLOR, KIND_LABEL, KpiTile, Legend, Loading, PALETTE, Segmented, TD, TH, TIP,
  btn, compact, ms, pct, primary, tickOf, tipLabel, usd, type Kpi,
} from './_ui';

const OTHER_COLOR = '#94A3B8';
const TOKEN_VIEWS = [{ value: 'model', label: 'By model' }, { value: 'io', label: 'In / out' }] as const;
type TokenView = (typeof TOKEN_VIEWS)[number]['value'];
type ModelColor = { label: string; color: string };
/** A model name as a data key: a function, as a string key would read the dots in "gpt-4.1" as a path. */
const byName = (name: string) => (row: Record<string, number | string>) => row[name];

/** Seconds as "2 h 05 m", "12 m" or "40 s". */
function hm(s: number): string {
  if (s < 60) return `${Math.round(s)} s`;
  const m = Math.round(s / 60);
  return m < 60 ? `${m} m` : `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, '0')} m`;
}

/** Fields the server may send (newer servers): sources active in the range, calls with no known price, cache writes,
 *  failed answers apart from failed tool steps. Missing: the older fields are used, worded for what they mean. */
type Totals2 = Totals & { sources_active?: number; unpriced_calls?: number; cache_write?: number;
  answer_errors?: number; answer_error_rate?: number; tool_steps?: number; tool_step_errors?: number };

/** More tiles than this in one row leaves each too narrow for its label: they take two rows. */
const ONE_ROW = 8;

function kpis(d: Insights): Kpi[] {
  const t: Totals2 = d.totals;
  const p: Totals2 = d.previous;
  const since = Date.parse(d.from);
  const sending = t.sources_active ?? d.sources.filter((s) => s.last_seen && Date.parse(s.last_seen) >= since).length;
  const cacheR = t.cache_read ?? 0;
  const cacheW = t.cache_write ?? 0;
  const split = t.tool_step_errors != null;
  const activity: Kpi[] = [
    ...(t.active_time_s != null ? [{ label: 'Active time', value: hm(t.active_time_s), now: t.active_time_s, before: p.active_time_s, goodUp: null,
      hint: 'Time people actively used Claude Code (its active-time metric)' }] : []),
    ...(t.cli_sessions != null ? [{ label: 'CLI sessions', value: compact(t.cli_sessions), now: t.cli_sessions, before: p.cli_sessions, goodUp: null,
      hint: 'Claude Code sessions started (its session-count metric)' }] : []),
  ];
  return [
    { label: 'Traces', value: compact(t.traces), now: t.traces, before: p.traces, goodUp: null, hint: 'One trace = one turn of an agent (or one gateway request)' },
    { label: 'Sessions', value: compact(t.sessions ?? 0), sub: `${compact(sending)} source${sending === 1 ? '' : 's'} sending in this range` },
    split
      ? { label: 'Failed answers', value: pct(t.answer_error_rate ?? t.error_rate), now: t.answer_error_rate ?? t.error_rate, before: p.answer_error_rate ?? p.error_rate, goodUp: false,
        hint: `${(t.answer_errors ?? t.errors).toLocaleString()} answers ended in an error` }
      : { label: 'Error turns', value: pct(t.error_rate), now: t.error_rate, before: p.error_rate, goodUp: false,
        hint: `${t.errors.toLocaleString()} turns where a step failed (a failed tool step counts, even when the answer was fine)` },
    ...(split ? [{ label: 'Failed tool steps', value: t.tool_steps ? pct((t.tool_step_errors ?? 0) / t.tool_steps) : '—', goodUp: false,
      sub: `${compact(t.tool_step_errors ?? 0)} of ${compact(t.tool_steps ?? 0)} tool steps`, hint: 'A tool step that failed; the agent often retries and still answers' }] : []),
    { label: 'Latency p50', value: ms(t.p50_ms), now: t.p50_ms, before: p.p50_ms, goodUp: false },
    { label: 'Latency p95', value: ms(t.p95_ms), now: t.p95_ms, before: p.p95_ms, goodUp: false },
    { label: 'Tokens', value: compact(t.tokens), now: t.tokens, before: p.tokens, goodUp: null,
      sub: cacheR || cacheW ? `${compact(t.tokens_in)} fresh · ${compact(cacheR)} cache read${t.cache_write != null ? ` · ${compact(cacheW)} cache write` : ''}` : undefined,
      hint: `${t.tokens_in.toLocaleString()} fresh in, ${t.tokens_out.toLocaleString()} out${cacheR ? `, ${cacheR.toLocaleString()} read from cache` : ''}${cacheW ? `, ${cacheW.toLocaleString()} written to cache` : ''}` },
    { label: 'Cost', value: usd(t.cost_usd), now: t.cost_usd, before: p.cost_usd, goodUp: false,
      sub: `est. at list price${t.unpriced_calls ? ` · ${compact(t.unpriced_calls)} call${t.unpriced_calls === 1 ? '' : 's'} with no price` : ''}`,
      hint: 'Sent by the tool, else priced from the model list price. Discounts and calls to models with no known price are not counted.' },
    ...activity,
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

function TokensChart({ d, view, models }: { d: Insights; view: TokenView; models: ModelColor[] }) {
  return (
    <Chart name="tokens">
      <AreaChart data={view === 'model' ? d.timeline.tokens_by_model : d.timeline.points} margin={{ top: 8, right: 12, bottom: 0, left: 0 }}>
        <CartesianGrid stroke="#EEF1F5" vertical={false} />
        <XAxis dataKey="t" tick={AXIS} tickLine={false} axisLine={false} tickFormatter={tickOf(d.bucket, d.range)} minTickGap={28} />
        <YAxis tick={AXIS} tickLine={false} axisLine={false} width={44} tickFormatter={(v) => compact(Number(v))} />
        <Tooltip labelFormatter={tipLabel} contentStyle={TIP} formatter={(v, n) => [compact(Number(v)), String(n)]} />
        {view === 'model' ? models.map((m) => (
          <Area key={m.label} type="monotone" dataKey={byName(m.label)} name={m.label} stackId="m" stroke={m.color} fill={m.color} fillOpacity={0.18} strokeWidth={1.5} isAnimationActive={false} />
        )) : <>
          <Area type="monotone" dataKey="tokens_in" name="Tokens in" stroke="#005B96" fill="#005B96" fillOpacity={0.16} strokeWidth={1.5} isAnimationActive={false} />
          <Area type="monotone" dataKey="tokens_out" name="Tokens out" stroke="#0EA5E9" fill="#0EA5E9" fillOpacity={0.16} strokeWidth={1.5} isAnimationActive={false} />
        </>}
      </AreaChart>
    </Chart>
  );
}

function CostChart({ d, models }: { d: Insights; models: ModelColor[] }) {
  return (
    <Chart name="cost">
      <BarChart data={d.timeline.cost_by_model} margin={{ top: 8, right: 12, bottom: 0, left: 0 }}>
        <CartesianGrid stroke="#EEF1F5" vertical={false} />
        <XAxis dataKey="t" tick={AXIS} tickLine={false} axisLine={false} tickFormatter={tickOf(d.bucket, d.range)} minTickGap={28} />
        <YAxis tick={AXIS} tickLine={false} axisLine={false} width={48} tickFormatter={(v) => usd(Number(v))} />
        <Tooltip labelFormatter={tipLabel} contentStyle={TIP} formatter={(v, n) => [usd(Number(v)), String(n)]} />
        {models.map((m) => <Bar key={m.label} dataKey={byName(m.label)} name={m.label} stackId="m" fill={m.color} isAnimationActive={false} />)}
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

export function InsightsTab({ range, filters, openSessions, goConnect }: { range: Range; filters: Filters; openSessions: () => void; goConnect: () => void }) {
  const q = useQuery({ queryKey: QK.insights(range, filters), queryFn: () => getInsights(range, filters) });
  const [tokenView, setTokenView] = useState<TokenView>('model');
  const note = useReadingNote(filters);
  const d = q.data;
  const svc = useMemo(() => (d ? d.timeline.services.map((s, i) => ({ label: s, color: PALETTE[i % PALETTE.length] })) : []), [d]);
  // one colour per model, the same in the token and cost charts
  const models = useMemo<ModelColor[]>(() => (d?.timeline.models ?? []).map((m, i) => ({ label: m, color: m === 'Other' ? OTHER_COLOR : PALETTE[i % PALETTE.length] })), [d]);
  if (q.isLoading) return <Loading what="insights" />;
  if (q.isError || !d) return <Failed message="Could not load the insights." onRetry={() => q.refetch()} />;
  if (!d.sources.length && !d.totals.traces) {
    return (
      <Box title="No AI telemetry yet">
        <Empty title="Nothing has been received yet"
          action={<button type="button" className={primary} style={{ background: T.base }} onClick={goConnect}>Set up an app</button>}>
          The CAIVA agent reads the AI apps on the PCs it runs on by itself: nothing to set up. Apps that send their own usage data
          (OpenTelemetry) need an ingest key, in Administration, AI telemetry. Requests through the AI gateway appear here as soon as they are made.
        </Empty>
      </Box>
    );
  }
  if (note && !d.totals.traces && !d.totals.tokens && !d.totals.sessions) {
    return <Box title="Insights"><StillReading note={note} /></Box>;
  }
  const tiles = kpis(d);
  return (
    <div className="flex flex-col gap-3" data-obs-insights>
      {/* equal columns, no holes: up to ONE_ROW tiles in one row from 2xl, else two even rows; two columns on a phone */}
      <div className="grid grid-cols-2 gap-2 sm:[grid-template-columns:repeat(var(--half),minmax(0,1fr))] 2xl:[grid-template-columns:repeat(var(--n),minmax(0,1fr))]"
        style={{ '--n': tiles.length <= ONE_ROW ? tiles.length : Math.ceil(tiles.length / 2), '--half': Math.ceil(tiles.length / 2) } as CSSProperties} data-obs-kpis>
        {tiles.map((k) => <KpiTile key={k.label} k={k} pending={!!note} />)}
      </div>
      <div className="grid gap-3 xl:grid-cols-2">
        <Box title="Requests over time" sub="Traces per source"><Legend items={svc} /><ServiceChart d={d} data={d.timeline.requests_by_service} name="requests" /></Box>
        <Box title="Errors over time" sub="Turns with a failed step, per source"><Legend items={svc} /><ServiceChart d={d} data={d.timeline.errors_by_service} name="errors" /></Box>
        <Box title="Steps over time" sub="Agent invocations, model calls and tool calls">
          <Legend items={(['invoke_agent', 'chat', 'execute_tool', 'other'] as const).map((k) => ({ label: KIND_LABEL[k], color: KIND_COLOR[k] }))} /><StepsChart d={d} />
        </Box>
        <Box title="Tokens over time" sub={tokenView === 'model' ? 'Prompt and reply tokens by model' : 'Prompt (in) and reply (out)'}
          right={<Segmented label="Tokens view" value={tokenView} options={TOKEN_VIEWS} onChange={setTokenView} />}>
          <Legend items={tokenView === 'model' ? models : [{ label: 'Tokens in', color: '#005B96' }, { label: 'Tokens out', color: '#0EA5E9' }]} />
          <TokensChart d={d} view={tokenView} models={models} />
        </Box>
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
      <Box title="Cost over time" sub="By model, estimated at list price"><Legend items={models} /><CostChart d={d} models={models} /></Box>
      <PolicyHits range={range} filters={filters} />
    </div>
  );
}
