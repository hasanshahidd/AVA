"use client";

/** MIS / TAT card on the Help Desk dashboard (RFP row 35): first-response and resolution time
 *  per team, priority and agent, with CSV / Excel export of the whole dashboard and a
 *  "Schedule email" that reuses the Reports scheduler (dataset helpdesk_tat). Private file. */
import Link from "next/link";
import { useState, type ReactNode } from "react";
import { CalendarClock, Download, FileSpreadsheet, Inbox } from "lucide-react";
import { apiClient } from "@/lib/api";
import { Card, Empty, Loading, T, nfmt, plural } from "../dashboard/_components/kit";
import ScheduleModal, { type ScheduleEditor } from "../reports/ScheduleModal";
import { Btn } from "./_admin";
import { Nil, fmtH } from "./_dash";
import { HowThisWorks } from "./_how";
import { useHd } from "./_ui";
import { useQueryParam } from "@/lib/useQueryParam";
import { NONE, averageOf, percentOf, type Drill, type DrillFn } from "./_drill";

type TatRow = {
  group: string; agent?: string; tickets: number;
  responded: number; avg_first_response_hours: number | null; median_first_response_hours: number | null; first_response_sla_pct: number | null;
  resolved: number; avg_resolution_hours: number | null; median_resolution_hours: number | null; resolution_sla_pct: number | null;
  first_response_judged?: number; resolution_judged?: number;
};
type Tat = { from_date: string; to_date: string; by_team: TatRow[]; by_priority: TatRow[]; by_agent: TatRow[] };

// the helpdesk_tat dataset's default columns (backend reporting_router _HD_TAT_FIELDS, same order)
const TAT_COLUMNS = [
  "dimension", "group", "tickets",
  "responded", "avg_first_response_hours", "median_first_response_hours", "first_response_sla_pct",
  "resolved", "avg_resolution_hours", "median_resolution_hours", "resolution_sla_pct",
] as const;

const TABS = [{ id: "by_team", label: "By team" }, { id: "by_priority", label: "By priority" }, { id: "by_agent", label: "By agent" }] as const;
type Tab = (typeof TABS)[number]["id"];

const pctCell = (v: number | null) => (v == null ? <Nil>No target</Nil> :
  <span style={{ color: v >= 90 ? T.success : v >= 60 ? T.warning : T.danger }}>{`${v}%`}</span>
);
// an average or median with nothing to average: say why, not "—"
const hrsCell = (v: number | null, none: string) => (v == null ? <Nil>{none}</Nil> : fmtH(v));
// the list filter a row opens: its team / priority / agent ("No team" / "No priority" = not set)
const rowFilter = (tab: Tab, r: TatRow): Drill =>
  tab === "by_agent" ? { agent: r.agent } : tab === "by_team" ? { team: r.group === "No team" ? NONE : r.group }
    : { priority: r.group === "No priority" ? NONE : r.group };

