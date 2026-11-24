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
import { Card, Empty, Loading, T, nfmt } from "../dashboard/_components/kit";
import { ComplianceGauge, type DeltaInfo, Kpi, fmtD, fmtH } from "./_dash";
import { Chip, PRIORITY_CHIP, SlaBadge, utcDate, useHd } from "./_ui";

type NumberCard = {
  title: string; value: number | null; delta: number | null;
  deltaSuffix?: string; negativeIsBetter?: boolean; deltaCaption?: string;
};
type ChartCfg = { key: string; data: any[] };

const ME = encodeURIComponent("@me");
const isOpen = (s?: string) => !/resolved|closed|cancelled/i.test(s || "");

function startOfToday(): number {
  const d = new Date(); d.setHours(0, 0, 0, 0); return d.getTime();
}
function startOfWeek(): number { // Monday 00:00 local
  const d = new Date(); d.setHours(0, 0, 0, 0);
  d.setDate(d.getDate() - ((d.getDay() + 6) % 7));
  return d.getTime();
}

/** My queue: open / opened today / opened this week / overdue (open, SLA failed or past resolution-by). */
export function myQueue(tickets: any[], email: string, now = Date.now()) {
  const me = email.toLowerCase();
  // No signed-in email -> empty queue (otherwise unassigned tickets would match "").
  const mine = me ? tickets.filter((t) => (t.agent || "").toLowerCase() === me) : [];
  const open = mine.filter((t) => isOpen(t.status));
  const since = (ms: number) => mine.filter((t) => utcDate(t.created).getTime() >= ms).length;
  const dueMs = (t: any) => { const ms = utcDate(t.resolution_by).getTime(); return Number.isNaN(ms) ? Infinity : ms; };
  const overdue = open
    .filter((t) => t.agreement_status === "Failed" || dueMs(t) < now)
    .sort((a, b) => dueMs(a) - dueMs(b));
  return { open: open.length, today: since(startOfToday()), week: since(startOfWeek()), overdue };
}

export function MyPerformance({ q, periodLabel, tickets, ticketsLoading }: {
  q: string; periodLabel: string; tickets: any[]; ticketsLoading: boolean;
}) {
  const me = useHd<{ email?: string; user?: { email?: string } }>("/auth/me");
  const cards = useHd<NumberCard[]>(`/helpdesk/dashboard-data?type=number_card&agent=${ME}&${q}`);
  const trend = useHd<ChartCfg[]>(`/helpdesk/dashboard-data?type=trend&agent=${ME}&${q}`);

  const email = me.data?.user?.email || me.data?.email || "";
  const queue = useMemo(() => myQueue(tickets, email), [tickets, email]);
  const card = (title: string) => (cards.data || []).find((c) => c.title === title);
  const delta = (c?: NumberCard): DeltaInfo | null =>
    c ? { delta: c.delta, suffix: c.deltaSuffix, negativeIsBetter: c.negativeIsBetter, caption: c.deltaCaption } : null;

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

  const kpis = [
    { icon: <Inbox size={15} />, label: "My open tickets", value: nfmt(queue.open), sub: "assigned to me now" },
    { icon: <Sun size={15} />, label: "Assigned today", value: nfmt(queue.today), sub: "opened today · on my queue" },
    { icon: <CalendarDays size={15} />, label: "Assigned this week", value: nfmt(queue.week), sub: "opened since Monday · on my queue" },
    { icon: <CheckCircle2 size={15} />, label: "Resolved", value: nfmt(resolved ?? 0), sub: `of ${nfmt(assigned?.value ?? 0)} assigned · last ${periodLabel}`, delta: null },
    { icon: <Gauge size={15} />, label: "SLA attainment", value: sla?.value == null ? "—" : `${sla.value}%`, sub: "resolved within SLA", delta: delta(sla) },
    { icon: <Clock size={15} />, label: "Avg first response", value: fmtH(frt?.value), sub: "time to first reply", delta: delta(frt) },
    { icon: <Timer size={15} />, label: "Avg resolution", value: fmtD(res?.value), sub: "time to resolve", delta: delta(res) },
    { icon: <Star size={15} />, label: "CSAT", value: csat?.value == null ? "—" : `${csat.value}/5`, sub: "avg feedback on my tickets", delta: delta(csat) },
  ];

  return (
    <>
      <div className="grid grid-cols-2 gap-2.5 md:grid-cols-4">
        {busy
          ? Array.from({ length: 8 }, (_, i) => <div key={i} className="h-[92px] animate-pulse rounded-[12px] border border-[#E2E5EC] bg-white" />)
          : kpis.map((k) => <Kpi key={k.label} icon={k.icon} label={k.label} value={k.value} sub={k.sub} delta={k.delta} href="/helpdesk/tickets" />)}
      </div>

      <div className="grid grid-cols-1 gap-4 xl:grid-cols-3">
        <Card title="My SLA attainment" sub={`Resolved within SLA · last ${periodLabel}`}>
          {busy ? <Loading rows={5} /> : (
            <div className="flex flex-1 items-center justify-center py-1"><ComplianceGauge value={sla?.value ?? null} /></div>
          )}
        </Card>
        <Card title="My overdue tickets" sub="Open · SLA breached or past resolution due" href="/helpdesk/tickets" cta="All tickets" className="xl:col-span-2">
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
