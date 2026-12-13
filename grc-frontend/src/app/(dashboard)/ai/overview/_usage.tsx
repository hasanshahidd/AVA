'use client';

/** The AI Overview's usage parts: what needs attention, usage over time per app, rule hits and the findings they
 *  raised, the top apps / people / PCs and models by spend. Data: GET /ai-observability/summary (one range; every
 *  usage number on the page comes from it, so they agree), plus the overview's inventory for approval badges. */
import type { ReactNode } from 'react';
import Link from 'next/link';
import { Area, AreaChart, Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { AlertOctagon, AlertTriangle, ArrowRight, CheckCircle2, Info, type LucideIcon } from 'lucide-react';
import { BrandLogo } from '@/components/ui/BrandLogo';
import { focusRing } from '@/lib/interactive/tokens';
import { compact, usd } from '../../assets/_ai/AiActivity';
import type { AiApprovalStatus } from '../../assets/_ai/aiApi';
import { RULE_LABEL, type RuleKey, type UsageSummary } from '../observability/_api';
import { LINK, MUTED, PanelEmpty } from './_parts';

export type Metric = 'turns' | 'tokens' | 'cost_usd';
export const METRIC_LABEL: Record<Metric, string> = { turns: 'Prompts', tokens: 'Tokens', cost_usd: 'Spend' };
const fmt = (m: Metric, v: number) => (m === 'cost_usd' ? usd(v) : compact(v));
const AXIS = { fontSize: 10.5, fill: '#64748B' };
const TIP = { fontSize: 12, borderRadius: 8 };
/** categorical slots in fixed order (validated: CVD and normal-vision separation pass on white); "Other" is gray */
const SERIES = ['#257de0', '#f47230', '#00b894', '#f2a600', '#ee7fac'];
const OTHER = '#94A3B8';
const dayTick = (d: string) => new Date(`${d}T00:00:00Z`).toLocaleDateString(undefined, { month: 'short', day: 'numeric', timeZone: 'UTC' });

/** Every day of the range, the empty ones as zero (the API sends only days with data). */
export function fillDays(s: UsageSummary): UsageSummary['days'] {
  const have = new Map(s.days.map((d) => [d.day, d]));
  const out: UsageSummary['days'] = [];
  const end = new Date(s.to);
  for (let t = new Date(`${s.from.slice(0, 10)}T00:00:00Z`); t <= end; t = new Date(t.getTime() + 86_400_000)) {
    const day = t.toISOString().slice(0, 10);
    out.push(have.get(day) ?? { day, turns: 0, tokens: 0, cost_usd: 0, rule_hits: 0, by_app: {} });
  }
  return out;
}

// ─── needs your attention ───────────────────────────────────────────────────

export type Tone = 'critical' | 'serious' | 'warning' | 'info';
export type AttentionItem = { key: string; tone: Tone; text: ReactNode; detail?: ReactNode; href: string; action: string };
const TONE: Record<Tone, { icon: LucideIcon; ink: string; bg: string; label: string }> = {
  critical: { icon: AlertOctagon, ink: '#B23A3A', bg: '#FBEAEA', label: 'Critical' },
  serious: { icon: AlertTriangle, ink: '#A4511F', bg: '#FCEEE4', label: 'Serious' },
  warning: { icon: AlertTriangle, ink: '#9A6410', bg: '#FDF4E3', label: 'Warning' },
  info: { icon: Info, ink: '#2E63A8', bg: '#E9F1FB', label: 'To set up' },
};
const ORDER: Tone[] = ['critical', 'serious', 'warning', 'info'];

export function Attention({ items }: { items: AttentionItem[] }) {
  const sorted = [...items].sort((a, b) => ORDER.indexOf(a.tone) - ORDER.indexOf(b.tone));
  return (
    <section aria-labelledby="ai-attention" className="rounded-[13px] border border-[#E2E5EC] bg-white px-3 py-2" data-ai-attention>
      <h2 id="ai-attention" className="m-0 pb-1 text-[12px] font-bold uppercase tracking-[.05em] text-[#334155]">Needs your attention</h2>
      {!sorted.length ? (
        <p className="m-0 flex items-center gap-1.5 py-1 text-[12.5px] text-[#1F7A54]"><CheckCircle2 className="h-4 w-4" aria-hidden />Nothing needs you now.</p>
      ) : (
        <ul className="m-0 grid list-none gap-1 p-0 lg:grid-cols-2">
          {sorted.map((i) => {
            const t = TONE[i.tone];
            const I = t.icon;
            return (
              <li key={i.key} data-ai-attention-item={i.key}>
                <Link href={i.href} className={`group flex items-center gap-2 rounded-[9px] border border-transparent px-2 py-1.5 no-underline hover:border-[#D5DBE3] ${focusRing}`} style={{ background: t.bg }}>
                  <I className="h-4 w-4 shrink-0" style={{ color: t.ink }} aria-hidden />
                  <span className="sr-only">{t.label}:</span>
                  <span className="min-w-0 flex-1 text-[12.5px] leading-snug text-[#0F172A]">
                    {i.text}{i.detail && <span className="block text-[11px] text-[#475569]">{i.detail}</span>}
                  </span>
                  <span className="inline-flex shrink-0 items-center gap-0.5 text-[11.5px] font-semibold" style={{ color: t.ink }}>
                    {i.action}<ArrowRight className="h-3.5 w-3.5 transition-transform group-hover:translate-x-0.5" aria-hidden />
                  </span>
                </Link>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

// ─── usage over time ────────────────────────────────────────────────────────

/** The top apps keep their own colour (in the order of the Top apps list); the rest fold into Other. */
export function seriesOf(s: UsageSummary) {
  const named = s.apps.filter((a) => a.turns).slice(0, SERIES.length);
  return { named, color: (key: string) => SERIES[named.findIndex((a) => a.key === key)] ?? OTHER, other: s.apps.filter((a) => a.turns).length > named.length };
}

export function UsageChart({ s, metric }: { s: UsageSummary; metric: Metric }) {
  const { named, color, other } = seriesOf(s);
  const keys = named.map((a) => a.key);
  const rows = fillDays(s).map((d) => {
    const r: Record<string, number | string> = { day: d.day };
    keys.forEach((k) => { r[k] = d.by_app[k]?.[metric] ?? 0; });
    if (other) r._other = Object.entries(d.by_app).filter(([k]) => !keys.includes(k)).reduce((n, [, v]) => n + v[metric], 0);
    return r;
  });
  const total = s.totals[metric];
  if (!total) return <PanelEmpty>No {METRIC_LABEL[metric].toLowerCase()} recorded in this period.</PanelEmpty>;
  const series = [...named.map((a) => ({ key: a.key, name: a.name, c: color(a.key) })), ...(other ? [{ key: '_other', name: 'Other apps', c: OTHER }] : [])];
  return (
    <div className="flex h-full min-w-0 flex-col" data-chart="ai-usage" role="img"
      aria-label={`${METRIC_LABEL[metric]} per day by app: ${fmt(metric, total)} in total; ${series.map((x) => x.name).join(', ')}`}>
      <div className="min-h-0 flex-1">
        <ResponsiveContainer width="100%" height="100%">
          <AreaChart data={rows} margin={{ top: 8, right: 8, bottom: 0, left: metric === 'cost_usd' ? 4 : -8 }}>
            <CartesianGrid stroke="#EEF1F5" vertical={false} />
            <XAxis dataKey="day" tick={AXIS} tickLine={false} axisLine={false} tickFormatter={dayTick} minTickGap={24} />
            <YAxis tick={AXIS} tickLine={false} axisLine={false} width={metric === 'cost_usd' ? 56 : 44} allowDecimals={false}
              tickFormatter={(v: number) => (metric === 'cost_usd' ? `$${compact(v)}` : compact(v))} />
            <Tooltip contentStyle={TIP} labelFormatter={(v) => dayTick(String(v))} formatter={(v, name) => [fmt(metric, Number(v)), String(name)]} />
            {series.map((x) => (
              <Area key={x.key} dataKey={x.key} name={x.name} stackId="a" type="monotone" stroke={x.c} strokeWidth={2} fill={x.c} fillOpacity={0.22} isAnimationActive={false} />
            ))}
          </AreaChart>
        </ResponsiveContainer>
      </div>
      <p className="m-0 flex flex-wrap gap-x-3 gap-y-0.5 pt-1 text-[11px] text-[#475569]">
        {series.map((x) => <span key={x.key} className="inline-flex items-center gap-1"><i className="inline-block h-2 w-2 rounded-sm" style={{ background: x.c }} aria-hidden />{x.name}</span>)}
      </p>
    </div>
  );
}

// ─── rule hits ──────────────────────────────────────────────────────────────

const RULE_INK: Partial<Record<RuleKey, string>> = { data_leak: '#B23A3A' };

export function RulesPanel({ s, rangeLabel }: { s: UsageSummary; rangeLabel: string }) {
  const by: Partial<Record<RuleKey, number>> = {};
  s.rules.forEach((r) => { by[r.rule] = (by[r.rule] ?? 0) + r.count; });
  const rows = (Object.entries(by) as [RuleKey, number][]).sort((a, b) => b[1] - a[1]);
  const max = Math.max(...rows.map(([, n]) => n), 1);
  const open = s.open_findings;
  const days = fillDays(s);
  return (
    <div className="flex h-full flex-col gap-2" data-ai-rules>
      <div className="grid grid-cols-2 gap-2">
        <Link href="/ai/observability?tab=rules" className={`rounded-[9px] px-2.5 py-1.5 no-underline ${open.total ? 'bg-[#FBEAEA]' : 'bg-[#F6F8FA]'} ${focusRing}`}>
          <span className="block text-[10px] font-semibold uppercase tracking-[.04em] text-[#64748B]">Open findings</span>
          <b className="text-[20px] tabular-nums" style={{ color: open.total ? '#B23A3A' : '#0F172A' }}>{open.total.toLocaleString()}</b>
          <span className="block text-[10.5px] text-[#475569]">in the Vulnerability register, any date</span>
        </Link>
        <Link href={`/ai/observability?tab=rules`} className={`rounded-[9px] bg-[#F6F8FA] px-2.5 py-1.5 no-underline ${focusRing}`}>
          <span className="block text-[10px] font-semibold uppercase tracking-[.04em] text-[#64748B]">Rule hits</span>
          <b className="text-[20px] tabular-nums text-[#0F172A]">{compact(s.totals.rule_hits)}</b>
          <span className="block text-[10.5px] text-[#475569]">{rangeLabel}</span>
        </Link>
      </div>
      {rows.length ? (
        <ul className="m-0 flex list-none flex-col gap-1 p-0" aria-label="Rule hits by rule">
          {rows.map(([rule, n]) => (
            <li key={rule} className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-2 text-[11.5px]" title={`${RULE_LABEL[rule] ?? rule}: ${n.toLocaleString()} hits, ${open.by_rule[rule] ?? 0} open findings`}>
              <span className="truncate text-[#334155]">{RULE_LABEL[rule] ?? rule}</span>
              <span className="tabular-nums font-semibold text-[#0F172A]">{n.toLocaleString()}{open.by_rule[rule] ? <span className="ml-1 font-normal text-[#64748B]">· {open.by_rule[rule]} open</span> : null}</span>
              <span className="col-span-2 h-[6px] overflow-hidden rounded-full bg-[#EEF1F5]">
                <span className="block h-full rounded-full" style={{ width: `${Math.max((n / max) * 100, 3)}%`, background: RULE_INK[rule] ?? '#9A6410' }} />
              </span>
            </li>
          ))}
        </ul>
      ) : <PanelEmpty>No rule hit in this period.</PanelEmpty>}
      {s.totals.rule_hits > 0 && (
        <div className="mt-auto h-[64px] min-w-0" role="img" aria-label={`Rule hits per day, ${rangeLabel}`}>
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={days} margin={{ top: 2, right: 0, bottom: 0, left: 0 }} barCategoryGap={1}>
              <XAxis dataKey="day" hide />
              <Tooltip contentStyle={TIP} labelFormatter={(v) => dayTick(String(v))} formatter={(v) => [Number(v).toLocaleString(), 'Rule hits']} cursor={{ fill: '#F1F4F8' }} />
              <Bar dataKey="rule_hits" fill="#B23A3A" radius={[2, 2, 0, 0]} isAnimationActive={false} />
            </BarChart>
          </ResponsiveContainer>
        </div>
      )}
    </div>
  );
}

// ─── top lists ──────────────────────────────────────────────────────────────

export type TopRow = { key: string; mark?: ReactNode; title: ReactNode; sub?: ReactNode; value: string; valueSub?: string; share: number; bar?: string };

export function TopList({ rows, label, empty, foot }: { rows: TopRow[]; label: string; empty: string; foot?: ReactNode }) {
  if (!rows.length) return <PanelEmpty>{empty}</PanelEmpty>;
  return (
    <>
      <ol className="m-0 flex list-none flex-col p-0" aria-label={label}>
        {rows.map((r, i) => (
          <li key={r.key} className="flex items-center gap-2 border-t border-[#F4F6F8] py-1.5 first:border-t-0">
            <span className={`w-3.5 shrink-0 text-right text-[10.5px] tabular-nums ${MUTED}`}>{i + 1}</span>
            {r.mark}
            <span className="min-w-0 flex-1">
              <span className="block truncate text-[12px] font-semibold text-[#0F172A]">{r.title}</span>
              {r.sub && <span className="block truncate text-[10.5px] text-[#64748B]">{r.sub}</span>}
              <span className="mt-0.5 block h-[4px] overflow-hidden rounded-full bg-[#EEF1F5]" aria-hidden>
                <span className="block h-full rounded-full" style={{ width: `${Math.max(r.share * 100, 2)}%`, background: r.bar ?? '#257de0' }} />
              </span>
            </span>
            <span className="shrink-0 text-right">
              <b className="block text-[12px] tabular-nums text-[#0F172A]">{r.value}</b>
              {r.valueSub && <span className="block text-[10.5px] tabular-nums text-[#64748B]">{r.valueSub}</span>}
            </span>
          </li>
        ))}
      </ol>
      {foot && <p className={`m-0 pt-1 text-[10.5px] ${MUTED}`}>{foot}</p>}
    </>
  );
}

const APPROVAL: Record<AiApprovalStatus, { label: string; cls: string }> = {
  approved: { label: 'Approved', cls: 'bg-[#E7F5EE] text-[#1F7A54]' },
  approved_with_conditions: { label: 'With conditions', cls: 'bg-[#E9F1FB] text-[#2E63A8]' },
  rejected: { label: 'Rejected', cls: 'bg-[#FBEAEA] text-[#B23A3A]' },
  unreviewed: { label: 'Not reviewed', cls: 'bg-[#FDF4E3] text-[#9A6410]' },
};

/** The approval badge: rejected / not reviewed if any copy of the tool is; nothing when no inventory item matches. */
export function ApprovalBadge({ status }: { status?: AiApprovalStatus | null }) {
  if (!status) return null;
  const a = APPROVAL[status];
  return <span className={`ml-1.5 inline-flex rounded-full px-1.5 py-px align-middle text-[9.5px] font-semibold ${a.cls}`} title={`Approval: ${a.label}`}>{a.label}</span>;
}

export const appMark = (key: string, name: string) => <BrandLogo kind="ai" id={key} name={name} size={20} decorative />;

// ─── models ─────────────────────────────────────────────────────────────────

export function ModelsPanel({ models }: { models: UsageSummary['models'] }) {
  const rows = models.filter((m) => m.turns);
  if (!rows.length) return <PanelEmpty>No model recorded in this period.</PanelEmpty>;
  const spend = rows.reduce((n, m) => n + m.cost_usd, 0);
  const unpriced = rows.filter((m) => m.unpriced_turns === m.turns && m.model);
  const max = Math.max(...rows.map((m) => (spend ? m.cost_usd : m.turns)), 1);
  return (
    <TopList label="Models by spend" empty="" rows={rows.slice(0, 8).map((m) => ({
      key: m.model ?? '_none', mark: <BrandLogo kind="model" id={m.model ?? ''} name={m.model ?? 'Unknown model'} size={20} decorative />,
      title: <span className="font-mono text-[11.5px]">{m.model ?? 'Model not reported'}</span>,
      sub: `${compact(m.turns)} prompts · ${compact(m.tokens)} tokens`,
      value: m.unpriced_turns === m.turns ? 'no price' : usd(m.cost_usd),
      valueSub: spend && m.unpriced_turns !== m.turns ? `${Math.round((m.cost_usd / spend) * 100)}%` : undefined,
      share: (spend ? m.cost_usd : m.turns) / max, bar: '#6A54C9',
    }))}
    foot={unpriced.length ? `No price set for ${unpriced.map((m) => m.model).join(', ')}: their spend is not counted. Set prices in Administration > AI model connections.` : 'Estimated at list price.'} />
  );
}
