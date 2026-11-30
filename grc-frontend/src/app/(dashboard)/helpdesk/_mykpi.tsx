"use client";

/**
 * "My performance" — the logged-in technician's own KPIs on the Help Desk
 * dashboard. Rate metrics come from the backend's agent-scoped dashboard data
 * (`/helpdesk/dashboard-data?agent=@me`, which resolves @me to the caller and
 * 403s anyone else's agent scope for non-managers); live queue counts are
 * derived from the ticket list the dashboard already loads, filtered to my
 * assignments. Private file: not a route.
 */
import Link from "next/link";
import { useMemo } from "react";
import { AlertTriangle, CalendarDays, CheckCircle2, Clock, Gauge, Inbox, Star, Sun, Timer } from "lucide-react";
import { Card, Empty, Loading, T, nfmt, plural } from "../dashboard/_components/kit";
import { ComplianceGauge, type DeltaInfo, Kpi, NoData, fmtD, fmtH, isOpenT } from "./_dash";
import { averageOf, percentOf, type DrillFn } from "./_drill";
import { Chip, PRIORITY_CHIP, SlaBadge, utcDate, useHd } from "./_ui";

type NumberCard = {
  title: string; value: number | null; delta: number | null; previous?: number | null;
  deltaSuffix?: string; negativeIsBetter?: boolean; deltaCaption?: string;
};
type ChartCfg = { key: string; data: any[] };

const ME = encodeURIComponent("@me");
const DAY = 86400000;

/** UTC calendar days, like the dashboard window and the list's created_from filter. */
export function utcDays(now = Date.now()) {
  const today = new Date(Math.floor(now / DAY) * DAY);
  const monday = new Date(today.getTime() - ((today.getUTCDay() + 6) % 7) * DAY);
  return { today: today.toISOString().slice(0, 10), monday: monday.toISOString().slice(0, 10), todayMs: today.getTime(), mondayMs: monday.getTime() };
}

/** My queue: open / created today / created this week (UTC days) / overdue (open, sla_state breached). */
export function myQueue(tickets: any[], email: string, now = Date.now()) {
  const me = email.toLowerCase();
  // No signed-in email -> empty queue (otherwise unassigned tickets would match "").
  const mine = me ? tickets.filter((t) => (t.agent || "").toLowerCase() === me) : [];
  const open = mine.filter(isOpenT);
  const d = utcDays(now);
  const since = (ms: number) => mine.filter((t) => utcDate(t.created).getTime() >= ms).length;
  const dueMs = (t: any) => { const ms = utcDate(t.resolution_by).getTime(); return Number.isNaN(ms) ? Infinity : ms; };
  const overdue = open.filter((t) => t.sla_state === "breached").sort((a, b) => dueMs(a) - dueMs(b));
  return { open: open.length, today: since(d.todayMs), week: since(d.mondayMs), overdue };
}

