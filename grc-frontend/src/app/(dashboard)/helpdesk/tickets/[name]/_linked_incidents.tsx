"use client";

/** owner G2: a problem's Conversation opens with the incidents it explains: how many, who they affect, how often
 *  and the latest updates (each opens its incident). Reads the detail's related block (relations._ref). Private. */
import Link from "next/link";
import { AlertCircle } from "lucide-react";
import { Chip, timeAgo } from "../../_ui";
import { fmtDateTime } from "../../_dates";
import { Card, Empty } from "./_kit";
import { SameCause } from "./_same_cause";

type Inc = { name: string; subject?: string | null; status?: string | null; requester?: string | null; created?: string | null; modified?: string | null };

/** r16: `name` adds the same-cause suggestions ("Link more incidents") under the list. */
export function LinkedIncidents({ related, name, onDone }: { related?: { incidents?: Inc[] } | null; name?: string; onDone?: (m: string) => void }) {
  const more = name ? <div className="mt-3"><SameCause name={name} onDone={(m) => onDone?.(m)} /></div> : null;
  const rows = [...(related?.incidents || [])].sort((a, b) => String(b.modified || "").localeCompare(String(a.modified || "")));
  if (!rows.length) {
    return (
      <Card title="Linked incidents" icon={<AlertCircle size={14} className="text-slate-400" />}>
        <Empty title="No incidents linked yet">Link the incidents this problem explains (Root cause → Problem record → Edit all). Their summary and latest updates show here.</Empty>
        {more}
      </Card>
    );
  }
  const people = new Set(rows.map((r) => (r.requester || "").toLowerCase()).filter(Boolean));
  const first = rows.map((r) => r.created).filter(Boolean).sort()[0];
  return (
    <Card title={`Linked incidents (${rows.length})`} icon={<AlertCircle size={14} className="text-slate-400" />}
      sub={`${people.size} ${people.size === 1 ? "person" : "people"} affected${first ? ` · first reported ${fmtDateTime(first)}` : ""} · newest update first`}>
      <ul className="m-0 list-none space-y-1.5 p-0">
        {rows.slice(0, 8).map((r) => (
          <li key={r.name} className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[12.5px]">
            <Link href={`/helpdesk/tickets/${encodeURIComponent(r.name)}`} className="font-mono text-[11.5px] text-[#005B96] hover:underline">#{r.name}</Link>
            <Link href={`/helpdesk/tickets/${encodeURIComponent(r.name)}`} className="min-w-0 flex-1 truncate font-medium text-slate-700 hover:text-[#005B96]" title={r.subject || undefined}>{r.subject || "(no subject)"}</Link>
            {r.status && <Chip value={r.status} />}
            <span className="text-[11.5px] text-slate-500">{r.requester || "Unknown requester"} · updated {timeAgo(r.modified)}</span>
          </li>
        ))}
      </ul>
      {rows.length > 8 && <p className="m-0 mt-2 text-[11.5px] text-slate-500">and {rows.length - 8} more in the Related tab.</p>}
      {more}
    </Card>
  );
}
