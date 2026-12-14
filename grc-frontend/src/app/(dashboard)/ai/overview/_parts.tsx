'use client';

/** Pieces of the AI Overview: KPI tiles, panels, clickable breakdown bars and the discovery trend (What is installed),
 *  the hosts list, the evaluation and gateway panels and the recent AI events. Data: GET /ai-inventory/overview (aiApi.ts); the usage parts are in _usage.tsx. */
import type { ReactNode } from 'react';
import Link from 'next/link';
import { Bar, CartesianGrid, ComposedChart, LabelList, Line, ResponsiveContainer, Tooltip, XAxis, YAxis, Area, AreaChart } from 'recharts';
import { ArrowDownRight, ArrowUpRight, type LucideIcon } from 'lucide-react';
import { BrandLogo } from '@/components/ui/BrandLogo';
import { T, focusRing, utc } from '@/lib/interactive/tokens';
import { RiskChip } from '../../assets/_ai/AiAssetPanel';
import { HealthChip, compact, pct, usd } from '../../assets/_ai/AiActivity';
import { fmtWhen, riskBand, type AiOverview, type AiOverviewItem } from '../../assets/_ai/aiApi';

export const MUTED = 'text-[#94A3B8]';
export const LINK = `text-[#005B96] hover:underline ${focusRing}`;
const AXIS = { fontSize: 10.5, fill: '#64748B' };
const TIP = { fontSize: 12, borderRadius: 8 };

/** Change against the previous period of the same length: up / down with the percentage ("new" from zero). bad: the
 *  direction that is bad news (more rule hits, more spend) gets the warning ink; the other direction stays neutral. */
export function Delta({ now, prev, bad }: { now: number; prev: number; bad?: 'up' }) {
  if (!now && !prev) return null;
  const up = now >= prev;
  // past +999% a percentage stops reading: say how many times as much instead
  const txt = !prev ? 'new' : now / prev >= 10 ? `${Math.round(now / prev)}×` : `${Math.abs(Math.round(((now - prev) / prev) * 100))}%`;
  if (now === prev) return <span className="text-[10.5px] text-[#64748B]">same as before</span>;
  const I = up ? ArrowUpRight : ArrowDownRight;
  return (
    <span className="inline-flex items-center gap-px text-[10.5px] font-semibold" style={{ color: bad === 'up' && up ? '#B23A3A' : '#475569' }}
      title={`Previous period: ${prev.toLocaleString()}`}>
      <I className="h-3 w-3" aria-hidden /><span className="sr-only">{up ? 'up' : 'down'} </span>{txt}
    </span>
  );
}

/** A small trend line under a KPI (no axes: the panel charts carry those). */
export function Spark({ values, color = '#257de0' }: { values: number[]; color?: string }) {
  const max = Math.max(...values, 0);
  if (values.length < 2 || !max) return null;
  const w = 100, h = 22;
  const pts = values.map((v, i) => `${((i / (values.length - 1)) * w).toFixed(2)},${(h - 1 - (v / max) * (h - 3)).toFixed(2)}`);
  return (
    <svg viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none" className="mt-0.5 block h-[22px] w-full" aria-hidden>
      <polygon points={`0,${h} ${pts.join(' ')} ${w},${h}`} fill={color} fillOpacity={0.12} />
      <polyline points={pts.join(' ')} fill="none" stroke={color} strokeWidth={1.5} vectorEffect="non-scaling-stroke" strokeLinejoin="round" />
    </svg>
  );
}

/** A KPI: a link (or an in-page button) so the number opens exactly the list behind it. Labels and subtitles wrap
 *  (never clipped or cut with an ellipsis); the grid stretches every tile in a row to the same height. */
