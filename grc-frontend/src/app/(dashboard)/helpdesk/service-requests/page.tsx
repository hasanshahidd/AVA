"use client";

/**
 * Help Desk — Service Requests (process === 'service_request').
 * Tickets list columns + the service-catalog category/subcategory pair.
 * Read GET /helpdesk/service-requests.
 */
import Link from "next/link";
import { useMemo, useRef } from "react";
import { ClipboardList, Inbox, Search } from "lucide-react";
import { Chip, PRIORITY_CHIP, ErrorBanner, Empty, Loading, PageHeader, SlaBadge, Table, slaNotApplicable, slaPaused, slaStatusLabel, timeAgo, useHd } from "../_ui";
import { Btn } from "../_admin";
import { NewTicketDialog } from "../_newticket";
import { useOverlayParam, useQueryParam } from "@/lib/useQueryParam";
import { useScrollRestore } from "../_scroll";
import { HowThisWorks } from "../_how";
import { ExportButtons } from "../_export";

export default function HelpDeskServiceRequests() {
  const { data, loading, error, reload } = useHd<{ tickets: any[] }>("/helpdesk/service-requests");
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
        String(t.request_category || "").toLowerCase().includes(needle),
    );
  }, [tickets, q]);

  return (
    <div ref={rootRef} className="flex flex-col gap-4 text-[#0F172A]">
      <PageHeader icon={ClipboardList} title="Service Requests" subtitle="Catalog requests — hardware, access, onboarding & more"
        actions={<><ExportButtons name="service-requests" rows={filtered} cols={[["#", (t) => t.name], ["Subject", (t) => t.subject], ["Status", (t) => t.status], ["Priority", (t) => t.priority], ["Category", (t) => t.request_category], ["Subcategory", (t) => t.request_subcategory], ["Team", (t) => t.team], ["Assignee", (t) => t.agent], ["Contact", (t) => t.contact], ["SLA status", (t) => slaStatusLabel(t.agreement_status)], ["Response by", (t) => t.response_by], ["Created", (t) => t.created]]} /><Btn variant="primary" onClick={newForm.open}>New request</Btn></>} />

      <HowThisWorks>
        A service request is a standard ask, such as new hardware, access or onboarding, rather than something broken. Requesters
        pick an item from the service catalogue in the portal, or an agent uses <b>New request</b>; the category and subcategory
        come from that catalogue item. Items that need sign-off wait for approval before work starts. Open a row to fulfil the
        request and resolve it. <b>CSV</b> and <b>Excel</b> download the rows shown, with your search applied.
      </HowThisWorks>

      {error && <ErrorBanner msg={error} />}

      <div className="relative max-w-sm">
        <Search size={15} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[#94A3B8]" />
        <input
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder="Search subject, #id or category…"
          className="w-full rounded-[9px] border border-[#E2E5EC] bg-white py-2 pl-9 pr-3 text-[13px] outline-none focus:border-[#005B96] focus:ring-2 focus:ring-[#005B96]/15"
        />
      </div>

      {loading ? (
        <Loading what="service requests" />
      ) : filtered.length === 0 ? (
        <Empty
          icon={Inbox}
          title={q ? "No service requests match your search" : "No service requests yet"}
          hint={q ? "Try a different term or clear the search box." : "Use New request to log one, or point staff to the portal Request page; catalogue requests land here."}
        />
      ) : (
        <Table head={["#", "Subject", "Status", "Priority", "Category", "Subcategory", "Team", "Assignee", "SLA", "Created"]}>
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
              <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{t.request_category || "—"}</td>
              <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{t.request_subcategory || "—"}</td>
              <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{t.team || "—"}</td>
              <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{t.agent || <span className="text-[#CBD5E1]">Unassigned</span>}</td>
              <td className="px-4 py-2.5"><SlaBadge due={t.response_by} done={/resolved|closed/i.test(t.status || "")} failed={t.agreement_status === "Failed"} na={slaNotApplicable(t)} paused={slaPaused(t)} /></td>
              <td className="px-4 py-2.5 text-[11.5px] text-[#94A3B8]">{timeAgo(t.created)}</td>
            </tr>
          ))}
        </Table>
      )}
      {showNew && (
        <NewTicketDialog open lockProcess="service_request" onClose={newForm.close} onCreated={reload} />
      )}
    </div>
  );
}
