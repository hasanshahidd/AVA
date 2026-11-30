"use client";

/**
 * Help Desk — Incidents (process === 'incident').
 * The all-process Tickets list columns + the ITIL impact/urgency pair. Rows link
 * to the shared ticket detail for the conversation. Read GET /helpdesk/incidents.
 */
import Link from "next/link";
import { useMemo, useRef } from "react";
import { AlertCircle, Inbox, Search } from "lucide-react";
import { Chip, PRIORITY_CHIP, ErrorBanner, Empty, Loading, PageHeader, SlaBadge, Table, slaNotApplicable, slaPaused, slaStatusLabel, timeAgo, useHd } from "../_ui";
import { useScrollRestore } from "../_scroll";
import { Btn } from "../_admin";
import { NewTicketDialog } from "../_newticket";
import { useOverlayParam, useQueryParam } from "@/lib/useQueryParam";
import { HowThisWorks } from "../_how";
import { ExportButtons } from "../_export";
import { humanize, impactUrgency } from "@/lib/hdFormat";

export default function HelpDeskIncidents() {
  const { data, loading, error, reload } = useHd<{ tickets: any[] }>("/helpdesk/incidents");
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
      (t) =>
        String(t.subject || "").toLowerCase().includes(needle) ||
        String(t.name || "").includes(needle) ||
        String(t.contact || "").toLowerCase().includes(needle),
    );
  }, [tickets, q]);

  return (
    <div ref={rootRef} className="flex flex-col gap-4 text-[#0F172A]">
      <PageHeader icon={AlertCircle} title="Incidents" subtitle="Unplanned disruptions — triaged by impact & urgency"
        actions={<><ExportButtons name="incidents" rows={filtered} cols={[["#", (t) => t.name], ["Subject", (t) => t.subject], ["Status", (t) => t.status], ["Priority", (t) => t.priority], ["Impact", (t) => humanize(t.impact)], ["Urgency", (t) => humanize(t.urgency)], ["Team", (t) => t.team], ["Assignee", (t) => t.agent], ["Contact", (t) => t.contact], ["SLA status", (t) => slaStatusLabel(t.agreement_status)], ["Response by", (t) => t.response_by], ["Resolution by", (t) => t.resolution_by], ["Created", (t) => t.created]]} /><Btn variant="primary" onClick={newForm.open}>New incident</Btn></>} />

      <HowThisWorks>
        An incident is an unplanned disruption: something that used to work and now doesn&apos;t. Use <b>New incident</b> and set
        impact and urgency; the priority is worked out from those two and drives the SLA clock shown in the SLA column. An incident
        with a team is auto-assigned to one of that team&apos;s agents; without a team it stays Unassigned until someone picks it up. Open a row to reply,
        assign, escalate or resolve it on the ticket page. <b>CSV</b> and <b>Excel</b> download the rows shown, with your search applied.
      </HowThisWorks>

      {error && <ErrorBanner msg={error} />}

      <div className="relative max-w-sm">
        <Search size={15} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[#94A3B8]" />
        <input
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder="Search subject, #id or contact…"
          className="w-full rounded-[9px] border border-[#E2E5EC] bg-white py-2 pl-9 pr-3 text-[13px] outline-none focus:border-[#005B96] focus:ring-2 focus:ring-[#005B96]/15"
        />
      </div>

      {loading ? (
        <Loading what="incidents" />
      ) : filtered.length === 0 ? (
        <Empty
          icon={Inbox}
          title={q ? "No incidents match your search" : "No incidents yet"}
          hint={q ? "Try a different term or clear the search box." : "Use New incident to log the first one; tickets raised as incidents anywhere in the Help Desk also land here."}
        />
      ) : (
        <Table head={["#", "Subject", "Status", "Priority", "Impact · urgency", "Team", "Assignee", "SLA", "Created"]}>
          {filtered.map((t) => (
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
              <td className="whitespace-nowrap px-4 py-2.5 text-[12.5px] text-[#475569]">{impactUrgency(t.impact, t.urgency) || "—"}</td>
              <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{t.team || "—"}</td>
              <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{t.agent || <span className="text-[#CBD5E1]">Unassigned</span>}</td>
              <td className="px-4 py-2.5"><SlaBadge due={t.response_by} done={/resolved|closed/i.test(t.status || "")} failed={t.agreement_status === "Failed"} na={slaNotApplicable(t)} paused={slaPaused(t)} /></td>
              <td className="px-4 py-2.5 text-[11.5px] text-[#94A3B8]">{timeAgo(t.created)}</td>
            </tr>
          ))}
        </Table>
      )}
      {showNew && (
        <NewTicketDialog open lockProcess="incident" onClose={newForm.close} onCreated={reload} />
      )}
    </div>
  );
}
