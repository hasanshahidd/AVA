"use client";

/**
 * Help Desk — executive analytics dashboard, drawn in AVA's Performance-dashboard
 * language (the (dashboard)/dashboard `kit` + hand-rolled `charts`). Dense,
 * tenant-wide, with a 7/30/90-day window selector.
 *
 * Data (all under /helpdesk, the base the FE already uses):
 *   /helpdesk/dashboard-overview?from_date&to_date    KPI values · trend · breakdowns, windowed  (always, ungated)
 *   /helpdesk/dashboard-data?type=number_card&…        period deltas (%-change)  (now ungated tenant-wide)
 *   /helpdesk/dashboard-data?type=master&…             channel breakdown
 *   /helpdesk/dashboard-data?type=trend&…              SLA-fulfilled % line for the trend
 *   /helpdesk/analytics/sla-violations-overview?period SLA-breach trend over time  (tenant-wide)
 *   /helpdesk/analytics/feedback-overview              1–5 star CSAT distribution   (tenant-wide)
 *   /helpdesk/dashboard-agent-performance?from_date&to_date  per-agent table (manager: all agents; else own row)
 *   /helpdesk/dashboard                                recent tickets
 *   /helpdesk/tickets                                  SLA health · backlog aging · agent leaderboard · exec summary · at-risk
 * Every tenant-wide number comes from an ungated endpoint, so a plain agent sees
 * the full dashboard. Empty tenant → zeros/empty, never crash.
 * The "My performance" toggle swaps in the technician's own KPIs (_mykpi.tsx).
 */
import Link from "next/link";
import { useMemo, useRef, useState } from "react";
import { AlertTriangle, Clock, Gauge, Inbox, Layers, LifeBuoy, RefreshCw, ShieldAlert, Star, Timer } from "lucide-react";
import { Card, Empty, Eyebrow, Loading, T, nfmt, plural } from "../../dashboard/_components/kit";
import {
  AgentLeaderboard, AgentPerformance, type AgentPerfRow, BacklogAging, Breakdown, BreachTrend, ComplianceGauge, CsatDistribution,
  DeltaInfo, ExecSummaryBar, execStats, type FeedbackDist, Kpi, NumLink, type Period, PERIODS, PeriodSelect,
  NoData, SlaPanel, TrendChart, type TrendRow, type ViolationSeries, atRiskTickets, fmtD, fmtH, periodRange, slaBuckets,
} from "../_dash";
import { useScrollRestore } from "../_scroll";
import { averageOf, createdIn, percentOf, useDrill } from "../_drill";
import { HowThisWorks } from "../_how";
import { Chip, PRIORITY_CHIP, SlaBadge, slaNotApplicable, slaPaused, timeAgo, useHd } from "../_ui";
import { MyPerformance } from "../_mykpi";
import { TatCard } from "../_tat";
import { useQueryParam } from "@/lib/useQueryParam";

const VIEWS = [{ id: "desk", label: "Service desk" }, { id: "mine", label: "My performance" }] as const;
type View = (typeof VIEWS)[number]["id"];

interface Analytics {
  total: number; sla_fulfilled_pct: number | null; sla_met?: number; sla_breached?: number; avg_first_response_hours: number | null;
  avg_resolution_days: number | null; avg_feedback_rating: number | null; feedback_count: number;
  first_response_count?: number; resolution_count?: number;
  trend: TrendRow[];
  by_team: Record<string, number>; by_priority: Record<string, number>;
  by_type: Record<string, number>; by_status_category: Record<string, number>; by_department?: Record<string, number>;
}
type NumberCard = { title: string; delta: number | null; previous?: number | null; deltaSuffix?: string; negativeIsBetter?: boolean; deltaCaption?: string };
type ChartCfg = { key: string; data: any[] };

const deltaOf = (c?: NumberCard): DeltaInfo | null =>
  c ? { delta: c.delta, previous: c.previous, suffix: c.deltaSuffix, negativeIsBetter: c.negativeIsBetter, caption: c.deltaCaption } : null;

