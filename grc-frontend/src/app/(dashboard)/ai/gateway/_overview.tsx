'use client';

/** Start tab: the gateway's two ways (CAIVA's AI / your own key) with their steps, "Health now", then totals against the previous period, traffic split by key / model /
 *  app / user, latency and errors, tokens in vs out, cost, and one table grouped by key, app, user, model or PC.
 *  Clicking a row opens the
 *  request log filtered to it; a PC opens its asset page. */
import type { ReactNode } from 'react';
import { useState } from 'react';
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { Area, AreaChart, CartesianGrid, Tooltip, XAxis, YAxis } from 'recharts';
import {
  AXIS, Chart, CostChart, KpiTile, LATENCY_LEGEND, LatencyErrorChart, Legend, TIP, TOKENS_LEGEND,
  TokensChart, kpis, tickOf, tipLabel,
} from '@/components/ai/charts';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Box, DENSE } from '../../admin/ai-guardrails/_box';
import { QK, errText, getOverview, type GroupBy, type HostRow, type Metric, type Overview, type Range, type SplitBy } from './_api';
import { HealthStrip } from './_health';
import { StartCases } from './_start';
import { Empty, Failed, Loading, Segmented, TD, TH, compact, pct, when } from '@/components/ai/ui';
import { BlockButton, CostTotal, money, useBlocking } from './_parts';
import { BrandLogo } from '@/components/ui/BrandLogo';

export const RANGES = [{ value: '24h', label: '24 h' }, { value: '7d', label: '7 days' }, { value: '30d', label: '30 days' }] as const;
const METRICS = [{ value: 'requests', label: 'Requests' }, { value: 'tokens', label: 'Tokens' }, { value: 'cost', label: 'Cost' }] as const;
const SPLITS = [{ value: 'model', label: 'Model' }, { value: 'account', label: 'Account' }, { value: 'key', label: 'Key' }, { value: 'app', label: 'App' }, { value: 'user', label: 'User' }] as const;
const PALETTE = ['#005B96', '#0EA5E9', '#7C3AED', '#F59E0B', '#10B981'];
const OTHER = '#94A3B8';

const fmtMetric = (m: Metric) => (v: number) => (m === 'cost' ? money(v) : compact(v));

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

/** The traffic's two figures, never added together for a bill (owner 2026-12-14): CAIVA's own model (1A, on CAIVA's
 *  AI usage) and the organization's own AI accounts (1B, billed by its provider). Each opens its request log. */
function AccountSplit({ d, openRequests }: { d: Overview; openRequests: (f: Record<string, string>) => void }) {
  const parts = [
    { account: 'caiva', title: "CAIVA's own model", note: "CAIVA's key: counted on CAIVA's AI usage page", t: d.by_account.caiva },
    { account: 'own', title: 'Your own AI accounts', note: 'Your key: billed by your provider to you, not CAIVA’s usage', t: d.by_account.own },
  ];
  return (
    <div className="grid gap-2 md:grid-cols-2" data-account-split>
      {parts.map((p) => (
        <button key={p.account} type="button" onClick={() => openRequests({ account: p.account })} data-account-total={p.account}
          className={`flex flex-col gap-1 rounded-lg border bg-white px-3 py-2 text-left hover:bg-[#F8FAFC] ${focusRing}`} style={{ borderColor: T.border }}
          title={`Open the requests on ${p.title}`}>
          <span className="text-[11px] font-semibold uppercase tracking-[.04em]" style={{ color: T.muted }}>{p.title}</span>
          <span className="flex flex-wrap items-baseline gap-x-4 gap-y-0.5 text-[13px] tabular-nums" style={{ color: T.text }}>
            <span><b className="text-[17px]">{compact(p.t.requests)}</b> calls</span>
            <span><b>{compact(p.t.tokens_in + p.t.tokens_out)}</b> tokens</span>
            <span><b><CostTotal cost={p.t.cost_usd} unpriced={p.t.unpriced_requests} /></b></span>
          </span>
          <span className="text-[11px]" style={{ color: T.muted }}>{p.note}</span>
        </button>
      ))}
    </div>
  );
}

