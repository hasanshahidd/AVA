"use client";

// Contracts covering a Help Desk ticket (right rail of the ticket page).
// Renders nothing when no live contract covers the ticket.
import { useEffect, useState } from "react";
import { FileSignature, Phone, Mail } from "lucide-react";
import { apiClient } from "@/lib/api";

type Covering = {
  id: number; reference: string; title: string; kind: string; covers_by: string;
  supplier_name?: string | null; supplier_phone?: string | null; supplier_email?: string | null;
  support_reference?: string | null; supplier_terms?: string | null; sla_id?: number | null;
  effective_status: string; next_end_date?: string | null; days_left?: number | null;
};

const BY: Record<string, string> = { asset: "covers this asset", customer: "covers this customer", department: "covers this department" };

export default function TicketContractsCard({ ticketId }: { ticketId: number }) {
  const [rows, setRows] = useState<Covering[]>([]);
  useEffect(() => {
    let live = true;
    apiClient.get(`/contracts/for-ticket/${ticketId}`)
      .then((r) => { if (live) setRows(Array.isArray(r.data) ? r.data : []); })
      .catch(() => { if (live) setRows([]); });   // no access or no contracts module: show nothing
    return () => { live = false; };
  }, [ticketId]);

  if (!rows.length) return null;
  return (
    <section className="rounded-xl border border-[#EEF1F5] bg-white p-4" aria-label="Contracts">
      <h3 className="m-0 mb-2 flex items-center gap-2 text-[13px] font-semibold text-[#0F172A]">
        <FileSignature size={15} className="text-[#005B96]" /> Contracts
      </h3>
      <ul className="m-0 list-none space-y-3 p-0">
        {rows.map((c) => (
          <li key={c.id} className="text-[12.5px]">
            <a href="/helpdesk/contracts" className="font-medium text-[#005B96] hover:underline">{c.title}</a>
            <div className="text-slate-500">{c.reference} · {BY[c.covers_by] || c.covers_by}
              {c.effective_status === "expiring_soon" && c.days_left != null && <span className="ml-1 text-amber-700">· ends in {c.days_left} days</span>}
            </div>
            {c.kind === "supplier" ? (
              <div className="mt-1 space-y-0.5 text-slate-600">
                <div>{c.supplier_name}{c.support_reference ? ` · ID ${c.support_reference}` : ""}</div>
                {c.supplier_terms && <div>{c.supplier_terms}</div>}
                {c.supplier_phone && <div className="flex items-center gap-1"><Phone size={12} />{c.supplier_phone}</div>}
                {c.supplier_email && <a href={`mailto:${c.supplier_email}`} className="flex items-center gap-1 text-[#005B96]"><Mail size={12} />{c.supplier_email}</a>}
              </div>
            ) : c.sla_id ? (
              <div className="mt-1 text-slate-600">Its SLA sets this ticket&apos;s deadlines.</div>
            ) : null}
          </li>
        ))}
      </ul>
    </section>
  );
}
