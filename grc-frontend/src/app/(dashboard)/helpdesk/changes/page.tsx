"use client";

/**
 * Help Desk — Changes (process === 'change').
 * Tickets list columns + the approval_state badge, change_type, planned window,
 * and a per-row action menu driving the §5 approval transitions. The row subject
 * links to the shared ticket detail. Read GET /helpdesk/changes.
 */
import Link from "next/link";
import { useMemo, useRef } from "react";
import { CalendarDays, GitPullRequest, Inbox, Rocket, Search, ShieldAlert } from "lucide-react";
import { Chip, PRIORITY_CHIP, ErrorBanner, Empty, Loading, PageHeader, SlaBadge, Table, changeSlaWaiting, slaNotApplicable, slaPaused, slaStatusLabel, timeAgo, useHd, utcDate } from "../_ui";
import { Btn } from "../_admin";
import { ChangeActions } from "./_actions";
import { NewTicketDialog } from "../_newticket";
import { useOverlayParam, useQueryParam } from "@/lib/useQueryParam";
import { useScrollRestore } from "../_scroll";
import { HowThisWorks } from "../_how";
import { ExportButtons } from "../_export";
import { fmtDateTime, toDate } from "../_dates";

const fmt = (v?: string | null) => {
  if (!v) return null;
  return toDate(v) ? fmtDateTime(v) : null;
};
function PlannedWindow({ start, end }: { start?: string | null; end?: string | null }) {
  const s = fmt(start), e = fmt(end);
  if (!s && !e) return <span className="text-[#CBD5E1]">—</span>;
  return <span className="text-[12px] text-[#475569]">{s || "?"} → {e || "?"}</span>;
}

export default function HelpDeskChanges() {
  const { data, loading, error, reload } = useHd<{ tickets: any[] }>("/helpdesk/changes");
  // r10: the search lives in the URL and the scroll is kept, so a ticket's Back lands on the same rows
  const [q, setQParam] = useQueryParam<string>("q", "");
  const setQ = (v: string) => setQParam(v || null, { replace: true });
  const rootRef = useRef<HTMLDivElement>(null);
  useScrollRestore(rootRef, !loading);
  const newForm = useOverlayParam("new"); // ?new=1: browser Back closes the form, not the page
  const showNew = newForm.isOpen;

  const tickets = data?.tickets || [];
  const filtered = useMemo(() => {
    const needle = q.trim().toLowerCase().replace(/^#/, "");
    if (!needle) return tickets;
    return tickets.filter(
      (t) => String(t.subject || "").toLowerCase().includes(needle) || String(t.name || "").includes(needle),
    );
  }, [tickets, q]);

  return (
    <div ref={rootRef} className="flex flex-col gap-4 text-[#0F172A]">
      <PageHeader icon={GitPullRequest} title="Changes" subtitle="Planned changes moving through the approval workflow"
        actions={<><Link href="/helpdesk/changes/calendar" className="inline-flex h-8 items-center gap-1.5 rounded-[9px] border border-[#E2E5EC] bg-white px-3 text-[12.5px] font-semibold text-[#334155] hover:bg-[#F6F7FB]"><CalendarDays size={14} /> Calendar</Link><Link href="/helpdesk/releases" className="inline-flex h-8 items-center gap-1.5 rounded-[9px] border border-[#E2E5EC] bg-white px-3 text-[12.5px] font-semibold text-[#334155] hover:bg-[#F6F7FB]"><Rocket size={14} /> Releases</Link><ExportButtons name="changes" rows={filtered} cols={[["#", (t) => t.name], ["Subject", (t) => t.subject], ["Approval", (t) => t.approval_state], ["Type", (t) => t.change_type], ["Risk", (t) => t.change_risk], ["Planned start", (t) => t.planned_start], ["Planned end", (t) => t.planned_end], ["Priority", (t) => t.priority], ["Status", (t) => t.status], ["SLA status", (t) => slaStatusLabel(t.agreement_status)], ["Created", (t) => t.created]]} /><Btn variant="primary" onClick={newForm.open}>New change</Btn></>} />

      <HowThisWorks>
        A change is a planned modification to a service or system. Create it with <b>New change</b>; it starts as a draft. Use the
        row&apos;s action menu to move it along: submit for approval, approve or reject, schedule the window, start, review, and
        close with a post-implementation review. Only the next allowed steps are offered at each stage. <b>Calendar</b> shows
        scheduled windows and clashes; <b>Releases</b> groups changes that ship together. <b>CSV</b> and <b>Excel</b> download the rows shown, with your search applied.
      </HowThisWorks>

      {error && <ErrorBanner msg={error} />}

      <div className="relative max-w-sm">
        <Search size={15} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[#94A3B8]" />
        <input
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder="Search subject or #id…"
          className="w-full rounded-[9px] border border-[#E2E5EC] bg-white py-2 pl-9 pr-3 text-[13px] outline-none focus:border-[#005B96] focus:ring-2 focus:ring-[#005B96]/15"
        />
      </div>

      {loading ? (
        <Loading what="changes" />
      ) : filtered.length === 0 ? (
        <Empty
          icon={Inbox}
          title={q ? "No changes match your search" : "No changes yet"}
          hint={q ? "Try a different term or clear the search box." : "Use New change to draft the first change request, then submit it for approval."}
        />
      ) : (
        <Table head={["#", "Subject", "Status", "Type", "Planned window", "Priority", "SLA", "Created", ""]}>
          {filtered.map((t) => (
            <tr key={t.name} className="hover:bg-[#F9FAFC]">
              <td className="px-4 py-2.5 font-mono text-[11px] text-[#94A3B8]">
                <Link href={`/helpdesk/tickets/${encodeURIComponent(t.name)}`} className="hover:text-[#005B96]">#{t.name}</Link>
              </td>
              <td className="px-4 py-2.5">
                <Link href={`/helpdesk/tickets/${encodeURIComponent(t.name)}`} className="font-medium text-[#0F172A] hover:text-[#005B96]">
                  {t.subject || "(no subject)"}
                </Link>
                {t.escalation_reason && (
                  <div className="mt-1 inline-flex max-w-xs items-start gap-1 rounded-md border border-amber-200 bg-amber-50 px-2 py-0.5 text-[11px] font-medium text-amber-800">
                    <ShieldAlert size={12} className="mt-0.5 shrink-0" /> {t.escalation_reason}
                  </div>
                )}
              </td>
              {/* r9: the real status (it follows the approval lifecycle), as on the ticket, list and reports */}
              <td className="px-4 py-2.5"><Chip value={t.status} /></td>
              <td className="px-4 py-2.5 text-[12.5px] capitalize text-[#475569]">{t.change_type || "—"}</td>
              <td className="px-4 py-2.5"><PlannedWindow start={t.planned_start} end={t.planned_end} /></td>
              <td className="px-4 py-2.5"><Chip value={t.priority} map={PRIORITY_CHIP} /></td>
              <td className="px-4 py-2.5"><SlaBadge due={t.resolution_by || t.response_by} done={/resolved|closed/i.test(t.status || "")} failed={t.agreement_status === "Failed"} waiting={changeSlaWaiting(t)} na={slaNotApplicable(t)} paused={slaPaused(t)} /></td>
              <td className="px-4 py-2.5 text-[11.5px] text-[#94A3B8]">{timeAgo(t.created)}</td>
              <td className="px-4 py-2.5 text-right"><ChangeActions change={t} onChanged={reload} /></td>
            </tr>
          ))}
        </Table>
      )}
      {showNew && (
        <NewTicketDialog open lockProcess="change" onClose={newForm.close} onCreated={reload} />
      )}
    </div>
  );
}