/** A toolbar group's visible name, so each switch says what it changes. */
function Labeled({ text, children }: { text: string; children: ReactNode }) {
  return <span className="inline-flex items-center gap-1.5"><span className="text-[11px] font-semibold uppercase tracking-[.04em]" style={{ color: T.muted }}>{text}</span>{children}</span>;
}

const GROUPS = [{ value: 'account', label: 'Account' }, { value: 'key', label: 'Key' }, { value: 'app', label: 'App' }, { value: 'user', label: 'User' }, { value: 'model', label: 'Model' }, { value: 'host', label: 'PC' }] as const;
type Row = { rowKey: string; id: string | number | null; label: string; provider?: string | null; requests: number; error_rate: number;
  tokens: number; cost_usd: number; unpriced: number; host?: HostRow };
const RANK: Record<Metric, (r: Row) => number> = { requests: (r) => r.requests, tokens: (r) => r.tokens, cost: (r) => r.cost_usd };

/** The request-log filter for one row of the grouped table; null for "(no key)", "(no user)" and "(no model)",
 *  which the log cannot filter on (an empty filter would open every request). */
function filterOf(group: GroupBy, r: Row): Record<string, string> | null {
  if (group === 'host') return r.host?.id != null ? { host_id: String(r.host.id) } : r.host?.ip ? { q: r.host.ip } : null;
  if (group === 'app') return { app_tag: r.label };
  if (r.id == null || r.id === '') return null;
  if (group === 'key') return { key_id: String(r.id) };
  if (group === 'account') return { account: String(r.id) };
  if (group === 'model') return { model: String(r.id) };
  return { q: String(r.id) };
}