export function Kpi({ n, label, sub, tip, icon: I, tone, href, onClick, delta, spark }: {
  n: ReactNode; label: string; sub?: ReactNode; tip: string; icon: LucideIcon; tone?: string; href?: string; onClick?: () => void;
  delta?: ReactNode; spark?: ReactNode;
}) {
  const cls = `flex h-full min-h-[96px] min-w-0 flex-col items-start gap-0.5 rounded-[11px] border border-[#E2E5EC] bg-white px-3 py-2 text-left no-underline transition-colors hover:border-[#9cc0dd] hover:bg-[#FAFCFE] ${focusRing}`;
  const body = (
    <>
      <span className="flex w-full items-start gap-1.5 text-[10.5px] font-semibold uppercase leading-[1.35] tracking-[.04em] text-[#64748B]">
        <I className="mt-px h-3.5 w-3.5 shrink-0" aria-hidden /><span className="min-w-0 break-words">{label}</span>
      </span>
      <span className="mt-1 flex w-full flex-wrap items-baseline gap-x-1.5">
        <b className="whitespace-nowrap text-[22px] font-semibold leading-tight tabular-nums" style={{ color: tone ?? T.text }}>{n}</b>{delta}
      </span>
      {spark}
      {sub && <span className="mt-auto w-full break-words pt-0.5 text-[11px] leading-[1.35] text-[#64748B]">{sub}</span>}
    </>
  );
  const title = `${tip} Click to open the list.`;
  return href
    ? <Link href={href} className={cls} title={title} data-ai-kpi={label}>{body}</Link>
    : <button type="button" onClick={onClick} className={`${cls} cursor-pointer`} title={title} data-ai-kpi={label}>{body}</button>;
}

/** The "View all" link in a panel's header. */
export const ViewAll = ({ href, onClick, label }: { href?: string; onClick?: () => void; label: string }) => {
  const cls = `shrink-0 whitespace-nowrap text-[11.5px] font-semibold ${LINK}`;
  return href ? <Link href={href} className={cls} aria-label={label}>View all</Link>
    : <button type="button" onClick={onClick} className={`cursor-pointer border-0 bg-transparent p-0 ${cls}`} aria-label={label}>View all</button>;
};

/** A titled card. bodyHeight fixes the body's height and scrolls it inside (keyboard-focusable), so a row of cards lines up. */
export function Panel({ title, sub, right, children, id, className = '', bodyHeight }: {
  title: string; sub?: string; right?: ReactNode; children: ReactNode; id?: string; className?: string; bodyHeight?: number;
}) {
  return (
    <section id={id} className={`flex min-w-0 flex-col overflow-hidden rounded-[13px] border border-[#E2E5EC] bg-white ${className}`} data-tile data-tile-title={title} aria-label={title}>
      <header className="flex items-start justify-between gap-2 px-3 pb-1 pt-2">
        <div className="min-w-0">
          <h2 className="m-0 text-[13px] font-bold text-[#0F172A]">{title}</h2>
          {sub && <p className="m-0 text-[11px] text-[#64748B]">{sub}</p>}
        </div>
        {right}
      </header>
      {bodyHeight ? (
        // tabIndex: a scrolling region must be reachable by keyboard
        <div className={`scrollbar-thin min-w-0 overflow-y-auto px-3 pb-2.5 ${focusRing}`} style={{ height: bodyHeight }} tabIndex={0} role="region" aria-label={`${title}, scrollable`}>{children}</div>
      ) : <div className="min-w-0 flex-1 px-3 pb-2.5">{children}</div>}
    </section>
  );
}

export const PanelEmpty = ({ children }: { children: ReactNode }) => <p className={`m-0 py-3 text-[12px] ${MUTED}`}>{children}</p>;

/** Bars as buttons (each filters or opens its list): crisp at any zoom and reachable by keyboard. */
export function Bars({ rows, onPick, active, color = '#005B96', label, mark }: {
  rows: { key: string; label?: string; count: number; sub?: string }[]; onPick: (key: string) => void; active?: string | null; color?: string; label: string;
  /** a logo before each row's name */
  mark?: (key: string) => ReactNode;
}) {
  if (!rows.length) return <PanelEmpty>Nothing found yet.</PanelEmpty>;
  const max = Math.max(...rows.map((r) => r.count), 1);
  return (
    <ul className="m-0 flex list-none flex-col gap-[3px] p-0" aria-label={label}>
      {rows.map((r) => {
        const on = active === r.key;
        return (
          <li key={r.key}>
            <button type="button" onClick={() => onPick(r.key)} aria-pressed={active !== undefined ? on : undefined}
              title={`${r.label ?? r.key}: ${r.count.toLocaleString()}${r.sub ? ` (${r.sub})` : ''}`}
              className={`grid w-full cursor-pointer grid-cols-[minmax(90px,40%)_1fr_auto] items-center gap-2 rounded-[6px] border-0 px-1 py-[2px] text-left text-[11.5px] ${on ? 'bg-[#EFF5FA]' : 'bg-transparent hover:bg-[#F6F8FA]'} ${focusRing}`}>
              <span className={`flex min-w-0 items-center gap-1.5 ${on ? 'font-semibold text-[#005B96]' : 'text-[#334155]'}`}>{mark?.(r.key)}<span className="truncate">{r.label ?? r.key}</span></span>
              <span className="h-[7px] overflow-hidden rounded-full bg-[#EEF1F5]">
                <span className="block h-full rounded-full" style={{ width: `${Math.max((r.count / max) * 100, 3)}%`, background: color }} />
              </span>
              <span className="tabular-nums font-semibold text-[#0F172A]">{r.count.toLocaleString()}{r.sub && <span className="ml-1 font-normal text-[#94A3B8]">{r.sub}</span>}</span>
            </button>
          </li>
        );
      })}
    </ul>
  );
}

