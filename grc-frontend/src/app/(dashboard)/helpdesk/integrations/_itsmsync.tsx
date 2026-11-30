"use client";

// Integrations > Two-way ITSM sync: every ticketing connector (ServiceNow, Jira, BMC Helix,
// Halo, Broadcom, Freshservice, Zendesk, ManageEngine) with its sync state, linking to the
// per-connection mapping screen at /helpdesk/integrations/itsm-sync/{id}.
import Link from "next/link";
import { ArrowLeftRight, Settings2 } from "lucide-react";
import { Section } from "../_admin";
import { Empty, ErrorBanner, Loading, Table, timeAgo, useHd } from "../_ui";

type Conn = {
  id: number; name: string; label: string; active: boolean; enabled: boolean; auto_create: boolean;
  linked_tickets: number; errors_24h: number; last_poll_at: string | null;
};

export function ItsmSyncSection() {
  const conns = useHd<Conn[]>("/itsm-integrations/sync/connections");
  const rows = Array.isArray(conns.data) ? conns.data : [];
  return (
    <Section title="Two-way ITSM sync"
      description="Keep Help Desk tickets and their copies in ServiceNow, Jira, BMC Helix and other ticketing tools in step, both ways."
      action={<Link href="/helpdesk/integrations/connectors?cat=ticketing" className="inline-flex h-8 items-center rounded-[9px] border border-[#E2E5EC] bg-white px-3 text-[12.5px] font-semibold text-[#334155] hover:bg-[#F6F7FB]">Connect a ticketing tool</Link>}>
      {conns.error ? <ErrorBanner msg={conns.error} /> : conns.loading ? <Loading what="ticketing connections" /> : rows.length === 0 ? (
        <div className="space-y-2">
          <Empty icon={ArrowLeftRight} title="Connect your ticketing tool first"
            hint="Connect ServiceNow, Jira Service Management, BMC Helix, Halo, Broadcom, Freshservice, Zendesk, ManageEngine or TOPdesk first, then come back here to set up two-way sync." />
          <p className="m-0 text-center text-[12.5px]"><Link href="/helpdesk/integrations/connectors?cat=ticketing" className="font-medium text-[#005B96] underline">Open the ticketing connectors</Link></p>
        </div>
      ) : (
        <Table head={["Connection", "Two-way sync", "Linked tickets", "Errors (24h)", "Last poll", ""]}>
          {rows.map((c) => (
            <tr key={c.id} className="hover:bg-slate-50">
              <td className="px-4 py-2.5 font-medium">{c.name}<div className="text-[12px] font-normal text-slate-500">{c.label}{!c.active && " · connector paused"}</div></td>
              <td className="px-4 py-2.5">
                <span className={`rounded-full px-2 py-0.5 text-[11.5px] font-semibold ${c.enabled ? "bg-emerald-50 text-emerald-700" : "bg-slate-100 text-slate-500"}`}>
                  {c.enabled ? (c.auto_create ? "On · every new ticket" : "On") : "Off"}
                </span>
              </td>
              <td className="px-4 py-2.5 text-slate-600">{c.linked_tickets}</td>
              <td className={`px-4 py-2.5 ${c.errors_24h ? "font-semibold text-rose-600" : "text-slate-600"}`}>{c.errors_24h}</td>
              <td className="px-4 py-2.5 text-slate-600">{c.last_poll_at ? timeAgo(c.last_poll_at) : "Not yet"}</td>
              <td className="px-4 py-2.5 text-right">
                <Link href={`/helpdesk/integrations/itsm-sync/${c.id}`}
                  className="inline-flex h-8 items-center gap-1.5 rounded-[9px] border border-[#E2E5EC] bg-white px-3 text-[12.5px] font-semibold text-[#334155] hover:bg-[#F6F7FB]">
                  <Settings2 size={14} /> {c.enabled ? "Mapping and log" : "Set up sync"}
                </Link>
              </td>
            </tr>
          ))}
        </Table>
      )}
    </Section>
  );
}