/** The top keys / apps / users / models / PCs in one table, ranked by the chosen measure. */
function GroupTable({ d, metric, openRequests }: { d: Overview; metric: Metric; openRequests: (f: Record<string, string>) => void }) {
  const [group, setGroup] = useState<GroupBy>('account');
  const blocking = useBlocking();
  const host = group === 'host';
  const rows: Row[] = (host
    ? d.by_host.map((h) => ({ rowKey: h.key, id: h.id, label: h.label, requests: h.requests, error_rate: h.error_rate, tokens: h.tokens_in + h.tokens_out, cost_usd: h.cost_usd, unpriced: h.unpriced_requests, host: h }))
    : d.breakdown[group].map((b) => ({ rowKey: String(b.id ?? b.label), id: b.id, label: b.label, provider: b.provider, requests: b.requests, error_rate: b.error_rate, tokens: b.tokens_in + b.tokens_out, cost_usd: b.cost_usd, unpriced: b.unpriced_requests }))
  ).sort((a, b) => RANK[metric](b) - RANK[metric](a) || b.requests - a.requests);
  const what = GROUPS.find((g) => g.value === group)?.label ?? 'Key';
  const name = (r: Row) => {
    const f = filterOf(group, r);
    if (!f) return <span className="block truncate font-semibold" style={{ color: T.ink2 }}>{r.label}</span>;
    return (
      <button type="button" onClick={() => openRequests(f)} title={`Open the requests of ${r.label}`}
        className={`flex max-w-full items-center gap-1.5 text-left font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>
        {group === 'model' && <BrandLogo kind="model" id={r.label} name={r.label} size={16} decorative />}<span className="truncate">{r.label}</span>
      </button>
    );
  };
  return (
    <Box title={host ? 'By PC' : `Top ${what.toLowerCase()}s`} sub={host ? 'The machine each call came from: an inventory asset, else its address.' : undefined}
      right={<span className="inline-flex items-center gap-1.5"><span className="text-[11px] font-semibold uppercase tracking-[.04em]" style={{ color: T.muted }}>Group by</span>
        <Segmented label="Group the table by" value={group} options={GROUPS} onChange={setGroup} /></span>} data-group-table={group}>
      {!rows.length ? <p className="px-4 py-5 text-[12px]" style={{ color: T.muted }}>No requests in this range.</p> : (
        <div className="overflow-x-auto">
          <table className={`w-full table-fixed border-collapse ${DENSE} ${host ? 'min-w-[860px]' : ''}`}>
            <colgroup>
              <col />{host && <><col style={{ width: 120 }} /><col style={{ width: 64 }} /><col style={{ width: 64 }} /></>}
              <col style={{ width: 72 }} /><col style={{ width: 64 }} /><col style={{ width: 80 }} /><col style={{ width: 80 }} />{host && <col style={{ width: 120 }} />}
            </colgroup>
            <thead>
              <tr>
                <th className={TH}>{host ? 'PC / server' : what}</th>
                {host && <><th className={TH}>Address</th><th className={`${TH} text-right`}>Users</th><th className={`${TH} text-right`}>Keys</th></>}
                <th className={`${TH} text-right`}>Calls</th><th className={`${TH} text-right`}>Errors</th><th className={`${TH} text-right`}>Tokens</th>
                <th className={`${TH} text-right`}>Cost</th>{host && <th className={TH}>Last seen</th>}
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.rowKey} className="border-b border-[#EEF1F4] last:border-0" data-group-row>
                  <td className={TD}>
                    {host && r.host?.id != null ? (
                      <span className="flex min-w-0 items-center gap-2">
                        <Link href={`/assets/${r.host.id}`} title={`Open the asset ${r.label}`} className={`truncate font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>{r.label}</Link>
                        <button type="button" onClick={() => openRequests(filterOf(group, r) ?? {})} className={`shrink-0 text-[11px] hover:underline ${focusRing}`} style={{ color: T.muted }}
                          aria-label={`Open the requests from ${r.label}`}>requests</button>
                        <BlockButton b={blocking} ip={r.host.ip} hostId={r.host.id} name={r.label} small />
                      </span>
                    ) : host ? (
                      <span className="flex min-w-0 items-center gap-2">
                        <span className="truncate font-semibold" style={{ color: T.ink2 }}>{r.label}</span>
                        {r.host?.ip && <button type="button" onClick={() => openRequests(filterOf(group, r) ?? {})} className={`shrink-0 text-[11px] hover:underline ${focusRing}`} style={{ color: T.muted }}
                          aria-label={`Open the requests from ${r.host.ip}`}>requests</button>}
                        {r.host && <BlockButton b={blocking} ip={r.host.ip} hostId={null} name={r.label} small />}
                      </span>
                    ) : name(r)}
                    {r.provider && <span className="block truncate text-[10.5px]" style={{ color: T.muted }}>{r.provider}</span>}
                  </td>
                  {host && (
                    <>
                      <td className={`${TD} truncate font-mono text-[11.5px]`}>{r.host?.ip ?? <span style={{ color: T.muted }}>not recorded</span>}</td>
                      <td className={`${TD} text-right tabular-nums`}>{compact(r.host?.users)}</td>
                      <td className={`${TD} text-right tabular-nums`}>{compact(r.host?.keys)}</td>
                    </>
                  )}
                  <td className={`${TD} text-right tabular-nums`}>{compact(r.requests)}</td>
                  <td className={`${TD} text-right tabular-nums`} style={{ color: r.error_rate >= 0.05 ? T.danger : undefined }}>{pct(r.error_rate, 0)}</td>
                  <td className={`${TD} text-right tabular-nums`}>{compact(r.tokens)}</td>
                  <td className={`${TD} text-right tabular-nums`} title={r.unpriced ? `${r.unpriced.toLocaleString()} call${r.unpriced === 1 ? '' : 's'} used a model with no price: not in this sum` : undefined}>
                    <CostTotal cost={r.cost_usd} unpriced={r.unpriced} />
                  </td>
                  {host && <td className={`${TD} tabular-nums`}>{when(r.host?.last_seen)}</td>}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Box>
  );
}