const weekTick = (v: string) => utc(v)?.toLocaleDateString(undefined, { month: 'short', day: 'numeric' }) ?? '';

const MIN_WEEKS = 4;
/** The weeks since AI was first recorded (at least MIN_WEEKS): leading empty weeks only squash the chart into a spike. */
export function trendSince(trend: AiOverview['trend']): AiOverview['trend'] {
  const first = trend.findIndex((w) => w.found || w.present || w.removed);
  return first < 0 ? [] : trend.slice(Math.max(0, Math.min(first, trend.length - MIN_WEEKS)));
}

/** AI items found per week and present at each week's end (from first seen / no longer seen). */
export function TrendChart({ trend }: { trend: AiOverview['trend'] }) {
  if (!trend.length) return <PanelEmpty>No discovery dates recorded yet.</PanelEmpty>;
  return (
    <div className="flex h-full min-w-0 flex-col" data-chart="ai-trend" role="img"
      aria-label={`AI items per week over ${trend.length} weeks: ${trend[trend.length - 1]?.present ?? 0} present now, ${trend.reduce((n, w) => n + w.found, 0)} found and ${trend.reduce((n, w) => n + w.removed, 0)} no longer seen in that time`}>
      <div className="min-h-0 flex-1">
      <ResponsiveContainer width="100%" height="100%">
        <ComposedChart data={trend} margin={{ top: 18, right: 8, bottom: 0, left: -12 }}>
          <CartesianGrid stroke="#EEF1F5" vertical={false} />
          <XAxis dataKey="week" tick={AXIS} tickLine={false} axisLine={false} tickFormatter={weekTick} minTickGap={18} />
          <YAxis tick={AXIS} tickLine={false} axisLine={false} allowDecimals={false} width={40} />
          <Tooltip contentStyle={TIP} labelFormatter={(v) => `Week of ${weekTick(String(v))}`} />
          <Bar dataKey="found" name="Found" fill="#7C3AED" radius={[3, 3, 0, 0]} maxBarSize={44} isAnimationActive={false}>
            <LabelList dataKey="found" position="top" style={{ fontSize: 11, fontWeight: 700, fill: '#5B21B6' }} formatter={(v: unknown) => (v ? String(v) : '')} />
          </Bar>
          <Bar dataKey="removed" name="No longer seen" fill="#CBD5E1" radius={[3, 3, 0, 0]} maxBarSize={44} isAnimationActive={false} />
          <Line dataKey="present" name="Present" stroke="#005B96" strokeWidth={2.25} dot={{ r: 3, fill: '#005B96' }} isAnimationActive={false} />
        </ComposedChart>
      </ResponsiveContainer>
      </div>
      {/* a key in words: the bars and the line are different measures */}
      <p className="m-0 flex flex-wrap gap-x-3 pt-1 text-[11px] text-[#475569]" aria-hidden>
        <span><i className="mr-1 inline-block h-2 w-2 rounded-sm bg-[#7C3AED] align-middle" />Found that week</span>
        <span><i className="mr-1 inline-block h-2 w-2 rounded-sm bg-[#CBD5E1] align-middle" />No longer seen</span>
        <span><i className="mr-1 inline-block h-0.5 w-3 bg-[#005B96] align-middle" />Present at week end</span>
      </p>
    </div>
  );
}