export function TatCard({ q, periodDays, periodLabel, drill }: { q: string; periodDays: number; periodLabel: string; drill?: DrillFn }) {
  const tat = useHd<Tat>(`/helpdesk/dashboard-tat?${q}`);
  const [tab, setTabParam] = useQueryParam<Tab>("tat", "by_team", TABS.map((t) => t.id)); // reload/Back keep it
  const setTab = (t: Tab) => setTabParam(t, { replace: true });
  const [busy, setBusy] = useState<"" | "csv" | "xlsx">("");
  const [err, setErr] = useState<string | null>(null);
  const [schedule, setSchedule] = useState<ScheduleEditor | null>(null);
  const rows = tat.data?.[tab] ?? [];

  const download = async (format: "csv" | "xlsx") => {
    setBusy(format); setErr(null);
    try {
      const res = await apiClient.get(`/helpdesk/dashboard-tat/export?format=${format}&${q}`, { responseType: "blob" });
      const url = URL.createObjectURL(res.data as Blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `helpdesk-dashboard-${tat.data?.from_date ?? ""}-to-${tat.data?.to_date ?? ""}.${format}`;
      a.click();
      URL.revokeObjectURL(url);
    } catch {
      setErr("The export could not be built. Try again, or refresh the dashboard.");
    } finally { setBusy(""); }
  };
  const openSchedule = () => setSchedule({
    mode: "new",
    source: { kind: "inline", snapshot: {
      dataset: "helpdesk_tat", columns: [...TAT_COLUMNS], logic: "AND", format: "xlsx",
      // a rolling window: every send covers the last N days before it runs
      filters: [{ col: "created_at", op: "after", value: `-${periodDays}d` }],
    } },
  });

  const actions = (
    <div className="flex flex-wrap gap-1.5">
      <Btn icon={<Download size={14} />} busy={busy === "csv"} onClick={() => download("csv")}>CSV</Btn>
      <Btn icon={<FileSpreadsheet size={14} />} busy={busy === "xlsx"} onClick={() => download("xlsx")}>Excel</Btn>
      <Btn icon={<CalendarClock size={14} />} onClick={openSchedule}>Schedule email</Btn>
    </div>
  );

  return (
    <Card title="Turnaround time (MIS / TAT)" sub={`Tickets created in the last ${periodLabel} · first response and resolution, wall-clock hours`} aside={actions}>
      <div className="mb-3">
        <HowThisWorks id="hd-tat">
          <b>First response</b> is the time from a ticket being raised to the first agent reply (or the first move to a paused
          or resolved status); <b>resolution</b> is raised to resolved. Both are wall-clock hours, the same as the KPI cards.
          The average and the median are shown side by side: a few very old tickets pull the average up but not the median.
          <b> Within SLA</b> is the share of tickets whose reply (or resolution) came before its SLA due time; tickets with no
          SLA target are not counted. Switch between team, priority and agent; agents see only their own row unless they are
          a Help Desk manager. <b>CSV</b> / <b>Excel</b> download this whole dashboard (KPIs plus every TAT row, with each
          agent&apos;s utilisation and first-contact resolution). <b>Schedule email</b> sends the TAT report on a timer
          (it always covers the last {periodDays} days before each send); manage it under Reports → Scheduled. For your own
          cut, open Reports → Report builder and pick <b>Help Desk TAT (MIS)</b> or <b>Help Desk Tickets</b>, which now
          includes first-response columns. Every name and number in the table opens the tickets it is computed over
          (an average opens the tickets that have that time; &quot;within SLA&quot; opens the ones with a target).
        </HowThisWorks>
      </div>
      {err && <p className="m-0 mb-2 text-[12px] text-rose-600">{err}</p>}
      <div role="tablist" aria-label="TAT breakdown" className="mb-2 inline-flex rounded-[9px] border border-[#E2E5EC] bg-white p-0.5">
        {TABS.map((t) => (
          <button key={t.id} type="button" role="tab" aria-selected={tab === t.id} onClick={() => setTab(t.id)}
            className={`rounded-[7px] px-2.5 py-1 text-[12px] font-semibold ${tab === t.id ? "bg-[#005B96] text-white" : "text-[#334155] hover:bg-[#F6F7FB]"}`}>
            {t.label}
          </button>
        ))}
      </div>
      {tat.loading && !tat.data ? <Loading rows={5} /> : tat.error && !tat.data ? (
        <Empty icon={<Inbox size={16} />} title="TAT unavailable" body={tat.error} compact />
      ) : rows.length === 0 ? (
        <Empty icon={<Inbox size={16} />} title="No tickets in this window"
          body={tab === "by_agent" ? "Rows appear once tickets created in this window are assigned to agents." : "Create or import tickets and their turnaround times show here."} compact />
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[760px] border-collapse text-[12px]">
            <thead>
              <tr className="text-[10.5px] uppercase tracking-[.04em] text-[#94A3B8]">
                <th scope="col" className="py-1 text-left font-semibold">{TABS.find((t) => t.id === tab)!.label.replace("By ", "")}</th>
                <th scope="col" className="py-1 text-right font-semibold">Tickets</th>
                <th scope="col" className="py-1 text-right font-semibold" title="Average time to first response">1st resp. avg</th>
                <th scope="col" className="py-1 text-right font-semibold" title="Median time to first response">median</th>
                <th scope="col" className="py-1 text-right font-semibold" title="First response before its SLA due time">within SLA</th>
                <th scope="col" className="py-1 text-right font-semibold" title="Average time to resolve">Resolution avg</th>
                <th scope="col" className="py-1 text-right font-semibold" title="Median time to resolve">median</th>
                <th scope="col" className="py-1 text-right font-semibold" title="Resolved before its SLA due time">within SLA</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => {
                // each value opens the tickets it is computed over (same window); the tooltip gives that count
                const go = (f: Drill, n: number | undefined) => (drill && n ? drill({ ...rowFilter(tab, r), ...f }) : undefined);
                const cell = (href: string | undefined, body: ReactNode, tip?: string) => href
                  ? <Link href={href} className="rounded-[4px] px-0.5 hover:bg-[#F6F7FB] hover:underline" title={tip}>{body}</Link> : <span title={tip}>{body}</span>;
                const fr = go(averageOf("response"), r.responded), res = go(averageOf("resolution"), r.resolved);
                const frTip = `Over ${plural(r.responded, "answered ticket")}`, resTip = `Over ${plural(r.resolved, "resolved ticket")}`;
                return (
                  <tr key={r.agent || r.group} className="border-t border-[#F1F3F7] tabular-nums text-[#334155]">
                    <td className="max-w-[220px] truncate py-1.5 pr-2 text-[#0F172A]">{cell(go({}, r.tickets), r.group, `Open the ${plural(r.tickets, "ticket")}`)}</td>
                    <td className="py-1.5 text-right">{cell(go({}, r.tickets), nfmt(r.tickets))}</td>
                    <td className="py-1.5 text-right">{cell(fr, hrsCell(r.avg_first_response_hours, "No replies"), frTip)}</td>
                    <td className="py-1.5 text-right">{cell(fr, hrsCell(r.median_first_response_hours, "No replies"), frTip)}</td>
                    <td className="py-1.5 text-right">{cell(go(percentOf("fr_target", r.first_response_judged), r.first_response_judged), pctCell(r.first_response_sla_pct), `Over ${plural(r.first_response_judged ?? 0, "ticket")} with a response target`)}</td>
                    <td className="py-1.5 text-right">{cell(res, hrsCell(r.avg_resolution_hours, "None resolved"), resTip)}</td>
                    <td className="py-1.5 text-right">{cell(res, hrsCell(r.median_resolution_hours, "None resolved"), resTip)}</td>
                    <td className="py-1.5 text-right">{cell(go(percentOf("res_target", r.resolution_judged), r.resolution_judged), pctCell(r.resolution_sla_pct), `Over ${plural(r.resolution_judged ?? 0, "ticket")} with a resolution target`)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      <ScheduleModal editor={schedule} onClose={() => setSchedule(null)} />
    </Card>
  );
}
