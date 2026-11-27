"use client";

// Ticket location (wave-e) for the property toolbar's "More" popover: site › building
// › floor picker, saved via POST /helpdesk/tickets/{id}/location, plus the linked CI's
// asset location (free text on the asset) when there is one.
import { useState } from "react";
import { hdCall } from "../../_admin";
import { LocationSelect } from "../../_location";

export function TicketLocation({ name, loc, onChanged }: {
  name: string; loc?: { id: number | null; path: string | null; ci_location: string | null } | null; onChanged: () => void;
}) {
  const [err, setErr] = useState<string | null>(null);
  const save = async (v: string) => {
    setErr(null);
    const r = await hdCall("post", `/helpdesk/tickets/${encodeURIComponent(name)}/location`, { location_id: v ? Number(v) : null });
    if (r.ok) onChanged(); else setErr(r.error || "Couldn't update the location.");
  };
  return (
    <div className="min-w-0">
      <div className="mb-1 truncate text-[10.5px] font-semibold uppercase tracking-wide text-slate-400">Location</div>
      <LocationSelect value={loc?.id ? String(loc.id) : ""} onChange={save} />
      {loc?.ci_location && <div className="mt-1 text-[11.5px] text-slate-500">CI asset location: <span className="font-medium text-slate-700">{loc.ci_location}</span></div>}
      {err && <div role="alert" className="mt-1 text-[11.5px] text-rose-600">{err}</div>}
    </div>
  );
}
