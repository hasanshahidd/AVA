"use client";

/** CI impact across the CMDB dependency graph (r18): the business services and CIs downstream of a ticket's CIs or
 *  of one CI, each with the path that explains it, counts by criticality and (on a ticket) the open incidents
 *  already on them. One block for the change (Risk step), the incident Details tab and the CMDB CI. Reads
 *  GET /helpdesk/tickets/{id}/impact or GET /helpdesk/admin/cmdb/cis/{id}/impact. Private file: not a route. */
import { useState } from "react";
import Link from "next/link";
import { ChevronRight } from "lucide-react";
import { Chip, PRIORITY_CHIP, useHd } from "./_ui";
import { CRIT_CHIP, MiniBadge } from "./_ci";
import { HowThisWorks } from "./_how";

type Step = { kind: "ci" | "service"; id: number; name: string; label: string | null };
type Hit = { id: number; name: string; criticality: string; pci: boolean; internet_facing: boolean; path: Step[]; direct?: boolean; ci_type?: string | null };
type Impact = {
  roots: { id: number; name: string }[]; cis: Hit[]; services: Hit[]; truncated: boolean; max_depth: number; max_nodes: number;
  by_criticality: { services: { criticality: string; count: number }[]; cis: { criticality: string; count: number }[] };
  open_incidents?: { count: number; items: { name: string; subject: string; priority: string | null; status: string | null }[] };
};

const SHOW = 6;

function Path({ steps }: { steps: Step[] }) {
  return (
    <span className="flex flex-wrap items-center gap-x-1 text-[11px] text-slate-500">
      {steps.map((s, i) => (
        <span key={`${s.kind}-${s.id}-${i}`} className="inline-flex items-center gap-1">
          {s.label && <><ChevronRight size={11} className="text-slate-300" /><span className="italic">{s.label}</span><ChevronRight size={11} className="text-slate-300" /></>}
          <span className={s.kind === "service" ? "font-semibold text-slate-700" : "text-slate-600"}>{s.name}</span>
        </span>
      ))}
    </span>
  );
}

function Row({ h }: { h: Hit }) {
  return (
    <li className="px-3 py-1.5">
      <div className="flex flex-wrap items-center gap-1.5 text-[12.5px]">
        <span className="min-w-0 truncate font-medium text-[#0F172A]">{h.name}</span>
        <MiniBadge className={CRIT_CHIP[h.criticality.toLowerCase()] || "bg-slate-100 text-slate-500"}>{h.criticality}</MiniBadge>
        {h.internet_facing && <MiniBadge className="bg-rose-50 text-rose-700">Internet-facing</MiniBadge>}
        {h.pci && <MiniBadge className="bg-violet-50 text-violet-700">PCI</MiniBadge>}
        {h.direct && <MiniBadge className="bg-slate-100 text-slate-600">Directly affected</MiniBadge>}
      </div>
      <Path steps={h.path} />
    </li>
  );
}

function List({ title, items, none }: { title: string; items: Hit[]; none: string }) {
  const [all, setAll] = useState(false);
  const shown = all ? items : items.slice(0, SHOW);
  return (
    <div>
      <div className="mb-1 text-[11px] font-medium text-slate-400">{title} ({items.length})</div>
      {items.length === 0 ? <p className="m-0 text-[12px] text-slate-400">{none}</p> : (
        <ul className="divide-y divide-slate-100 overflow-hidden rounded-lg border border-slate-200">
          {shown.map((h) => <Row key={h.id} h={h} />)}
          {items.length > SHOW && (
            <li className="px-3 py-1"><button type="button" onClick={() => setAll(!all)} className="text-[11.5px] font-semibold text-[#005B96] hover:underline">
              {all ? "Show fewer" : `Show all ${items.length}`}</button></li>
          )}
        </ul>
      )}
    </div>
  );
}

export function ImpactBlock({ path, title }: { path: string; title: string }) {
  const { data, loading, error } = useHd<Impact>(path);
  if (loading) return <p className="m-0 text-[12px] text-slate-400">Loading impact…</p>;
  if (error || !data) return <p className="m-0 text-[12px] text-slate-400">{error || "Impact is not available."}</p>;
  const counts = data.by_criticality.services;
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-1.5 text-[12px] text-slate-600">
        <span className="font-semibold text-[#0F172A]">{title}</span>
        {data.roots.length === 0 ? <span>No configuration item is linked yet.</span> : (
          <>
            <span>from {data.roots.map((r) => r.name).join(", ")}:</span>
            {counts.length === 0 ? <span>no business service.</span> : counts.map((c) => (
              <MiniBadge key={c.criticality} className={CRIT_CHIP[c.criticality.toLowerCase()] || "bg-slate-100 text-slate-500"}>{c.count} {c.criticality}</MiniBadge>
            ))}
          </>
        )}
        <span className="ml-auto"><HowThisWorks compact>
          Follows the CMDB relationships from the configuration items above to everything that relies on them: what runs on,
          is hosted on, installed on, depends on or is part of them, and what they contain. A business service is affected when
          any of those CIs serves it. Each line shows the path that explains it. Relationship types that are none of these
          (for example Connected to) are not followed. The walk stops after {data.max_depth} hops or {data.max_nodes} CIs.
          The CAB check and the AI risk assessment use the same result.
        </HowThisWorks></span>
      </div>
      {data.roots.length > 0 && (
        <div className="grid gap-3 xl:grid-cols-2">
          <List title="Business services" items={data.services} none="No business service depends on these CIs." />
          <List title="Downstream CIs" items={data.cis} none="Nothing in the CMDB depends on these CIs." />
        </div>
      )}
      {data.truncated && <p className="m-0 text-[11.5px] text-amber-700">The graph is larger than the limit, so this list stops there.</p>}
      {data.open_incidents && data.open_incidents.count > 0 && (
        <div>
          <div className="mb-1 text-[11px] font-medium text-slate-400">Open incidents on these CIs ({data.open_incidents.count})</div>
          <ul className="divide-y divide-slate-100 overflow-hidden rounded-lg border border-slate-200">
            {data.open_incidents.items.map((t) => (
              <li key={t.name} className="flex items-center gap-2 px-3 py-1.5 text-[12.5px]">
                {t.status && <Chip value={t.status} />}
                {t.priority && <Chip value={t.priority} map={PRIORITY_CHIP} />}
                <Link href={`/helpdesk/tickets/${encodeURIComponent(t.name)}`} className="min-w-0 flex-1 truncate font-medium text-[#0F172A] hover:text-[#005B96]">
                  #{t.name} {t.subject}
                </Link>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
