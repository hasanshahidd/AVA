"use client";

/**
 * Help Desk — Problems (process === 'problem').
 * Tickets list columns + known-error badge, linked-incident count and whether a
 * root cause is recorded. A per-row "Manage" opens the process panel; the row
 * subject links to the shared ticket detail. Read GET /helpdesk/problems.
 */
import Link from "next/link";
import { useMemo, useRef, useState } from "react";
import { Bug, Inbox, Search } from "lucide-react";
import { Chip, PRIORITY_CHIP, ErrorBanner, Empty, Loading, PageHeader, SlaBadge, Table, slaNotApplicable, slaPaused, slaStatusLabel, timeAgo, useHd } from "../_ui";
import { Btn } from "../_admin";
import { ProblemPanel, linkedIds } from "./_panel";
import { NewTicketDialog } from "../_newticket";
import { useOverlayParam, useQueryParam } from "@/lib/useQueryParam";
import { useScrollRestore } from "../_scroll";
import { HowThisWorks } from "../_how";
import { ExportButtons } from "../_export";

export default function HelpDeskProblems() {
  const { data, loading, error, reload } = useHd<{ tickets: any[] }>("/helpdesk/problems");
  // r10: the search lives in the URL and the scroll is kept, so a ticket's Back lands on the same rows
  const [q, setQParam] = useQueryParam<string>("q", "");
  const setQ = (v: string) => setQParam(v || null, { replace: true });
  const rootRef = useRef<HTMLDivElement>(null);
  useScrollRestore(rootRef, !loading);
  const [active, setActive] = useState<any | null>(null);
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
      <PageHeader icon={Bug} title="Problems" subtitle="Root-cause investigations behind recurring incidents"
        actions={<><ExportButtons name="problems" rows={filtered} cols={[["#", (t) => t.name], ["Subject", (t) => t.subject], ["Status", (t) => t.status], ["Priority", (t) => t.priority], ["Known error", (t) => (t.known_error ? "Yes" : "No")], ["Linked incidents", (t) => linkedIds(t.linked_incident_ids).length], ["Root cause", (t) => (t.root_cause ? "Recorded" : "Pending")], ["SLA status", (t) => slaStatusLabel(t.agreement_status)], ["Created", (t) => t.created]]} /><Btn variant="primary" onClick={newForm.open}>New problem</Btn></>} />

      <HowThisWorks>
        A problem is the investigation into why incidents keep happening. Raise one with <b>New problem</b>, then use <b>Manage</b>
        on its row to record the symptom, root cause, workaround and fix, and to link the incidents it explains. Marking it a
        <b> known error</b> tells agents a documented workaround exists. The conversation and status changes live on the ticket page
        (click the subject). <b>CSV</b> and <b>Excel</b> download the rows shown, with your search applied.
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
        <Loading what="problems" />
      ) : filtered.length === 0 ? (
        <Empty
          icon={Inbox}
          title={q ? "No problems match your search" : "No problems yet"}
          hint={q ? "Try a different term or clear the search box." : "When the same incident keeps coming back, use New problem to start the root-cause investigation."}
        />
      ) : (
        <Table head={["#", "Subject", "Status", "Priority", "Known error", "Incidents", "Root cause", "SLA", "Created", ""]}>
          {filtered.map((t) => {
            const ids = linkedIds(t.linked_incident_ids);
            return (
              <tr key={t.name} className="hover:bg-[#F9FAFC]">
                <td className="px-4 py-2.5 font-mono text-[11px] text-[#94A3B8]">
                  <Link href={`/helpdesk/tickets/${encodeURIComponent(t.name)}`} className="hover:text-[#005B96]">#{t.name}</Link>
                </td>
                <td className="px-4 py-2.5">
                  <Link href={`/helpdesk/tickets/${encodeURIComponent(t.name)}`} className="font-medium text-[#0F172A] hover:text-[#005B96]">
                    {t.subject || "(no subject)"}
                  </Link>
                </td>
                <td className="px-4 py-2.5"><Chip value={t.status} /></td>
                <td className="px-4 py-2.5"><Chip value={t.priority} map={PRIORITY_CHIP} /></td>
                <td className="px-4 py-2.5">
                  {t.known_error
                    ? <span className="inline-flex rounded-full bg-rose-100 px-2 py-0.5 text-xs font-medium text-rose-700">Known error</span>
                    : <span className="text-[#CBD5E1]">—</span>}
                </td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{ids.length || <span className="text-[#CBD5E1]">0</span>}</td>
                <td className="px-4 py-2.5">
                  {t.root_cause
                    ? <span className="inline-flex rounded-full bg-emerald-50 px-2 py-0.5 text-xs font-medium text-emerald-700">Recorded</span>
                    : <span className="inline-flex rounded-full bg-slate-100 px-2 py-0.5 text-xs font-medium text-slate-500">Pending</span>}
                </td>
                <td className="px-4 py-2.5"><SlaBadge due={t.response_by} done={/resolved|closed/i.test(t.status || "")} failed={t.agreement_status === "Failed"} na={slaNotApplicable(t)} paused={slaPaused(t)} /></td>
                <td className="px-4 py-2.5 text-[11.5px] text-[#94A3B8]">{timeAgo(t.created)}</td>
                <td className="px-4 py-2.5 text-right">
                  <Btn variant="ghost" onClick={() => setActive(t)}>Manage</Btn>
                </td>
              </tr>
            );
          })}
        </Table>
      )}

      {active && (
        <ProblemPanel
          problem={active}
          onClose={() => setActive(null)}
          onChanged={() => { setActive(null); reload(); }}
        />
      )}
      {showNew && (
        <NewTicketDialog
          open
          lockProcess="problem"
          onClose={newForm.close}
          onCreated={reload}
        />
      )}
    </div>
  );
}