/** One AI item as a chip coloured by its risk band: opens the item drawer in place. */
export function ItemChip({ i, onOpen }: { i: AiOverviewItem; onOpen: (id: string) => void }) {
  const b = riskBand(i.risk);
  return (
    <button type="button" onClick={() => onOpen(i.id)} data-ai-open={i.id}
      title={`${i.name}: ${i.category_label}, AI risk ${Math.round(i.risk)} (${b.label})${i.exposed ? ', exposed to the network' : ''}${i.unapproved ? ', not approved' : ''}. Open it.`}
      className={`inline-flex max-w-full cursor-pointer items-center gap-1 rounded-md border px-1.5 py-[1px] text-[11px] font-semibold ${focusRing}`}
      style={{ borderColor: b.bar, background: b.bg, color: b.ink }}>
      <BrandLogo kind="ai" id={i.key} name={i.name} category={i.category} size={14} decorative />
      <span className="truncate">{i.name}</span>
      {i.exposed && <span aria-label="exposed" title="Exposed to the network">●</span>}
    </button>
  );
}

export function HostsTable({ hosts, items, onOpen, limit }: {
  hosts: AiOverview['hosts']; items: Map<string, AiOverviewItem>; onOpen: (id: string) => void; limit: number;
}) {
  const TD = 'px-2 py-1.5 align-top text-[12px] text-[#334155]';
  return (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse" style={{ minWidth: 560 }} data-ai-hosts>
        <caption className="sr-only">Hosts with AI, highest AI risk first. Select a host to open it, or a tool to open its details.</caption>
        <thead>
          <tr className="text-left text-[10.5px] uppercase tracking-[.04em]">
            <th className="ix-thead px-2 py-1.5" scope="col">Host</th>
            <th className="ix-thead px-2 py-1.5" scope="col" title="The highest AI risk of its tools">Top risk</th>
            <th className="ix-thead px-2 py-1.5" scope="col">AI tools, runtimes and models</th>
            <th className="ix-thead px-2 py-1.5 text-right" scope="col" title="Exposed to the network">Exposed</th>
            <th className="ix-thead px-2 py-1.5 text-right" scope="col" title="Rejected or not reviewed">Not approved</th>
          </tr>
        </thead>
        <tbody>
          {hosts.slice(0, limit).map((h) => (
            <tr key={h.host_asset_id} className="border-b border-[#EEF1F4]" data-ai-host={h.host_asset_id}>
              <td className={TD} style={{ overflowWrap: 'anywhere', width: '24%' }}>
                <Link href={`/assets/${h.host_asset_id}`} className={`font-semibold ${LINK}`}>{h.host_name || `Asset #${h.host_asset_id}`}</Link>
                <span className="block text-[10.5px] text-[#64748B]">{h.platform}{h.host_ip ? <span className="font-mono"> · {h.host_ip}</span> : null}</span>
              </td>
              <td className={TD}><RiskChip score={h.max_risk} /></td>
              <td className={TD}>
                <span className="flex flex-wrap gap-1">
                  {h.item_ids.map((id) => items.get(id)).filter((i): i is AiOverviewItem => !!i).sort((a, b) => b.risk - a.risk)
                    .map((i) => <ItemChip key={i.id} i={i} onOpen={onOpen} />)}
                </span>
              </td>
              <td className={`${TD} text-right tabular-nums ${h.exposed ? 'font-semibold text-[#B23A3A]' : MUTED}`}>{h.exposed}</td>
              <td className={`${TD} text-right tabular-nums ${h.unapproved ? 'font-semibold text-[#9A6410]' : MUTED}`}>{h.unapproved}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function EvaluationsPanel({ e }: { e: NonNullable<AiOverview['evaluations']> | null }) {
  if (e == null) return <PanelEmpty>LLM evaluations could not be read.</PanelEmpty>;
  if (!e.models && !e.recent.length) {
    return <PanelEmpty>No model evaluated yet. <Link href="/ai/evaluations/new" className={LINK}>Start an evaluation</Link></PanelEmpty>;
  }
  const seg = [{ k: 'pass', n: e.pass, c: '#3BA776', label: 'Gate passed' }, { k: 'fail', n: e.fail, c: '#B23A3A', label: 'Gate failed' },
    { k: 'incomplete', n: e.incomplete, c: '#CBD5E1', label: 'Incomplete' }];
  return (
    <div className="flex flex-col gap-2" data-ai-evals>
      <div>
        <div className="flex h-[9px] overflow-hidden rounded-full bg-[#EEF1F5]" role="img" aria-label={seg.map((s) => `${s.n} ${s.label.toLowerCase()}`).join(', ')}>
          {seg.filter((s) => s.n).map((s) => <span key={s.k} style={{ width: `${(s.n / Math.max(e.models, 1)) * 100}%`, background: s.c }} />)}
        </div>
        <div className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 text-[11.5px]">
          {seg.map((s) => (
            <Link key={s.k} href={s.k === 'incomplete' ? '/ai/evaluations' : `/ai/evaluations?gate=${s.k}`} className={`${LINK} inline-flex items-center gap-1`}>
              <span className="h-2 w-2 rounded-full" style={{ background: s.c }} aria-hidden /><b className="tabular-nums">{s.n}</b> {s.label.toLowerCase()}
            </Link>
          ))}
          {e.active > 0 && <Link href="/ai/evaluations?status=running" className={LINK}><b className="tabular-nums">{e.active}</b> running or queued</Link>}
        </div>
        <p className={`m-0 mt-0.5 text-[10.5px] ${MUTED}`}>The latest completed evaluation of each model, per connection.</p>
      </div>
      <ul className="m-0 flex list-none flex-col p-0">
        {e.recent.map((x) => (
          <li key={x.experiment_id} className="flex items-baseline justify-between gap-2 border-t border-[#F4F6F8] py-1 text-[11.5px]">
            <span className="min-w-0 truncate">
              <Link href={`/ai/evaluations/${x.experiment_id}`} className={`font-semibold ${LINK}`}>{x.name}</Link>
              <span className="ml-1.5 font-mono text-[10.5px] text-[#64748B]">{x.model}</span>
            </span>
            <span className={`shrink-0 text-[10.5px] font-semibold ${x.gate === 'fail' ? 'text-[#B23A3A]' : x.gate === 'pass' ? 'text-[#1F7A54]' : 'text-[#64748B]'}`}
              title={x.failed.length ? `Failed: ${x.failed.join(', ')}` : undefined}>
              {x.gate === 'fail' ? 'Failed' : x.gate === 'pass' ? 'Passed' : x.status === 'completed' ? 'Incomplete' : x.status}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

export function GatewayPanel({ g, routeItem, onOpen }: { g: NonNullable<AiOverview['gateway']> | null; routeItem: (name: string) => string | null; onOpen: (id: string) => void }) {
  if (g == null) return <PanelEmpty>The AI gateway could not be read.</PanelEmpty>;
  if (!g.routes.length && !g.totals.requests) {
    return <PanelEmpty>No gateway route yet. <Link href="/ai/gateway?tab=routes" className={LINK}>Set one up</Link> so your apps call models through CAIVA&apos;s guardrails.</PanelEmpty>;
  }
  const t = g.totals;
  return (
    <div className="flex flex-col gap-1.5" data-ai-gateway-panel>
      <div className="grid gap-1.5 text-[11px]" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(76px, 1fr))' }}>
        {[['Requests', compact(t.requests)], ['Tokens', compact(t.tokens_in + t.tokens_out)], ['Cost', usd(t.cost_usd)], ['Error rate', pct(t.error_rate)]].map(([k, v]) => (
          <div key={k} className="rounded-[8px] bg-[#F6F8FA] px-2 py-1"><span className="block text-[10px] font-semibold uppercase tracking-[.04em] text-[#64748B]">{k}</span><b className="tabular-nums text-[13px] text-[#0F172A]">{v}</b></div>
        ))}
      </div>
      {g.timeline.some((p) => p.requests) && (
        <div className="h-[56px] min-w-0" data-chart="gateway-7d" aria-label="Gateway requests over the last 7 days" role="img">
          <ResponsiveContainer width="100%" height="100%">
            <AreaChart data={g.timeline} margin={{ top: 4, right: 0, bottom: 0, left: 0 }}>
              <Tooltip contentStyle={TIP} labelFormatter={(v) => utc(String(v))?.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit' }) ?? ''} />
              <Area type="monotone" dataKey="requests" name="Requests" stroke="#005B96" fill="#005B96" fillOpacity={0.15} strokeWidth={1.5} isAnimationActive={false} />
              <Area type="monotone" dataKey="errors" name="Errors" stroke="#B91C1C" fill="#B91C1C" fillOpacity={0.1} strokeWidth={1} isAnimationActive={false} />
            </AreaChart>
          </ResponsiveContainer>
        </div>
      )}
      <ul className="m-0 flex list-none flex-col p-0">
        {g.routes.slice(0, 6).map((r) => {
          const id = routeItem(r.label);
          return (
            <li key={r.label} className="flex items-baseline justify-between gap-2 border-t border-[#F4F6F8] py-1 text-[11.5px]">
              {id ? <button type="button" onClick={() => onOpen(id)} className={`min-w-0 cursor-pointer truncate border-0 bg-transparent p-0 text-left font-mono font-semibold ${LINK}`}>{r.label}</button>
                : <span className="min-w-0 truncate font-mono font-semibold text-[#0F172A]">{r.label}</span>}
              <span className="flex shrink-0 items-baseline gap-2 tabular-nums text-[#64748B]">
                <span title="Calls in the last 15 minutes">{compact(r.requests)} now</span><HealthChip s={r.status} />
              </span>
            </li>
          );
        })}
      </ul>
      <span className="flex flex-wrap gap-3 text-[11.5px]">
        <Link href="/ai/gateway?range=7d" className={LINK}>Gateway overview</Link>
        <Link href="/ai/gateway?tab=overview" className={LINK}>Route health</Link>
        <Link href="/ai/gateway?tab=requests&range=7d" className={LINK}>Request log</Link>
      </span>
    </div>
  );
}

const EVENT_LABEL: Record<string, string> = {
  'ai.tool_detected': 'New AI item', 'ai.runtime_exposed': 'Exposed to the network', 'ai.model_added': 'New model',
  'ai.evaluation_failed': 'Evaluation failed',
};
const EVENT_TONE: Record<string, string> = {
  'ai.tool_detected': 'bg-[#EEEBFA] text-[#6A54C9]', 'ai.runtime_exposed': 'bg-[#FBEAEA] text-[#B23A3A]',
  'ai.model_added': 'bg-[#E9F1FB] text-[#2E63A8]', 'ai.evaluation_failed': 'bg-[#FBEAEA] text-[#B23A3A]',
};

export function EventsList({ events, onOpen, known }: { events: AiOverview['events']; onOpen: (id: string) => void; known: (id: string) => boolean }) {
  if (events == null) return <PanelEmpty>Recent AI events could not be read.</PanelEmpty>;
  if (!events.length) return <PanelEmpty>No AI event recorded yet. New AI items, exposures, models and failed evaluations appear here.</PanelEmpty>;
  return (
    <ul className="m-0 flex list-none flex-col p-0" data-ai-events>
      {events.map((e) => {
        const what = e.event === 'ai.evaluation_failed' ? (e.experiment_name ?? 'An experiment') : `${e.name ?? e.key ?? 'AI item'}${e.model ? `: ${e.model}` : ''}`;
        return (
          <li key={e.id} className="flex items-baseline gap-2 border-t border-[#F4F6F8] py-1 text-[11.5px] first:border-t-0">
            <span className={`inline-flex shrink-0 rounded-full px-1.5 py-[1px] text-[10px] font-semibold ${EVENT_TONE[e.event] ?? 'bg-[#F1F4F6] text-[#64748B]'}`}>{EVENT_LABEL[e.event] ?? e.event}</span>
            <span className="min-w-0 flex-1 truncate">
              {e.experiment_id ? <Link href={`/ai/evaluations/${e.experiment_id}`} className={`font-semibold ${LINK}`}>{what}</Link>
                : e.item_id && known(e.item_id) ? <button type="button" onClick={() => onOpen(e.item_id!)} className={`cursor-pointer border-0 bg-transparent p-0 text-left font-semibold ${LINK}`}>{what}</button>
                : <span className="font-semibold text-[#0F172A]">{what}</span>}
              {e.host_asset_id && <> on <Link href={`/assets/${e.host_asset_id}`} className={LINK}>{e.host_name || `Asset #${e.host_asset_id}`}</Link></>}
              {e.event === 'ai.evaluation_failed' && e.failed_metrics?.length ? <span className="text-[#64748B]"> ({e.failed_metrics.join(', ')})</span> : null}
            </span>
            <span className="shrink-0 tabular-nums text-[10.5px] text-[#94A3B8]">{fmtWhen(e.at)}</span>
          </li>
        );
      })}
    </ul>
  );
}
