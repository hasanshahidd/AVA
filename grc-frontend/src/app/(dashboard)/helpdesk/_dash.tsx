"use client";

/**
 * Help Desk analytics widgets, drawn in the AVA Performance-dashboard visual
 * language: the same card shell, tokens, KPI tiles, stacked-bar breakdowns and
 * empty/loading states as (dashboard)/dashboard. We reuse that page's `kit`
 * (the product design system) rather than re-inventing one, and recharts (real
 * on the client, mocked on the server — see next.config.js) only for the one
 * genuinely time-series widget: the created-vs-resolved trend.
 */
import Link from "next/link";
import { Fragment, useMemo, useState, type ReactNode } from "react";
import { ArrowDown, ArrowDownRight, ArrowUp, ArrowUpRight, Inbox, Minus, Star } from "lucide-react";
import {
  Area, CartesianGrid, ComposedChart, Legend, Line, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";
import { fmtDate, fmtDay } from "./_dates";
import { NONE, averageOf, displayLabel, percentOf, type Drill, type DrillFn } from "./_drill";
import { baselineText, deltaText, fmtDuration, fmtDurationDays, splitByActivity } from "@/lib/hdFormat";
import { CARD_SHADOW, Card, Empty, Eyebrow, Loading, SEV, T, alpha, nfmt, pctOf, plural, type Tone } from "../dashboard/_components/kit";
import { BarList, PartLegend, StackBar, type BarRow, type Part } from "../dashboard/_components/charts";
import { Avatar } from "./_ui";

/* ---------- tokens shared with the breakdowns ---------- */
export const ACCENT = T.base;
// Categorical palette for non-ordinal breakdowns (team / type), CVD-spaced.
const CAT = ["#005B96", "#0E7490", "#7C3AED", "#B45309", "#047857", "#BE123C", "#2563EB", "#64748B"];
// Priority maps onto the severity scale; status onto Open/Resolved/Paused tones.
const PRIORITY_TONE: Record<string, Tone> = {
  "p1 – critical": { ...SEV.critical, label: "P1 – Critical" }, "p2 – high": { ...SEV.high, label: "P2 – High" },
  "p3 – medium": { ...SEV.medium, label: "P3 – Medium" }, "p4 – low": { ...SEV.low, label: "P4 – Low" },
  "p5 – planning": { ...SEV.info, label: "P5 – Planning" },
};
const STATUS_TONE: Record<string, Tone> = {
  open: { label: "Open", c: "#2563EB", ink: "#1D4ED8", bg: "#E9F0FE" },
  resolved: { label: "Resolved", c: "#047857", ink: "#047857", bg: "#E7F5EE" },
  paused: { label: "On hold", c: "#B45309", ink: "#92400E", bg: "#FEF4E4" },
  closed: { label: "Closed", c: "#64748B", ink: "#475569", bg: "#F1F5F9" },
};
const toneFor = (name: string, i: number, map?: Record<string, Tone>): string =>
  map?.[name.toLowerCase()]?.c ?? CAT[i % CAT.length];

/* ---------- formatters ---------- */
/** Hours → "45m" / "3.2h" / "1.4d" (the one adaptive formatter, lib/hdFormat). */
export const fmtH = (h: number | null | undefined, empty?: string) => fmtDuration(h, empty);
/** Days → the same adaptive unit ("1.2h", not "0.0d"). */
export const fmtD = (d: number | null | undefined, empty?: string) => fmtDurationDays(d, empty);
/** A table cell with no value yet: muted words saying why, not a bare dash. */
export const Nil = ({ children, tip }: { children: ReactNode; tip?: string }) => (
  <span className="whitespace-nowrap text-[10.5px] font-normal text-[#94A3B8]" title={tip}>{children}</span>
);
/** A KPI tile value with no data yet ("No ratings yet"), smaller and muted. */
export const NoData = ({ children }: { children: ReactNode }) => (
  <span className="text-[14px] font-medium text-[#94A3B8]">{children}</span>
);

/* ---------- KPI tile (delta-aware), matching the exec dashboard's Kpi ---------- */
export type DeltaInfo = { delta: number | null; previous?: number | null; suffix?: string; negativeIsBetter?: boolean; caption?: string };
export function Kpi({ icon, label, value, sub, href, delta }: {
  icon: ReactNode; label: string; value: ReactNode; sub?: ReactNode; href?: string; delta?: DeltaInfo | null;
}) {
  const body = (
    <>
      <span className="flex items-center gap-2 text-[11.5px] font-medium text-[#64748B]">
        <span aria-hidden className="grid h-[26px] w-[26px] shrink-0 place-items-center rounded-[8px]" style={{ background: alpha(T.base, 0.08), color: T.base }}>{icon}</span>
        <span className="min-w-0 flex-1 truncate">{label}</span>
      </span>
      <span className="mt-1.5 flex items-end justify-between gap-2">
        <span className="text-[22px] font-semibold leading-[1.1] text-[#0F172A]">{value}</span>
        {delta && <DeltaBadge {...delta} />}
      </span>
      {sub && <span className="mt-1 text-[11.5px] leading-[1.4] text-[#64748B]">{sub}</span>}
    </>
  );
  const cls = `group relative flex min-w-0 flex-col rounded-[12px] border border-[#E2E5EC] bg-white px-3 py-2.5 ${CARD_SHADOW}`;
  return href
    ? <Link href={href} title={`${label}: open the tickets this figure is counted over`} className={`${cls} cursor-pointer transition hover:-translate-y-px hover:border-[#C7D2E4] hover:shadow-[0_8px_22px_rgba(16,24,40,.12)]`}>{body}</Link>
    : <div className={cls}>{body}</div>;
}

/** Period-over-period change (time deltas use the KPI value's own adaptive unit; rates are in
 *  percentage points). Hidden when there is no previous period. `negativeIsBetter` flips the colour.
 *  The tooltip names the previous figure, so "+36m" over a "0m" baseline reads as what it is. */
export function DeltaBadge({ delta, previous, suffix = "%", negativeIsBetter, caption }: DeltaInfo) {
  const text = deltaText(delta, suffix);
  if (text == null || delta == null) return null;
  const flat = /^0\D*$/.test(text); // "0m", "0 pts", "0%": no change at the shown precision
  const base = baselineText(previous, suffix);
  const tip = [caption, base && `previous: ${base}`].filter(Boolean).join(" · ") || undefined;
  const good = flat ? null : negativeIsBetter ? delta < 0 : delta > 0;
  const color = good == null ? "#64748B" : good ? T.success : T.danger;
  const Icon = flat ? Minus : delta > 0 ? ArrowUpRight : ArrowDownRight;
  return (
    <span className="inline-flex items-center gap-0.5 text-[11.5px] font-semibold tabular-nums" style={{ color }} title={tip}>
      <Icon size={13} aria-hidden />{text}
    </span>
  );
}

/* ---------- categorical breakdown as an on-brand 100% stacked bar + legend ---------- */
/** `param` = the ticket-list filter each part opens (with the card's window, via `drill`);
 *  `noneLabel` = the server's "not set" label, opened as the list's "__none". */
export function Breakdown({ title, sub, data, loading, kind, drill, param, noneLabel }: {
  title: string; sub?: string; data: Record<string, number> | null | undefined; loading?: boolean;
  kind?: "priority" | "status" | "cat"; drill?: DrillFn; param?: string; noneLabel?: string;
}) {
  const map = kind === "priority" ? PRIORITY_TONE : kind === "status" ? STATUS_TONE : undefined;
  const parts: Part[] = useMemo(() => Object.entries(data || {})
    .filter(([, v]) => v > 0)
    .sort((a, b) => (kind === "priority" ? a[0].localeCompare(b[0]) : b[1] - a[1]))  // P1 … P5
    .map(([name, n], i) => ({
      key: name, label: map?.[name.toLowerCase()]?.label ?? displayLabel(name), n, c: toneFor(name, i, map),
      href: drill && param ? drill({ [param]: name === noneLabel ? NONE : name }) : undefined,
    })),
    [data, map, drill, param, noneLabel, kind]);
  const total = parts.reduce((s, p) => s + p.n, 0);
  // until the window's figures arrive: a skeleton, never "No tickets in this window · 0"
  if (loading) return <Card title={title} sub={sub}><Loading rows={3} /></Card>;
  return (
    <Card title={title} sub={<>{sub} · <b className="font-semibold text-[#334155]">{nfmt(total)}</b> tickets</>}
      href={drill?.({})} cta={`Open all ${plural(total, "ticket")}`} ctaIcon>
      {parts.length === 0 ? (
        <div className="flex flex-1 items-center justify-center rounded-[12px] bg-[#F6F7FB] py-8 text-center text-[11.5px] text-[#94A3B8]">No tickets in this window</div>
      ) : (
        <div className="flex flex-1 flex-col">
          <StackBar parts={parts} label={title} height={14} />
          <div className="mt-3 flex-1"><PartLegend parts={parts} total={total} cols={1} fill /></div>
        </div>
      )}
    </Card>
  );
}

/* ---------- created vs resolved trend (+ optional SLA-fulfilled line) ---------- */
export type TrendRow = { date: string; created: number; resolved: number };
/** `drill`: clicking a day shows that day's created / resolved counts, each opening its list. */
export function TrendChart({ data, slaByDate, drill }: { data: TrendRow[]; slaByDate?: Record<string, number | null>; drill?: DrillFn }) {
  const hasSla = slaByDate && Object.values(slaByDate).some((v) => v != null);
  const rows = data.map((r) => ({ ...r, sla: slaByDate?.[r.date] ?? null }));
  const [picked, setPicked] = useState<string | null>(null);
  const day = rows.find((r) => r.date === picked);
  const onPick = (st: any) => { const d = st?.activeLabel; if (typeof d === "string") setPicked(d); };
  const link = "font-semibold text-[#005B96] hover:underline";
  return (
    <div className="w-full">
    {/* recharts' keyboard layer focuses the svg, and a click focuses its tabIndex=-1 plot-area layers
        (the orange box): no focus box on any of them; a subtle ring on the svg for keyboard focus only */}
    <div className={`h-64 w-full [&_svg_*:focus]:outline-none [&_.recharts-surface:focus-visible]:rounded-[6px] [&_.recharts-surface:focus-visible]:outline [&_.recharts-surface:focus-visible]:outline-1 [&_.recharts-surface:focus-visible]:outline-offset-2 [&_.recharts-surface:focus-visible]:outline-[#CBD5E1] [&_.recharts-surface:focus]:outline-none [&_.recharts-wrapper:focus]:outline-none ${drill ? "cursor-pointer" : ""}`}>
      <ResponsiveContainer width="100%" height="100%">
        <ComposedChart data={rows} margin={{ top: 8, right: hasSla ? 6 : 12, left: 0, bottom: 0 }} onClick={drill ? onPick : undefined}>
          <defs>
            <linearGradient id="hdCreated" x1="0" y1="0" x2="0" y2="1"><stop offset="5%" stopColor={ACCENT} stopOpacity={0.28} /><stop offset="95%" stopColor={ACCENT} stopOpacity={0} /></linearGradient>
            <linearGradient id="hdResolved" x1="0" y1="0" x2="0" y2="1"><stop offset="5%" stopColor={T.success} stopOpacity={0.28} /><stop offset="95%" stopColor={T.success} stopOpacity={0} /></linearGradient>
          </defs>
          <CartesianGrid strokeDasharray="3 3" stroke="#EEF1F5" vertical={false} />
          <XAxis dataKey="date" tick={{ fontSize: 10, fill: T.faint }} tickFormatter={(d: string) => fmtDay(d)}
            interval="preserveStartEnd" minTickGap={28} padding={{ left: 14, right: 14 }} tickLine={false} axisLine={{ stroke: "#E2E5EC" }} />
          <YAxis yAxisId="l" tick={{ fontSize: 10, fill: T.faint }} allowDecimals={false} tickLine={false} axisLine={false} width={30} />
          {hasSla && <YAxis yAxisId="r" orientation="right" domain={[0, 100]} unit="%" tick={{ fontSize: 10, fill: T.faint }} tickLine={false} axisLine={false} width={34} />}
          <Tooltip labelFormatter={(d) => fmtDate(String(d))} contentStyle={{ borderRadius: 10, border: "1px solid #E2E5EC", fontSize: 12, boxShadow: "0 6px 20px rgba(15,23,42,.12)" }} />
          <Legend wrapperStyle={{ fontSize: 11.5, paddingTop: 6 }} iconType="plainline" />
          <Area yAxisId="l" type="monotone" dataKey="created" name="Created" stroke={ACCENT} fill="url(#hdCreated)" strokeWidth={2} />
          <Area yAxisId="l" type="monotone" dataKey="resolved" name="Resolved" stroke={T.success} fill="url(#hdResolved)" strokeWidth={2} />
          {hasSla && <Line yAxisId="r" type="monotone" dataKey="sla" name="SLA fulfilled %" stroke="#7C3AED" strokeWidth={2} dot={false} connectNulls />}
        </ComposedChart>
      </ResponsiveContainer>
    </div>
      {drill && (
        <p className="m-0 mt-1 min-h-[18px] text-[11.5px] text-[#64748B]" aria-live="polite">
          {day ? <>
            <b className="font-semibold text-[#0F172A]">{fmtDate(day.date)}</b>:{" "}
            <Link href={drill({ created_from: day.date, created_to: day.date })} className={link}>{nfmt(day.created)} created</Link>{" · "}
            <Link href={drill({ created_from: null, created_to: null, resolved_from: day.date, resolved_to: day.date })} className={link}>{nfmt(day.resolved)} resolved</Link>
          </> : "Click a day on the chart to open the tickets created or resolved that day."}
        </p>
      )}
    </div>
  );
}

/* ---------- feedback: average as a 5-star gauge ---------- */
export function StarRating({ value, size = 18 }: { value: number; size?: number }) {
  const pct = Math.max(0, Math.min(100, (value / 5) * 100));
  return (
    <span className="relative inline-flex" role="img" aria-label={`${value.toFixed(1)} out of 5`}>
      <span className="flex" style={{ color: "#E2E5EC" }}>{[0, 1, 2, 3, 4].map((i) => <Star key={i} size={size} fill="currentColor" strokeWidth={0} />)}</span>
      <span className="absolute inset-0 flex overflow-hidden" style={{ width: `${pct}%`, color: "#F59E0B" }}>
        {[0, 1, 2, 3, 4].map((i) => <Star key={i} size={size} fill="currentColor" strokeWidth={0} className="shrink-0" />)}
      </span>
    </span>
  );
}

/* ---------- tenant-wide SLA health, from the server's per-ticket sla_state ---------- */
/** Open = not in a Resolved-category status (the server's status_category, as every card counts it). */
export const isOpenT = (t: any) => (t.status_category ? t.status_category !== "Resolved" : !/resolved|closed|cancelled/i.test(t.status || ""));
/** sla_state is computed on the server with the one breach rule (backend drill.py / sla_state.py). */
export function slaBuckets(tickets: any[]) {
  let breached = 0, atRisk = 0, fulfilled = 0, onTrack = 0, waiting = 0;
  for (const t of tickets) {
    if (t.sla_state === "breached") breached++;
    else if (t.sla_state === "at_risk") atRisk++;
    else if (t.sla_state === "met") fulfilled++;
    else if (t.sla_state === "on_track") onTrack++;
    else if (t.sla_state === "waiting") waiting++;
  }
  return { breached, atRisk, fulfilled, onTrack, waiting };
}

/** A big count that opens its list; the same look as the plain figure. */
export function NumLink({ href, n, color = "#0F172A", label, big }: { href?: string; n: number; color?: string; label: string; big?: boolean }) {
  const body = <><p className={`m-0 ${big ? "text-[28px]" : "text-[18px]"} font-semibold leading-none tabular-nums`} style={{ color }}>{nfmt(n)}</p><p className={`m-0 mt-1 ${big ? "text-[11px]" : "text-[10.5px]"} text-[#64748B]`}>{label}</p></>;
  return href
    ? <Link href={href} className="block rounded-[6px] px-1 hover:bg-[#F6F7FB]" title={`Open the ${plural(n, `${label} ticket`)}`}>{body}</Link>
    : <div className="px-1">{body}</div>;
}

export function SlaPanel({ tickets, drill }: { tickets: any[]; drill?: DrillFn }) {
  const b = useMemo(() => slaBuckets(tickets), [tickets]);
  const total = b.breached + b.atRisk + b.fulfilled + b.onTrack + b.waiting;
  const decided = b.fulfilled + b.breached;
  const pct = decided ? (b.fulfilled / decided) * 100 : null;
  const to = (sla: string) => drill?.({ sla });
  const parts: Part[] = [
    { key: "breached", label: "Breached", n: b.breached, c: T.danger, href: to("breached") },
    { key: "atRisk", label: "At risk (≤24h)", n: b.atRisk, c: "#B45309", href: to("at_risk") },
    { key: "onTrack", label: "On track", n: b.onTrack, c: T.base, href: to("on_track") },
    { key: "fulfilled", label: "Met SLA", n: b.fulfilled, c: T.success, href: to("met") },
    ...(b.waiting ? [{ key: "waiting", label: "Not started (change)", n: b.waiting, c: "#94A3B8", href: to("waiting") }] : []),
  ];
  return (
    <Card title="SLA health" sub={<>Every ticket with an SLA clock, any age · <b className="font-semibold text-[#334155]">{nfmt(total)}</b> tickets</>}
      href={to("met,breached,at_risk,on_track,waiting")} cta={`Open all ${plural(total, "ticket")} with an SLA`} ctaIcon>
      <div className="mb-3 flex items-end gap-3">
        <div>
          <p className="m-0 text-[28px] font-semibold leading-none text-[#0F172A]">{pct == null ? "—" : `${Math.round(pct)}%`}</p>
          <p className="m-0 mt-1 text-[11px] text-[#64748B]">met ÷ (met + breached) · {nfmt(b.fulfilled)} of{" "}
            {drill ? <Link href={to("met,breached")!} className="font-semibold text-[#005B96] hover:underline">{nfmt(decided)}</Link> : nfmt(decided)}</p>
        </div>
        <div className="ml-auto flex gap-3 text-right">
          <NumLink href={to("breached")} n={b.breached} color={T.danger} label="breached" />
          <NumLink href={to("at_risk")} n={b.atRisk} color="#B45309" label="at risk" />
        </div>
      </div>
      {total === 0 ? (
        <div className="flex flex-1 items-center justify-center rounded-[12px] bg-[#F6F7FB] py-6 text-center text-[11.5px] text-[#94A3B8]">No SLA data yet</div>
      ) : (
        <div className="flex flex-1 flex-col">
          <StackBar parts={parts.filter((p) => p.n > 0)} label="SLA status" height={14} />
          <div className="mt-3 flex-1"><PartLegend parts={parts} total={total} cols={2} fill /></div>
        </div>
      )}
    </Card>
  );
}

/* ---------- period selector (7 / 30 / 90 days) ---------- */
export type Period = 7 | 30 | 90;
export const PERIODS: { days: Period; label: string; stat: string }[] = [
  { days: 7, label: "7 days", stat: "last week" },
  { days: 30, label: "30 days", stat: "last month" },
  { days: 90, label: "90 days", stat: "last 3 months" },
];
/** from/to the window endpoints the backend expects (UTC calendar days). */
export { periodRange } from "@/lib/helpdeskPeriod";
export function PeriodSelect({ value, onChange }: { value: Period; onChange: (p: Period) => void }) {
  return (
    <div role="radiogroup" aria-label="Time range" className="inline-flex rounded-[9px] border border-[#E2E5EC] bg-white p-0.5">
      {PERIODS.map((p) => (
        <button key={p.days} type="button" role="radio" aria-checked={value === p.days} onClick={() => onChange(p.days)}
          className={`rounded-[7px] px-2.5 py-1 text-[12px] font-semibold transition ${value === p.days ? "bg-[#005B96] text-white" : "text-[#334155] hover:bg-[#F6F7FB]"}`}>
          {p.label}
        </button>
      ))}
    </div>
  );
}

/* ---------- executive summary bar (open / overdue / unassigned) ---------- */
/** open = not Resolved-category; overdue = open with sla_state "breached" (the list's Open + SLA Breached). */
export function execStats(tickets: any[]) {
  let open = 0, overdue = 0, unassigned = 0;
  for (const t of tickets) {
    if (!isOpenT(t)) continue;
    open++;
    if (t.sla_state === "breached") overdue++;
    if (!t.agent) unassigned++;
  }
  return { open, overdue, unassigned, total: tickets.length };
}
export function ExecSummaryBar({ tickets, slaPct, periodLabel, updatedLabel, loading, error, drill, slaHref }: {
  tickets: any[]; slaPct: number | null; periodLabel: string; updatedLabel?: string; loading?: boolean; error?: string | null;
  drill?: DrillFn; slaHref?: string;
}) {
  const s = useMemo(() => execStats(tickets), [tickets]);
  const B = ({ children, href }: { children: ReactNode; href?: string }) => href
    ? <Link href={href} className="font-semibold text-[#0F172A] underline decoration-[#CBD5E1] underline-offset-2 hover:text-[#005B96]">{children}</Link>
    : <b className="font-semibold text-[#0F172A]">{children}</b>;
  const open = (f: Drill = {}) => drill?.({ status: "__open", ...f });
  return (
    <section aria-label="Executive summary"
      className={`flex flex-wrap items-center gap-x-6 gap-y-2 rounded-[14px] border border-[#E2E5EC] bg-white px-4 py-3 ${CARD_SHADOW}`}
      style={{ borderLeft: `3px solid ${T.base}` }}>
      <div className="min-w-0 flex-1 basis-[260px]">
        <Eyebrow>Service desk · right now</Eyebrow>
        <p className="m-0 mt-0.5 text-[13.5px] leading-[1.5] text-[#0F172A]" aria-live="polite">
          {loading && s.total === 0 ? "Loading tickets…" : error && s.total === 0 ? error : s.total === 0 ? "No tickets in this tenant yet — new tickets will appear here as they come in." : (
            <><B href={open()}>{nfmt(s.open)}</B> {s.open === 1 ? "ticket is" : "tickets are"} open
              {s.overdue > 0 ? <>, <span style={{ color: T.danger }}><B href={open({ sla: "breached" })}>{nfmt(s.overdue)}</B> past SLA due</span></> : ", none past SLA due"}
              {s.unassigned > 0 ? <>, <span style={{ color: T.warning }}><B href={open({ agent: NONE })}>{nfmt(s.unassigned)}</B> unassigned</span></> : ""}
              {slaPct != null ? <>. SLA compliance <B href={slaHref}>{Math.round(slaPct)}%</B> (last {periodLabel}).</> : "."}</>
          )}
        </p>
      </div>
      {updatedLabel && <span className="text-[11.5px] text-[#64748B]">{updatedLabel}</span>}
    </section>
  );
}

/* ---------- SLA-compliance dial (green = high; the mirror of the exec risk gauge) ---------- */
export function ComplianceGauge({ value, size = 200 }: { value: number | null; size?: number }) {
  const sw = 16, m = 6;
  const r = size / 2 - m - sw / 2;
  const cx = size / 2, cy = r + sw / 2 + m, h = cy + 10;
  const pt = (v: number, rad: number) => {
    const a = Math.PI * (1 - v / 100);
    return `${(cx + rad * Math.cos(a)).toFixed(2)} ${(cy - rad * Math.sin(a)).toFixed(2)}`;
  };
  const arc = (a: number, b: number, rad: number) => `M ${pt(a, rad)} A ${rad} ${rad} 0 0 1 ${pt(b, rad)}`;
  const v = value == null ? null : Math.max(0, Math.min(100, value));
  const col = v == null ? T.faint : v >= 90 ? T.success : v >= 75 ? T.base : v >= 50 ? "#B45309" : T.danger;
  const band = v == null ? "No data" : v >= 90 ? "Excellent" : v >= 75 ? "Healthy" : v >= 50 ? "At risk" : "Below target";
  return (
    <div className="relative inline-block max-w-full">
      <svg width={size} height={h} viewBox={`0 0 ${size} ${h}`} role="img"
        aria-label={`SLA compliance ${v == null ? "not available" : `${Math.round(v)} percent`} — ${band}`} className="block h-auto max-w-full">
        <path d={arc(0, 100, r)} stroke={T.track} strokeWidth={sw} fill="none" strokeLinecap="round" />
        {v != null && v > 0 && <path d={arc(0, v, r)} stroke={col} strokeWidth={sw} fill="none" strokeLinecap="round" />}
        <text x={cx - r} y={h - 1} textAnchor="middle" fontSize="10" fill={T.faint}>0</text>
        <text x={cx + r} y={h - 1} textAnchor="middle" fontSize="10" fill={T.faint}>100</text>
      </svg>
      <div className="pointer-events-none absolute inset-x-0 flex flex-col items-center" style={{ top: cy - 42 }}>
        <span className="text-[30px] font-semibold leading-none text-[#0F172A]">{v == null ? "—" : `${Math.round(v)}%`}</span>
        <span className="mt-1 text-[11px] font-semibold" style={{ color: col }}>{band}</span>
      </div>
    </div>
  );
}

/* ---------- backlog aging: OPEN tickets by days since created ---------- */
const AGE_BUCKETS: { key: string; label: string; lo: number; hi: number; c: string }[] = [
  { key: "d0", label: "< 1 day", lo: 0, hi: 1, c: T.success },
  { key: "d1", label: "1–3 days", lo: 1, hi: 3, c: T.base },
  { key: "d3", label: "3–7 days", lo: 3, hi: 7, c: "#B45309" },
  { key: "d7", label: "7–14 days", lo: 7, hi: 14, c: SEV.high.c },
  { key: "d14", label: "14+ days", lo: 14, hi: Infinity, c: SEV.critical.c },
];
// server timestamps are naive UTC (same rule as _ui.utcDate)
const ageDays = (t: any, now: number): number | null => {
  const iso = t.created ? String(t.created) : "";
  const ms = iso ? new Date(/[zZ]$|[+-]\d{2}:?\d{2}$/.test(iso) ? iso : `${iso}Z`).getTime() : NaN;
  return Number.isNaN(ms) ? null : (now - ms) / 86400000;
};
/** The backlog-aging bucket of a ticket; the list's ?age= filter uses this same function. */
export function ageBucket(t: any, now = Date.now()): string | null {
  const days = ageDays(t, now);
  if (days == null) return null;
  return (AGE_BUCKETS.find((x) => days >= x.lo && days < x.hi) || AGE_BUCKETS[AGE_BUCKETS.length - 1]).key;
}
export function agingRows(tickets: any[], now = Date.now(), drill?: DrillFn): { rows: BarRow[]; open: number; oldest: number } {
  const counts: Record<string, number> = {};
  let open = 0, oldest = 0;
  for (const t of tickets) {
    if (!isOpenT(t)) continue;
    const days = ageDays(t, now);
    if (days == null) continue;
    open++;
    if (days > oldest) oldest = days;
    const k = ageBucket(t, now)!;
    counts[k] = (counts[k] || 0) + 1;
  }
  const rows: BarRow[] = AGE_BUCKETS.map((b) => ({ key: b.key, label: b.label, n: counts[b.key] || 0, c: b.c,
    title: `${b.label}: open the ${plural(counts[b.key] || 0, "open ticket")}`,
    href: drill?.({ status: "__open", age: b.key }) }));
  return { rows, open, oldest: Math.floor(oldest) };
}
export function BacklogAging({ tickets, drill }: { tickets: any[]; drill?: DrillFn }) {
  const { rows, open, oldest } = useMemo(() => agingRows(tickets, Date.now(), drill), [tickets, drill]);
  return (
    <Card title="Backlog aging" sub="Open tickets by time since created, any age" href={drill?.({ status: "__open" })} cta={`Open all ${plural(open, "open ticket")}`} ctaIcon>
      {open === 0 ? (
        <div className="flex flex-1 items-center justify-center rounded-[12px] bg-[#F6F7FB] py-8 text-center text-[11.5px] text-[#94A3B8]">No open tickets</div>
      ) : (
        <div className="flex flex-1 flex-col">
          <div className="mb-3 flex items-end gap-3">
            <NumLink big href={drill?.({ status: "__open" })} n={open} label="open in backlog" />
            <div className="ml-auto text-right"><p className="m-0 text-[18px] font-semibold leading-none text-[#0F172A]">{oldest}d</p><p className="m-0 mt-1 text-[10.5px] text-[#64748B]">oldest open</p></div>
          </div>
          <div className="flex-1"><BarList rows={rows} fill /></div>
        </div>
      )}
    </Card>
  );
}

/* ---------- agent leaderboard: the busiest rows of the server's windowed agent performance ---------- */
const cellLink = "rounded-[4px] px-0.5 hover:bg-[#F6F7FB] hover:underline";
/** A table cell value that opens its list (title says how many tickets it opens). */
const Cell = ({ href, children, title }: { href?: string; children: ReactNode; title?: string }) =>
  href ? <Link href={href} className={cellLink} title={title}>{children}</Link> : <>{children}</>;
export function AgentLeaderboard({ rows: all, periodLabel, loading, error, drill }: {
  rows: AgentPerfRow[] | null; periodLabel: string; loading?: boolean; error?: string | null; drill?: DrillFn;
}) {
  // only agents with tickets in the window (the full roster, idle ones included, is in Agent performance)
  const rows = useMemo(() => splitByActivity(all || []).active
    .sort((a, b) => b.assigned - a.assigned || a.agent_name.localeCompare(b.agent_name)).slice(0, 8), [all]);
  const d = (r: AgentPerfRow, f: Drill = {}) => drill?.({ agent: r.agent, ...f });
  return (
    <Card title="Agent leaderboard" sub={`Busiest agents · tickets created in the last ${periodLabel}`} href="/helpdesk/agents" cta="Agents" ctaIcon>
      {loading && !all ? <Loading rows={5} /> : error && !all ? (
        <Empty icon={<Inbox size={16} />} title="Leaderboard unavailable" body={error} compact />
      ) : rows.length === 0 ? (
        <div className="flex flex-1 items-center justify-center rounded-[12px] bg-[#F6F7FB] py-8 text-center text-[11.5px] text-[#94A3B8]">No assigned tickets in this window</div>
      ) : (
        <table className="w-full table-fixed border-collapse text-[12px]">
          <thead>
            <tr className="text-[10.5px] uppercase tracking-[.04em] text-[#94A3B8]">
              <th className="py-1 text-left font-semibold">Agent</th>
              <th className="w-[44px] py-1 text-right font-semibold" title="Tickets assigned to the agent and created in the window">Load</th>
              <th className="w-[44px] py-1 text-right font-semibold" title="Their tickets open now, any age">Open</th>
              <th className="w-[48px] py-1 text-right font-semibold" title="met ÷ (met + breached) over their window tickets">SLA</th>
              <th className="w-[48px] py-1 pr-1 text-right font-semibold" title="Avg CSAT /5 over their rated window tickets">CSAT</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => {
              const judged = r.sla_met + r.sla_breached;
              return (
                <tr key={r.agent} className="border-t border-[#F1F3F7]">
                  <td className="py-1.5 pr-2"><Link href={d(r) || "/helpdesk/agents"} className="flex min-w-0 items-center gap-2 hover:underline" title={`Open ${r.agent_name}'s ${plural(r.assigned, "ticket")}`}><Avatar name={r.agent_name} size={22} /><span className="min-w-0 break-words leading-[1.25] text-[#0F172A] line-clamp-2">{r.agent_name}</span></Link></td>
                  <td className="py-1.5 text-right font-semibold tabular-nums text-[#0F172A]"><Cell href={d(r)} title={`${plural(r.assigned, "ticket")} assigned and created in this window`}>{nfmt(r.assigned)}</Cell></td>
                  <td className="py-1.5 text-right tabular-nums text-[#334155]"><Cell href={d(r, { status: "__open", created_from: null, created_to: null })} title={`${plural(r.open_now, "ticket")} open now, any age`}>{nfmt(r.open_now)}</Cell></td>
                  <td className="py-1.5 text-right tabular-nums" style={{ color: r.sla_fulfilled_pct == null ? T.faint : r.sla_fulfilled_pct >= 90 ? T.success : r.sla_fulfilled_pct >= 60 ? T.warning : T.danger }}>
                    <Cell href={judged ? d(r, percentOf("verdict", judged)) : undefined} title={`${r.sla_met} met of ${judged} with an SLA verdict`}>{r.sla_fulfilled_pct == null ? <Nil tip="No SLA verdict yet on their tickets">none</Nil> : `${Math.round(r.sla_fulfilled_pct)}%`}</Cell>
                  </td>
                  <td className="py-1.5 pr-1 text-right tabular-nums text-[#334155]">
                    <Cell href={r.feedback_count ? d(r, { has: "rating" }) : undefined} title={`${r.feedback_count} rated`}>{r.avg_feedback_rating == null ? <Nil tip="No ratings yet">none</Nil> : r.avg_feedback_rating.toFixed(1)}</Cell>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
    </Card>
  );
}

/* ---------- agent performance (server-computed, windowed, sortable) ---------- */
export type AgentPerfRow = {
  agent: string; agent_name: string; assigned: number; resolved: number; open_now: number;
  avg_first_response_hours: number | null; avg_resolution_days: number | null;
  sla_met: number; sla_breached: number; sla_fulfilled_pct: number | null;
  avg_feedback_rating: number | null; feedback_count: number;
  // round-3: utilisation = logged worklog ÷ SLA-calendar working time; FCR = one reply, never reopened
  utilisation_pct?: number | null; logged_hours?: number; working_hours?: number | null;
  fcr_pct?: number | null; fcr_count?: number;
  first_response_count?: number; resolution_count?: number; // how many tickets each average covers
};
type PerfKey = keyof AgentPerfRow;
/** The list each column's number opens for that agent (with the dashboard window); the count shown equals it. */
type Win = { from_date: string; to_date: string };
const resolvedWin = (w: Win): Drill => ({ created_from: null, created_to: null, resolved_from: w.from_date, resolved_to: w.to_date });
const PERF_DRILL: Partial<Record<PerfKey, (r: AgentPerfRow, w: Win) => Drill | null>> = {
  assigned: () => ({}),
  resolved: (r, w) => (r.resolved ? resolvedWin(w) : null),
  open_now: (r) => (r.open_now ? { created_from: null, created_to: null, status: "__open" } : null),
  avg_first_response_hours: (r) => (r.first_response_count ? averageOf("response") : null),
  avg_resolution_days: (r) => (r.resolution_count ? averageOf("resolution") : null),
  sla_fulfilled_pct: (r) => (r.sla_met + r.sla_breached ? percentOf("verdict", r.sla_met + r.sla_breached) : null),
  avg_feedback_rating: (r) => (r.feedback_count ? { has: "rating" } : null),
  fcr_pct: (r, w) => (r.fcr_count ? { ...resolvedWin(w), fcr: 1 } : null),
};
const PERF_TIP: Partial<Record<PerfKey, (r: AgentPerfRow) => string>> = {
  avg_first_response_hours: (r) => `Average over ${plural(r.first_response_count ?? 0, "ticket")} with a first response`,
  avg_resolution_days: (r) => `Average over ${plural(r.resolution_count ?? 0, "resolved ticket")}`,
  sla_fulfilled_pct: (r) => `${r.sla_met} met of ${r.sla_met + r.sla_breached} with an SLA verdict`,
  fcr_pct: (r) => plural(r.fcr_count ?? 0, "first-contact resolution"),
};
const PERF_COLS: { key: PerfKey; label: string; title: string; fmt: (r: AgentPerfRow) => ReactNode }[] = [
  { key: "assigned", label: "Assigned", title: "Assigned tickets created in the window", fmt: (r) => nfmt(r.assigned) },
  { key: "resolved", label: "Resolved", title: "Resolved in the window", fmt: (r) => nfmt(r.resolved) },
  { key: "open_now", label: "Open", title: "Currently open, any age", fmt: (r) => nfmt(r.open_now) },
  { key: "avg_first_response_hours", label: "1st resp.", title: "Avg time to first reply", fmt: (r) => (r.avg_first_response_hours == null ? <Nil tip="No first reply on their tickets yet">No replies</Nil> : fmtH(r.avg_first_response_hours)) },
  { key: "avg_resolution_days", label: "Resolution", title: "Avg time to resolve", fmt: (r) => (r.avg_resolution_days == null ? <Nil tip="None of their tickets is resolved yet">None resolved</Nil> : fmtD(r.avg_resolution_days)) },
  { key: "sla_fulfilled_pct", label: "SLA", title: "met ÷ (met + breached)", fmt: (r) => (r.sla_fulfilled_pct == null ? <Nil tip="No SLA verdict yet on their tickets">No verdict</Nil> :
    <span title={`${r.sla_met} met · ${r.sla_breached} breached`} style={{ color: r.sla_fulfilled_pct == null ? T.faint : r.sla_fulfilled_pct >= 90 ? T.success : r.sla_fulfilled_pct >= 60 ? T.warning : T.danger }}>
      {`${r.sla_fulfilled_pct}%`}<span className="ml-1 text-[10.5px] text-[#94A3B8]">{r.sla_met}/{r.sla_met + r.sla_breached}</span>
    </span>) },
  { key: "avg_feedback_rating", label: "CSAT", title: "Avg rating /5 (rated count)", fmt: (r) => (r.avg_feedback_rating == null ? <Nil tip="None of their tickets is rated yet">No ratings</Nil> : <>{r.avg_feedback_rating.toFixed(1)}<span className="ml-1 text-[10.5px] text-[#94A3B8]">({r.feedback_count})</span></>) },
  { key: "utilisation_pct", label: "Utilisation", title: "Logged worklog time ÷ working hours on the SLA calendar", fmt: (r) => (
    <span title={r.working_hours == null ? "No SLA working hours configured" : `${r.logged_hours ?? 0}h logged of ${r.working_hours}h working`}>
      {r.utilisation_pct == null ? <Nil>{r.working_hours == null ? "No hours set" : "No time logged"}</Nil> : `${r.utilisation_pct}%`}
    </span>) },
  { key: "fcr_pct", label: "FCR", title: "First-contact resolution: resolved with one agent reply, never reopened", fmt: (r) => (r.fcr_pct == null ? <Nil tip="None of their tickets is resolved in the window">None resolved</Nil> : <>{r.fcr_pct}%<span className="ml-1 text-[10.5px] text-[#94A3B8]">{r.fcr_count}/{r.resolved}</span></>) },
];
export function AgentPerformance({ rows, periodLabel, loading, error, drill, window: win }: {
  rows: AgentPerfRow[] | null; periodLabel: string; loading?: boolean; error?: string | null; drill?: DrillFn; window?: Win;
}) {
  const [sort, setSort] = useState<{ key: PerfKey; desc: boolean }>({ key: "assigned", desc: true });
  const [showIdle, setShowIdle] = useState(false);
  const { active, idle } = useMemo(() => splitByActivity(rows || []), [rows]);
  const sorted = useMemo(() => [...active, ...(showIdle ? idle : [])].sort((a, b) => {
    const x = a[sort.key], y = b[sort.key];
    if (x == null || y == null) return x == null ? (y == null ? 0 : 1) : -1; // blanks last either way
    const c = typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y));
    return sort.desc ? -c : c;
  }), [active, idle, showIdle, sort]);
  const th = (key: PerfKey, label: string, title: string, left = false) => (
    <th scope="col" className={`py-1 font-semibold ${left ? "text-left" : "pl-3 text-right last:pr-2"}`} title={title}
      aria-sort={sort.key === key ? (sort.desc ? "descending" : "ascending") : "none"}>
      <button type="button" onClick={() => setSort((s) => ({ key, desc: s.key === key ? !s.desc : !left }))}
        className="inline-flex items-center gap-0.5 uppercase tracking-[.04em] hover:text-[#334155]">
        {label}{sort.key === key && (sort.desc ? <ArrowDown size={11} aria-hidden /> : <ArrowUp size={11} aria-hidden />)}
      </button>
    </th>
  );
  return (
    <Card title="Agent performance" sub={`Per assignee · last ${periodLabel} · SLA = met ÷ (met + breached)`} href="/helpdesk/agents" cta="Agents" ctaIcon>
      {loading && !rows ? <Loading rows={5} /> : error && !rows ? (
        <Empty icon={<Inbox size={16} />} title="Agent performance unavailable" body={error} compact />
      ) : active.length === 0 && !showIdle ? (
        <Empty icon={<Inbox size={16} />} title="No agent activity in this window" body="Rows appear once tickets are assigned to agents." compact />
      ) : (
        <div className="overflow-x-auto pb-1">
          <table className="w-full min-w-[820px] border-collapse text-[12px]">
            <thead>
              <tr className="text-[10.5px] text-[#94A3B8]">
                {th("agent_name", "Agent", "Assignee", true)}
                {PERF_COLS.map((c) => <Fragment key={c.key}>{th(c.key, c.label, c.title)}</Fragment>)}
              </tr>
            </thead>
            <tbody>
              {sorted.map((r) => (
                <tr key={r.agent} className="border-t border-[#F1F3F7]">
                  <td className="py-1.5 pr-2">
                    <Cell href={drill?.({ agent: r.agent })} title={`Open ${r.agent_name}'s ${plural(r.assigned, "ticket")}`}>
                      <span className="inline-flex min-w-0 max-w-full items-center gap-2 align-middle"><Avatar name={r.agent_name} size={22} /><span className="min-w-0 truncate text-[#0F172A]">{r.agent_name}</span></span>
                    </Cell>
                  </td>
                  {PERF_COLS.map((c) => {
                    const f = drill && win ? PERF_DRILL[c.key]?.(r, win) : null;
                    return (
                      <td key={c.key} className="py-1.5 pl-3 text-right tabular-nums text-[#334155] last:pr-2">
                        <Cell href={f ? drill!({ agent: r.agent, ...f }) : undefined} title={PERF_TIP[c.key]?.(r)}>{c.fmt(r)}</Cell>
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {idle.length > 0 && !(loading && !rows) && (
        <button type="button" onClick={() => setShowIdle((v) => !v)} aria-expanded={showIdle}
          className="mt-2 self-start rounded-[6px] px-1 text-[11.5px] font-semibold text-[#005B96] hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96]">
          {showIdle ? `Hide the ${nfmt(idle.length)} with no activity` : `Show ${nfmt(idle.length)} ${idle.length === 1 ? "agent" : "agents"} with no activity in this window`}
        </button>
      )}
    </Card>
  );
}

/* ---------- CSAT distribution: 1–5 star histogram (tenant-wide) ---------- */
const STAR_C: Record<number, string> = { 5: T.success, 4: "#10B981", 3: SEV.medium.c, 2: SEV.high.c, 1: SEV.critical.c };
export type FeedbackDist = { data: Record<string, number>; average: number; total: number };
export function CsatDistribution({ fb, drill, periodLabel, loading }: { fb: FeedbackDist | null; drill?: DrillFn; periodLabel: string; loading?: boolean }) {
  const dist = fb?.data || {};
  const total = fb?.total ?? 0;
  const rows: BarRow[] = [5, 4, 3, 2, 1].map((star) => {
    const n = Number(dist[String(star)] ?? dist[star as any] ?? 0);
    return { key: String(star), label: <span className="inline-flex items-center gap-1 tabular-nums">{star}<Star size={11} fill={STAR_C[star]} strokeWidth={0} /></span>, n, c: STAR_C[star],
      title: `${star}-star · ${n} (${pctOf(n, total)}%)`, href: n ? drill?.({ csat: star }) : undefined };
  });
  return (
    <Card title="Customer satisfaction" sub={`CSAT ratings · tickets created in the last ${periodLabel}`} href={total ? drill?.({ has: "rating" }) : undefined} cta={`Open the ${plural(total, "rated ticket")}`} ctaIcon>
      {loading ? <Loading rows={5} /> : total === 0 ? (
        <div className="flex flex-1 flex-col items-center justify-center gap-1 rounded-[12px] bg-[#F6F7FB] py-8 text-center">
          <Star size={18} className="text-[#CBD5E1]" />
          <p className="m-0 text-[12.5px] font-semibold text-[#0F172A]">No feedback yet</p>
          <p className="m-0 text-[11.5px] text-[#94A3B8]">Ratings appear once resolved tickets are rated.</p>
        </div>
      ) : (
        <div className="flex flex-1 flex-col">
          <div className="mb-3 flex items-center gap-3">
            <p className="m-0 text-[28px] font-semibold leading-none text-[#0F172A]">{fb?.average?.toFixed(1)}<span className="text-[15px] font-medium text-[#94A3B8]">/5</span></p>
            <StarRating value={fb?.average ?? 0} size={18} />
            {drill ? <Link href={drill({ has: "rating" })} className="ml-auto text-[11px] font-semibold text-[#005B96] hover:underline">{nfmt(total)} rated</Link>
              : <span className="ml-auto text-[11px] text-[#64748B]">{nfmt(total)} rated</span>}
          </div>
          <div className="flex-1"><BarList rows={rows} labelWidth={44} fill /></div>
        </div>
      )}
    </Card>
  );
}

/* ---------- SLA-breach trend (tenant-wide Failed-SLA over time) ---------- */
export type ViolationSeries = { data: { date: string; count: number; from?: string; to?: string }[]; total: number; previous_total?: number | null; percentage_change: number | null };
const bucketLabel = (d: { date: string; from?: string; to?: string }) =>
  d.from && d.to ? (d.from === d.to ? fmtDay(d.from) : `${fmtDay(d.from)} – ${fmtDay(d.to)}`) : d.date;
export function BreachTrend({ series, periodLabel, drill }: { series: ViolationSeries | null; periodLabel: string; drill?: DrillFn }) {
  const data = series?.data || [];
  const total = series?.total ?? 0;
  const max = Math.max(1, ...data.map((d) => d.count));
  const all = drill?.({ sla: "breached" });
  return (
    <Card title="SLA breaches over time" sub={`Created in the last ${periodLabel} · SLA failed or open past due`} href={total ? all : undefined} cta={`Open the ${plural(total, "breached ticket")}`} ctaIcon>
      <div className="mb-3 flex items-center gap-2">
        {all ? <Link href={all} className="m-0 text-[28px] font-semibold leading-none hover:underline" style={{ color: total ? T.danger : "#0F172A" }}>{nfmt(total)}</Link>
          : <p className="m-0 text-[28px] font-semibold leading-none" style={{ color: total ? T.danger : "#0F172A" }}>{nfmt(total)}</p>}
        <p className="m-0 text-[11px] text-[#64748B]">breached</p>
        {series?.percentage_change != null && <span className="ml-auto"><DeltaBadge delta={series.percentage_change} previous={series.previous_total} suffix="%" negativeIsBetter caption={`vs prior ${periodLabel}`} /></span>}
      </div>
      {!series ? <Loading rows={4} /> : data.length === 0 || total === 0 ? (
        <div className="flex flex-1 items-center justify-center rounded-[12px] bg-[#F6F7FB] py-6 text-center text-[11.5px] text-[#94A3B8]">No SLA breaches in this window</div>
      ) : (
        <div className="flex flex-1 items-end gap-[3px] pt-2" aria-label={`SLA breaches per bucket, ${data.map((d) => `${bucketLabel(d)}: ${d.count}`).join(", ")}`} style={{ minHeight: 96 }}>
          {data.map((d) => {
            const tip = `${bucketLabel(d)}: ${d.count} breached`;
            const body = (<>
              <span className="text-[10px] font-semibold tabular-nums text-[#64748B]">{d.count || ""}</span>
              <i className="block w-full max-w-[26px] rounded-t-[4px]" style={{ height: `${Math.max(d.count ? 3 : 0, (d.count / max) * 80)}px`, background: d.count ? SEV.critical.c : "transparent" }} />
              {/* a week bucket shows its first day; the full range is in the tooltip */}
              <span className="w-full truncate text-center text-[9px] text-[#94A3B8]">{d.from ? fmtDay(d.from) : d.date}</span>
            </>);
            const cls = "flex min-w-0 flex-1 flex-col items-center justify-end gap-1";
            return d.count && drill && d.from && d.to
              ? <Link key={d.date} href={drill({ sla: "breached", created_from: d.from, created_to: d.to })} className={`${cls} rounded-[4px] hover:bg-[#FDF2F2]`} title={`${tip} — open them`}>{body}</Link>
              : <div key={d.date} className={cls} title={tip}>{body}</div>;
          })}
        </div>
      )}
    </Card>
  );
}

/* ---------- at-risk tickets (open, SLA breached or due within 24h) ---------- */
/** Open tickets the server marks breached or at risk (the list's Open + SLA "breached,at_risk"). */
export function atRiskTickets(tickets: any[]): any[] {
  return tickets.filter((t) => isOpenT(t) && (t.sla_state === "breached" || t.sla_state === "at_risk")).sort((a, b) => {
    const da = Math.min(...[a.response_by, a.resolution_by].map((d) => (d ? new Date(d).getTime() : Infinity)));
    const db = Math.min(...[b.response_by, b.resolution_by].map((d) => (d ? new Date(d).getTime() : Infinity)));
    return da - db;
  });
}