export default function HelpDeskDashboard() {
  // range + view live in the URL (?range=&view=) so Back and reload keep them;
  // a new view is a Back step, a new range just updates the current entry
  const [rangeParam, setRangeParam] = useQueryParam<string>("range", "30", PERIODS.map((p) => String(p.days)));
  const period = Number(rangeParam) as Period;
  const setPeriod = (p: Period) => setRangeParam(String(p), { replace: true });
  const [view, setView] = useQueryParam<View>("view", "desk", VIEWS.map((v) => v.id));
  const [refreshNonce, setRefreshNonce] = useState(0); // remounts My performance so Refresh refetches it
  const range = periodRange(period);
  const q = `from_date=${range.from_date}&to_date=${range.to_date}`;
  const periodLabel = PERIODS.find((p) => p.days === period)!.label;
  const periodStat = PERIODS.find((p) => p.days === period)!.stat;

  const A = useHd<Analytics>(`/helpdesk/dashboard-overview?${q}`);
  const cards = useHd<NumberCard[]>(`/helpdesk/dashboard-data?type=number_card&${q}`);
  const master = useHd<ChartCfg[]>(`/helpdesk/dashboard-data?type=master&${q}`);
  const trendX = useHd<ChartCfg[]>(`/helpdesk/dashboard-data?type=trend&${q}`);
  const breaches = useHd<ViolationSeries>(`/helpdesk/analytics/sla-violations-overview?period=${encodeURIComponent(periodStat)}`);
  const feedback = useHd<FeedbackDist>(`/helpdesk/analytics/feedback-overview?${q}`);
  const perf = useHd<{ agents: AgentPerfRow[] }>(`/helpdesk/dashboard-agent-performance?${q}`);
  const base = useHd<any>("/helpdesk/dashboard");
  const tix = useHd<any>("/helpdesk/tickets");
  // drill-down links: `dw` = the window's tickets (created in it), `dn` = live, any age; both carry Back here
  const dw = useDrill(createdIn(range));
  const dn = useDrill();

  // figures from the previous range are never shown under the new range's label (r11)
  const now = <D,>(r: { data: D | null; stale: boolean }): D | null => (r.stale ? null : r.data);
  const a = now(A);
  const nc = now(cards) || [];
  const recent: any[] = Array.isArray(base.data?.recent) ? base.data.recent : [];
  const tickets: any[] = Array.isArray(tix.data?.tickets) ? tix.data.tickets : [];
  const atRiskAll = useMemo(() => atRiskTickets(tickets), [tickets]);
  const atRisk = atRiskAll.slice(0, 8);
  const slab = useMemo(() => slaBuckets(tickets), [tickets]);
  const pastDue = useMemo(() => execStats(tickets).overdue, [tickets]);
  // Ticket-list panels are a live snapshot; until the list arrives show loading/error, never "no tickets".
  const ticketsReady = tickets.length > 0 || (!tix.loading && !tix.error);
  const ticketsPending = (title: string) => (
    <Card title={title}>{tix.error ? <Empty icon={<Inbox size={16} />} title="Tickets unavailable" body={tix.error} compact /> : <Loading rows={5} />}</Card>
  );

  // SLA-fulfilled % per day from the trend payload → attach to the trend chart.
  const slaByDate = useMemo(() => {
    const tt = (now(trendX) || []).find((c) => c.key === "ticket_trend");
    if (!tt) return undefined;
    const m: Record<string, number | null> = {};
    for (const r of tt.data || []) m[r.date] = r["SLA Fulfilled"] ?? null;
    return m;
  }, [trendX.data, trendX.stale]);

  // Channel breakdown only comes from the master payload.
  const byChannel = useMemo(() => {
    const ch = (now(master) || []).find((c) => c.key === "tickets_by_channel");
    if (!ch) return null;
    return Object.fromEntries((ch.data || []).map((r: any) => [r.channel, r.count])) as Record<string, number>;
  }, [master.data, master.stale]);

  // each tile opens the tickets its number is computed over; the count in the sub line equals that list's total
  const judged = (a?.sla_met ?? 0) + (a?.sla_breached ?? 0);
  const kpis = [
    { icon: <Layers size={15} />, label: "Tickets", value: nfmt(a?.total ?? 0), sub: `created · last ${periodLabel}`, delta: deltaOf(nc[0]), href: dw({}) },
    { icon: <Gauge size={15} />, label: "SLA fulfilled", value: a?.sla_fulfilled_pct == null ? <NoData>No verdicts yet</NoData> : `${a.sla_fulfilled_pct}%`, sub: `${nfmt(a?.sla_met ?? 0)} met of ${nfmt(judged)} with a verdict`, delta: deltaOf(nc[1]), href: dw(percentOf("verdict", judged)) },
    { icon: <Clock size={15} />, label: "Avg first response", value: a?.avg_first_response_hours == null ? <NoData>No replies yet</NoData> : fmtH(a.avg_first_response_hours), sub: `over ${plural(a?.first_response_count ?? 0, "answered ticket")}`, delta: deltaOf(nc[2]), href: dw(averageOf("response")) },
    { icon: <Timer size={15} />, label: "Avg resolution", value: a?.avg_resolution_days == null ? <NoData>None resolved yet</NoData> : fmtD(a.avg_resolution_days), sub: `over ${plural(a?.resolution_count ?? 0, "resolved ticket")}`, delta: deltaOf(nc[3]), href: dw(averageOf("resolution")) },
    { icon: <Star size={15} />, label: "Avg feedback", value: a?.avg_feedback_rating == null ? <NoData>No ratings yet</NoData> : `${a.avg_feedback_rating}/5`, sub: a?.feedback_count ? `${nfmt(a.feedback_count)} rated` : "on tickets created in the window", delta: deltaOf(nc[4]), href: dw({ has: "rating" }) },
  ];

  const refreshAll = () => { setRefreshNonce((n) => n + 1); A.reload(); cards.reload(); master.reload(); trendX.reload(); breaches.reload(); feedback.reload(); perf.reload(); base.reload(); tix.reload(); };
  const busy = A.loading || cards.loading || master.loading || trendX.loading || perf.loading || base.loading || tix.loading;
  // Back from a drill-down returns to the same scroll position once the cards have loaded
  const rootRef = useRef<HTMLDivElement>(null);
  useScrollRestore(rootRef, !busy && !breaches.loading && !feedback.loading);

  return (
    <div ref={rootRef} className="mx-auto flex w-full max-w-[1600px] flex-col gap-4 text-[#0F172A]">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <div className="grid h-10 w-10 place-items-center rounded-[12px]" style={{ background: "rgba(0,91,150,.10)", color: T.base }}><LifeBuoy size={22} strokeWidth={1.75} /></div>
          <div>
            <h1 className="m-0 text-[20px] font-semibold leading-tight text-[#0F172A]">Help Desk</h1>
            <p className="m-0 text-[12.5px] text-[#64748B]">{view === "mine" ? "My performance" : "Service-desk analytics"} · last {periodLabel}</p>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <div role="radiogroup" aria-label="Dashboard view" className="inline-flex rounded-[9px] border border-[#E2E5EC] bg-white p-0.5">
            {VIEWS.map((v) => (
              <button key={v.id} type="button" role="radio" aria-checked={view === v.id} onClick={() => setView(v.id)}
                className={`rounded-[7px] px-2.5 py-1 text-[12px] font-semibold transition ${view === v.id ? "bg-[#005B96] text-white" : "text-[#334155] hover:bg-[#F6F7FB]"}`}>
                {v.label}
              </button>
            ))}
          </div>
          <PeriodSelect value={period} onChange={setPeriod} />
          <Link href={dn({ source: "vulnerability" })} className="inline-flex h-8 items-center gap-1.5 rounded-[9px] border border-[#E2E5EC] bg-white px-3 text-[12px] font-semibold text-[#334155] hover:bg-[#F6F7FB]"><ShieldAlert size={14} /> Vulnerability tickets</Link>
          <button onClick={refreshAll} disabled={busy} className="inline-flex h-8 items-center gap-1.5 rounded-[9px] border border-[#E2E5EC] bg-white px-3 text-[12px] font-semibold text-[#334155] hover:bg-[#F6F7FB] disabled:opacity-70">
            <RefreshCw size={13} className={busy ? "animate-spin" : ""} style={{ color: T.base }} />{busy ? "Refreshing" : "Refresh"}
          </button>
        </div>
      </div>

      <HowThisWorks>
        This is the Help Desk landing page: a read-only picture of the service desk for the window you pick (7, 30 or 90 days,
        UTC calendar days ending today). <b>Every number is a link</b>: it opens the ticket list filtered to exactly the tickets it
        counts, the list shows the same total (&quot;N tickets&quot;), and <b>Back</b> returns here with the same window and view.
        A percentage or an average opens the tickets it is computed over (its &quot;of N&quot; or &quot;over N&quot; count).
        The definitions every card and the list share:
        <ul className="m-0 mt-1 list-disc pl-5">
          <li><b>Window</b>: tickets <i>created</i> in it (KPIs, breakdowns, TAT, agents, CSAT, breach trend); &quot;resolved&quot;
            counts use the resolution date. Backlog aging, SLA health, at-risk and &quot;open now&quot; are live, any age.</li>
          <li><b>Open</b>: any status outside the Resolved group, so On hold counts as open.</li>
          <li><b>Breached</b>: the SLA verdict is failed (first response or resolution past its due time, also while still open).
            <b> Met</b>: fulfilled. A change still waiting for approval or its window has no verdict yet (&quot;not started&quot;).</li>
          <li><b>At risk</b>: open, clock running, no verdict yet, and the next deadline is within 24 hours or a pre-breach warning fired.</li>
          <li><b>SLA fulfilled</b> = met ÷ (met + breached). Averages are wall-clock time from creation.</li>
        </ul>
        Switch to <b>My performance</b> to see only your own numbers. If everything is zero, no tickets exist yet: create one from
        Tickets → New ticket.
      </HowThisWorks>

      {view === "mine" ? (
        <MyPerformance key={refreshNonce} q={q} periodLabel={periodLabel} tickets={tickets} ticketsLoading={tix.loading} dw={dw} dn={dn} />
      ) : !A.loading && !a ? (
        <Card title="Help Desk analytics"><Empty icon={<Inbox size={16} />} title="Analytics unavailable" body="The Help Desk engine didn't respond — try refreshing in a moment." /></Card>
      ) : (
        <>
          {/* Executive summary */}
          <ExecSummaryBar tickets={tickets} slaPct={a?.sla_fulfilled_pct ?? null} periodLabel={periodLabel} loading={tix.loading} error={tix.error}
            drill={dn} slaHref={dw(percentOf("verdict", (a?.sla_met ?? 0) + (a?.sla_breached ?? 0)))} />

          {/* Hero: SLA-compliance dial · created-vs-resolved trend */}
          <div className="grid grid-cols-1 gap-4 xl:grid-cols-3">
            <Card title="SLA compliance" sub={`Tickets created in the last ${periodLabel} · met ÷ (met + breached)`}>
              {A.loading && !a ? <Loading rows={5} /> : (
                <div className="flex flex-1 flex-col items-center justify-center gap-3 py-1">
                  <ComplianceGauge value={a?.sla_fulfilled_pct ?? null} />
                  {/* the two counts the % is computed from — same window, same definition */}
                  <div className="flex w-full items-center justify-center gap-6 text-center">
                    <NumLink href={dw({ sla: "met" })} n={a?.sla_met ?? 0} color={T.success} label="met" />
                    <NumLink href={dw({ sla: "breached" })} n={a?.sla_breached ?? 0} color={T.danger} label="breached" />
                  </div>
                  <p className="m-0 text-center text-[11px] text-[#64748B]">
                    {!ticketsReady ? (tix.error ? "Open-ticket counts unavailable" : "Loading open tickets…")
                      : <>Open now (any age):{" "}
                        <Link href={dn({ status: "__open", sla: "breached" })} className="font-bold hover:underline" style={{ color: T.danger }}>{nfmt(pastDue)}</Link> past due ·{" "}
                        <Link href={dn({ sla: "at_risk" })} className="font-bold hover:underline" style={{ color: T.warning }}>{nfmt(slab.atRisk)}</Link> at risk</>}
                  </p>
                </div>
              )}
            </Card>
            <Card title="Ticket trend" sub={`Created vs resolved · last ${periodLabel}${slaByDate ? " · SLA-fulfilled %" : ""}`} className="xl:col-span-2">
              {A.loading && !a ? <Loading rows={6} /> : (a?.trend?.length ? <TrendChart data={a.trend} slaByDate={slaByDate} drill={dw} /> : <Empty icon={<Inbox size={16} />} title="No activity in this window" compact />)}
            </Card>
          </div>

          {/* KPI strip */}
          <div className="grid grid-cols-2 gap-2.5 md:grid-cols-3 xl:grid-cols-5">
            {A.loading && !a
              ? Array.from({ length: 5 }, (_, i) => <div key={i} className="h-[92px] animate-pulse rounded-[12px] border border-[#E2E5EC] bg-white" />)
              : kpis.map((k) => <Kpi key={k.label} icon={k.icon} label={k.label} value={k.value} sub={k.sub} delta={k.delta} href={k.href} />)}
          </div>

          {/* Operations: backlog aging · agent leaderboard · CSAT distribution */}
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
            {ticketsReady ? <BacklogAging tickets={tickets} drill={dn} /> : ticketsPending("Backlog aging")}
            <AgentLeaderboard rows={now(perf)?.agents ?? null} periodLabel={periodLabel} loading={perf.loading} error={perf.error} drill={dw} />
            <CsatDistribution fb={now(feedback)} loading={feedback.loading && !now(feedback)} drill={dw} periodLabel={periodLabel} />
          </div>

          {/* Agent performance (windowed, server-computed) */}
          <HowThisWorks id="hd-agent-metrics">
            <b>Utilisation</b> is the worklog time an agent logged on tickets (work date inside the window) divided by the
            working hours in the window on the Help Desk SLA calendar: the default SLA&apos;s working days and hours, minus
            its holidays. It shows — until an SLA has working hours. <b>FCR</b> (first-contact resolution) is the share of the
            agent&apos;s tickets resolved in the window with exactly one agent reply and never reopened. Agents log time with
            <b>Log time</b> in a ticket&apos;s Time card; an admin sets working hours in Settings → SLA &amp; business hours.
          </HowThisWorks>
          <AgentPerformance rows={now(perf)?.agents ?? null} periodLabel={periodLabel} loading={perf.loading} error={perf.error} drill={dw} window={range} />

          {/* MIS / TAT per team, priority, agent + export + scheduled email */}
          <TatCard key={`tat-${refreshNonce}`} q={q} periodDays={period} periodLabel={periodLabel} drill={dw} />

          {/* SLA health · SLA-breach trend */}
          <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
            {!ticketsReady
              ? ticketsPending("SLA health")
              : <SlaPanel tickets={tickets} drill={dn} />}
            <BreachTrend series={now(breaches)} periodLabel={periodLabel} drill={dw} />
          </div>

          {/* Breakdowns */}
          <div>
            <Eyebrow className="mb-2">Breakdowns</Eyebrow>
            {/* six cards: 2 x 3 at md, 3 x 2 at xl, so no row is left half empty */}
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
              <Breakdown title="By priority" sub="Demand by urgency" data={a?.by_priority} loading={A.loading && !a} kind="priority" drill={dw} param="priority" noneLabel="No priority" />
              <Breakdown title="By status" sub="Where tickets sit now" data={a?.by_status_category} loading={A.loading && !a} kind="status" drill={dw} param="status_category" />
              <Breakdown title="By team" sub="Load across teams" data={a?.by_team} loading={A.loading && !a} drill={dw} param="team" noneLabel="No team" />
              <Breakdown title="By category" sub="Nature of requests" data={a?.by_type} loading={A.loading && !a} drill={dw} param="category" noneLabel="No category" />
              <Breakdown title="By department" sub="Who the work is for" data={a?.by_department} loading={A.loading && !a} drill={dw} param="department" noneLabel="No department" />
              <Breakdown title="By channel" sub="How tickets arrive" data={byChannel} loading={master.loading && !now(master)} drill={dw} param="channel" />
            </div>
          </div>

          {/* Recent & at-risk tickets */}
          <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
            <Card title="Recent tickets" sub="Most recently updated" href="/helpdesk/tickets" cta="All tickets">
              {base.loading && !recent.length ? <Loading rows={5} /> : recent.length === 0 ? (
                <Empty icon={<Inbox size={16} />} title="No tickets yet" body="Create the first one from Tickets → New ticket, or let requesters raise one in the portal." compact />
              ) : (
                <ul className="m-0 flex list-none flex-col divide-y divide-[#F1F3F7] p-0">
                  {recent.map((t) => (
                    <li key={t.name}>
                      <Link href={`/helpdesk/tickets/${encodeURIComponent(t.name)}`} className="flex items-center gap-3 px-1 py-2.5 hover:bg-[#F6F7FB]">
                        <span className="font-mono text-[11px] text-[#94A3B8]">#{t.name}</span>
                        <span className="min-w-0 flex-1 truncate text-[13px] font-medium text-[#0F172A]">{t.subject || "(no subject)"}</span>
                        <Chip value={t.priority} map={PRIORITY_CHIP} />
                        <Chip value={t.status} />
                        <span className="hidden w-16 shrink-0 text-right text-[11px] text-[#94A3B8] sm:block">{timeAgo(t.modified)}</span>
                      </Link>
                    </li>
                  ))}
                </ul>
              )}
            </Card>

            <Card title="At-risk tickets" sub={<>Open · breached or at risk · <b className="font-semibold text-[#334155]">{nfmt(atRiskAll.length)}</b> tickets{atRiskAll.length > atRisk.length ? `, soonest ${atRisk.length} shown` : ""}</>}
              href={dn({ status: "__open", sla: "breached,at_risk" })} cta={`All ${nfmt(atRiskAll.length)}`}>
              {!ticketsReady ? (tix.error ? <Empty icon={<Inbox size={16} />} title="Tickets unavailable" body={tix.error} compact /> : <Loading rows={5} />) : atRisk.length === 0 ? (
                <Empty icon={<AlertTriangle size={16} />} title="Nothing at risk" body="No open ticket is breaching or due within 24 hours." compact />
              ) : (
                <ul className="m-0 flex list-none flex-col divide-y divide-[#F1F3F7] p-0">
                  {atRisk.map((t) => (
                    <li key={t.name}>
                      <Link href={`/helpdesk/tickets/${encodeURIComponent(t.name)}`} className="flex items-center gap-3 px-1 py-2.5 hover:bg-[#F6F7FB]">
                        <span className="font-mono text-[11px] text-[#94A3B8]">#{t.name}</span>
                        <span className="min-w-0 flex-1 truncate text-[13px] font-medium text-[#0F172A]">{t.subject || "(no subject)"}</span>
                        <Chip value={t.priority} map={PRIORITY_CHIP} />
                        <span className="hidden w-24 text-right sm:block"><SlaBadge due={t.resolution_by || t.response_by} done={/resolved|closed/i.test(t.status || "")} failed={t.agreement_status === "Failed"} na={slaNotApplicable(t)} paused={slaPaused(t)} /></span>
                      </Link>
                    </li>
                  ))}
                </ul>
              )}
            </Card>
          </div>
        </>
      )}
    </div>
  );
}