type StartView = 'start' | 'traffic';
/** The Start tab opens on the two ways to start; the traffic charts and tables sit one click away. */
const START_VIEWS = [{ value: 'start', label: 'Get started' }, { value: 'traffic', label: 'Traffic' }] as const;

export function OverviewTab({ range, setRange, by, setBy, metric, setMetric, openRequests, goProviders, goKeys, trafficOnly }: {
  trafficOnly?: boolean; range: Range; setRange: (r: Range) => void; by: SplitBy; setBy: (b: SplitBy) => void; metric: Metric; setMetric: (m: Metric) => void;
  openRequests: (f: Record<string, string>) => void; goProviders: () => void; goKeys: () => void;
}) {
  const [view, setView] = useState<StartView>(trafficOnly ? 'traffic' : 'start');
  const q = useQuery({ queryKey: QK.overview(range, by, metric), queryFn: () => getOverview(range, by, metric), refetchInterval: 60_000 });
  const d = q.data;
  const switcher = trafficOnly ? null : <Segmented label="Start page view" value={view} options={START_VIEWS} onChange={setView} />;
  if (view === 'start') {
    return (
      <div className="flex flex-col gap-3 pb-4" data-ai-gateway-overview data-view="start">
        <div>{switcher}</div>
        <StartCases goProviders={goProviders} goKeys={goKeys} />
      </div>
    );
  }
  const controls = (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2" data-overview-controls>
      <Labeled text="Period"><Segmented label="Time range" value={range} options={RANGES} onChange={setRange} /></Labeled>
      <Labeled text="Show"><Segmented label="Measure" value={metric} options={METRICS} onChange={setMetric} /></Labeled>
      <Labeled text="Split by"><Segmented label="Split the chart by" value={by} options={SPLITS} onChange={setBy} /></Labeled>
    </div>
  );
  if (q.isError) return <div className="flex flex-col gap-3"><div>{switcher}</div>{controls}<Failed message={errText(q.error, 'view')} onRetry={() => q.refetch()} /></div>;
  if (!d) return <div className="flex flex-col gap-3"><div>{switcher}</div>{controls}<Loading what="the gateway overview" /></div>;
  const none = d.totals.requests === 0 && d.previous.requests === 0;
  const metricName = METRICS.find((m) => m.value === metric)?.label ?? 'Requests';
  const splitName = SPLITS.find((s) => s.value === by)?.label.toLowerCase() ?? 'model';
  return (
    <div className="flex flex-col gap-3 pb-4" data-ai-gateway-overview data-view="traffic">
      <div>{switcher}</div>
      <HealthStrip openRequests={openRequests} />
      <>
          {controls}
          <div className="grid grid-cols-4 gap-2 xl:grid-cols-7">{kpis(d.totals, d.previous).map((k) => <KpiTile key={k.label} k={k} />)}</div>
          <AccountSplit d={d} openRequests={openRequests} />
          {none ? (
            <Box title="No traffic yet">
              <Empty title="No app has called the gateway in this period.">
                Point an app at the gateway with one of its keys (the code comes with the key). Calls show here within a minute.
              </Empty>
            </Box>
          ) : (
            <>
              <div className="grid min-w-0 gap-3 lg:grid-cols-2">
                <Box title={`${metricName} by ${splitName}`} sub={d.totals.unpriced_requests && metric === 'cost'
                  ? `${d.totals.unpriced_requests.toLocaleString()} requests used a model without a price: set its price in Settings.` : undefined}>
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
                <Box title="Cost over time" sub={!d.totals.cost_usd && d.totals.unpriced_requests > 0 ? 'No price set for the models used in this range' : `${money(d.totals.cost_usd)} in this range${d.totals.unpriced_requests ? ` (${d.totals.unpriced_requests.toLocaleString()} unpriced calls not in it)` : ''}`}>
                  <CostChart timeline={d.timeline} bucket={d.bucket} range={d.range} />
                </Box>
              </div>
              <GroupTable d={d} metric={metric} openRequests={openRequests} />
            </>
          )}
      </>
    </div>
  );
}