export function MyPerformance({ q, periodLabel, tickets, ticketsLoading, dw, dn }: {
  q: string; periodLabel: string; tickets: any[]; ticketsLoading: boolean;
  /** drill links: dw = my tickets created in the window, dn = live (any age) */
  dw: DrillFn; dn: DrillFn;
}) {
  const me = useHd<{ email?: string; user?: { email?: string } }>("/auth/me");
  const cards = useHd<NumberCard[]>(`/helpdesk/dashboard-data?type=number_card&agent=${ME}&${q}`);
  const trend = useHd<ChartCfg[]>(`/helpdesk/dashboard-data?type=trend&agent=${ME}&${q}`);

  const email = me.data?.user?.email || me.data?.email || "";
  const queue = useMemo(() => myQueue(tickets, email), [tickets, email]);
  const card = (title: string) => (cards.data || []).find((c) => c.title === title);
  const delta = (c?: NumberCard): DeltaInfo | null =>
    c ? { delta: c.delta, previous: c.previous, suffix: c.deltaSuffix, negativeIsBetter: c.negativeIsBetter, caption: c.deltaCaption } : null;

  const assigned = card("Tickets");
  const sla = card("% SLA Fulfilled");
  const frt = card("Avg. First Response");
  const res = card("Avg. Resolution");
  const csat = card("Avg. Feedback Rating");
  // Tickets assigned to me in the window that are now resolved/closed.
  const resolved = useMemo(() => {
    const tt = (trend.data || []).find((c) => c.key === "ticket_trend");
    return tt ? (tt.data || []).reduce((n: number, r: any) => n + (r.Closed || 0), 0) : null;
  }, [trend.data]);

  if (me.error || cards.error) {
    return <Card title="My performance"><Empty icon={<Inbox size={16} />} title="Your KPIs are unavailable" body={me.error || cards.error || ""} /></Card>;
  }
  const busy = me.loading || cards.loading || trend.loading || (ticketsLoading && !tickets.length);

  const mine = { agent: "__me" };
  const days = utcDays();
  const kpis = [
    { icon: <Inbox size={15} />, label: "My open tickets", value: nfmt(queue.open), sub: "assigned to me now, any age", href: dn({ ...mine, status: "__open" }) },
    { icon: <Sun size={15} />, label: "Assigned today", value: nfmt(queue.today), sub: "created today (UTC) · on my queue", href: dn({ ...mine, created_from: days.today }) },
    { icon: <CalendarDays size={15} />, label: "Assigned this week", value: nfmt(queue.week), sub: "created since Monday (UTC) · on my queue", href: dn({ ...mine, created_from: days.monday }) },
    { icon: <CheckCircle2 size={15} />, label: "Resolved", value: nfmt(resolved ?? 0), sub: `of ${nfmt(assigned?.value ?? 0)} assigned · last ${periodLabel}`, delta: null, href: dw({ ...mine, status_category: "Resolved" }) },
    { icon: <Gauge size={15} />, label: "SLA attainment", value: sla?.value == null ? <NoData>No verdicts yet</NoData> : `${sla.value}%`, sub: "met ÷ (met + breached)", delta: delta(sla), href: dw({ ...mine, ...percentOf("verdict") }) },
    { icon: <Clock size={15} />, label: "Avg first response", value: frt?.value == null ? <NoData>No replies yet</NoData> : fmtH(frt.value), sub: "time to first reply", delta: delta(frt), href: dw({ ...mine, ...averageOf("response") }) },
    { icon: <Timer size={15} />, label: "Avg resolution", value: res?.value == null ? <NoData>None resolved yet</NoData> : fmtD(res.value), sub: "time to resolve", delta: delta(res), href: dw({ ...mine, ...averageOf("resolution") }) },
    { icon: <Star size={15} />, label: "CSAT", value: csat?.value == null ? <NoData>No ratings yet</NoData> : `${csat.value}/5`, sub: "avg feedback on my tickets", delta: delta(csat), href: dw({ ...mine, has: "rating" }) },
  ];

  return (
    <>
      <div className="grid grid-cols-2 gap-2.5 md:grid-cols-4">
        {busy
          ? Array.from({ length: 8 }, (_, i) => <div key={i} className="h-[92px] animate-pulse rounded-[12px] border border-[#E2E5EC] bg-white" />)
          : kpis.map((k) => <Kpi key={k.label} icon={k.icon} label={k.label} value={k.value} sub={k.sub} delta={k.delta} href={k.href} />)}
      </div>

      <div className="grid grid-cols-1 gap-4 xl:grid-cols-3">
        <Card title="My SLA attainment" sub={`met ÷ (met + breached) · my tickets created in the last ${periodLabel}`} href={dw({ ...mine, ...percentOf("verdict") })} cta="Open these tickets" ctaIcon>
          {busy ? <Loading rows={5} /> : (
            <div className="flex flex-1 items-center justify-center py-1"><ComplianceGauge value={sla?.value ?? null} /></div>
          )}
        </Card>
        <Card title="My overdue tickets" sub={`Open · SLA breached · ${plural(queue.overdue.length, "ticket")}`} href={dn({ ...mine, status: "__open", sla: "breached" })} cta={`All ${nfmt(queue.overdue.length)}`} className="xl:col-span-2">
          {busy ? <Loading rows={5} /> : queue.overdue.length === 0 ? (
            <Empty icon={<AlertTriangle size={16} />} title="Nothing overdue" body="None of your open tickets is past its resolution due time." compact />
          ) : (
            <ul className="m-0 flex list-none flex-col divide-y divide-[#F1F3F7] p-0">
              {queue.overdue.slice(0, 10).map((t) => (
                <li key={t.name}>
                  <Link href={`/helpdesk/tickets/${encodeURIComponent(t.name)}`} className="flex items-center gap-3 px-1 py-2.5 hover:bg-[#F6F7FB]">
                    <span className="font-mono text-[11px] text-[#94A3B8]">#{t.name}</span>
                    <span className="min-w-0 flex-1 truncate text-[13px] font-medium text-[#0F172A]">{t.subject || "(no subject)"}</span>
                    <Chip value={t.priority} map={PRIORITY_CHIP} />
                    <span className="hidden w-24 text-right sm:block"><SlaBadge due={t.resolution_by} /></span>
                  </Link>
                </li>
              ))}
              {queue.overdue.length > 10 && (
                <li className="px-1 py-2 text-[11.5px]" style={{ color: T.danger }}>+{queue.overdue.length - 10} more overdue</li>
              )}
            </ul>
          )}
        </Card>
      </div>
    </>
  );
}
