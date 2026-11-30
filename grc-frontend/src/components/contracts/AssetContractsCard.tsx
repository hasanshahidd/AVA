"use client";

// Contracts that list this IT asset (asset detail → Overview). GET /contracts/for-asset/{id}.
// Hidden for users without Help Desk access (the read needs helpdesk:tickets:view).
import { useEffect, useState } from "react";
import Link from "next/link";
import { FileSignature, Mail, Phone } from "lucide-react";
import { apiClient } from "@/lib/api";

type Row = {
  id: number; reference: string; title: string; kind: string; supplier_name?: string | null;
  supplier_phone?: string | null; supplier_email?: string | null; support_reference?: string | null;
  effective_status: string; next_end_date?: string | null; days_left?: number | null;
};

const STATUS: Record<string, [string, string]> = {
  active: ["Active", "bg-emerald-50 text-emerald-700"], expiring_soon: ["Expiring soon", "bg-amber-50 text-amber-700"],
  expired: ["Expired", "bg-rose-50 text-rose-700"], pending: ["Not started", "bg-sky-50 text-sky-700"],
  draft: ["Draft", "bg-slate-100 text-slate-600"], terminated: ["Terminated", "bg-slate-100 text-slate-500"],
};

export default function AssetContractsCard({ assetId }: { assetId: number }) {
  const [rows, setRows] = useState<Row[] | null>(null);
  useEffect(() => {
    let live = true;
    apiClient.get(`/contracts/for-asset/${assetId}`)
      .then((r) => { if (live) setRows(Array.isArray(r.data) ? r.data : []); })
      .catch(() => { if (live) setRows(null); });   // no Help Desk access: no card
    return () => { live = false; };
  }, [assetId]);

  if (rows === null) return null;
  return (
    <section className="mt-3 rounded-xl border border-[#EEF1F5] bg-white p-4" aria-label="Contracts">
      <h3 className="m-0 mb-2 flex items-center gap-2 text-[13px] font-semibold text-[#0F172A]">
        <FileSignature size={15} className="text-[#005B96]" /> Contracts
      </h3>
      {rows.length === 0 ? (
        <p className="m-0 text-[12.5px] text-slate-500">
          No contract covers this asset yet. To add one, open{" "}
          <Link href="/helpdesk/contracts" className="font-medium text-[#005B96] hover:underline">Help Desk → Contracts</Link>,
          edit the contract and tick this asset under <b>Covered assets</b>. Tickets on the asset then show the
          supplier&apos;s support details.
        </p>
      ) : (
        <ul className="m-0 grid list-none gap-3 p-0 sm:grid-cols-2">
          {rows.map((c) => {
            const [label, cls] = STATUS[c.effective_status] || STATUS.active;
            return (
              <li key={c.id} className="rounded-lg border border-slate-100 p-3 text-[12.5px]">
                <div className="flex items-start justify-between gap-2">
                  <Link href="/helpdesk/contracts" className="font-medium text-[#005B96] hover:underline">{c.title}</Link>
                  <span className={`shrink-0 rounded-full px-2 py-0.5 text-[11px] font-medium ${cls}`}>{label}</span>
                </div>
                <div className="text-slate-500">{c.reference}
                  {c.next_end_date && <> · ends {c.next_end_date.slice(0, 10)}{c.days_left != null && c.days_left >= 0 ? ` (${c.days_left} days)` : ""}</>}
                </div>
                {c.kind === "supplier" && (
                  <div className="mt-1 space-y-0.5 text-slate-600">
                    {c.supplier_name && <div>{c.supplier_name}{c.support_reference ? ` · ID ${c.support_reference}` : ""}</div>}
                    {c.supplier_phone && <div className="flex items-center gap-1"><Phone size={12} />{c.supplier_phone}</div>}
                    {c.supplier_email && <a href={`mailto:${c.supplier_email}`} className="flex items-center gap-1 text-[#005B96]"><Mail size={12} />{c.supplier_email}</a>}
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
