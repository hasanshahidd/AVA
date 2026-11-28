"use client";

/** Ticket right rail: the ticket's linked records in external ITSM tools (two-way sync) and
 *  a "Send to <tool>" button per connection with sync on. Endpoint: /itsm-integrations/sync/tickets/{id}. */
import { useState } from "react";
import { ArrowLeftRight, ExternalLink, RefreshCw, Send } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { timeAgo, useHd } from "../../_ui";
import { Btn, FormError, hdCall } from "../../_admin";

type View = {
  links: { connection_id: number; label: string; external_id: string; external_url: string | null; last_synced_at: string | null; last_error: string | null }[];
  available: { connection_id: number; label: string; name: string }[];
};

export function ItsmSyncCard({ name }: { name: string }) {
  const { hasPermission } = usePermissions();
  const v = useHd<View>(`/itsm-integrations/sync/tickets/${encodeURIComponent(name)}`);
  const [busy, setBusy] = useState<number | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const data = v.data;
  if (!data || (data.links.length === 0 && data.available.length === 0)) return null;  // no two-way sync set up
  const canEdit = hasPermission("helpdesk:tickets:edit");
  const send = async (cid: number) => {
    setBusy(cid); setErr(null);
    const r = await hdCall("post", `/itsm-integrations/sync/tickets/${encodeURIComponent(name)}/push`, { connection_id: cid });
    setBusy(null);
    if (!r.ok) setErr(r.error || "Could not send the ticket.");
    v.reload();
  };
  return (
    <div className="rounded-lg border border-slate-200 bg-white p-3">
      <div className="mb-2 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-slate-400"><ArrowLeftRight size={13} /> External ITSM</div>
      <div className="space-y-2 text-[12.5px]">
        {data.links.map((l) => (
          <div key={l.connection_id} className="rounded-md bg-slate-50 px-2.5 py-2">
            <div className="flex items-center justify-between gap-2">
              <span className="font-medium text-slate-700">{l.label}</span>
              {l.external_url && /^https?:\/\//i.test(l.external_url) ? (
                <a href={l.external_url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 font-semibold text-[#005B96] hover:underline">
                  {l.external_id} <ExternalLink size={12} />
                </a>
              ) : <span className="font-semibold text-slate-700">{l.external_id}</span>}
            </div>
            <div className="mt-0.5 flex items-center justify-between gap-2 text-[11.5px] text-slate-500">
              <span>{l.last_synced_at ? `Synced ${timeAgo(l.last_synced_at)}` : "Waiting for first sync"}</span>
              {canEdit && <button type="button" onClick={() => send(l.connection_id)} disabled={busy === l.connection_id}
                className="inline-flex items-center gap-1 text-[#005B96] hover:underline disabled:opacity-50"><RefreshCw size={11} /> Sync now</button>}
            </div>
            {l.last_error && <div className="mt-1 text-[11.5px] text-rose-600">{l.last_error}</div>}
          </div>
        ))}
        {canEdit && data.available.map((a) => (
          <Btn key={a.connection_id} variant="ghost" icon={<Send size={13} />} busy={busy === a.connection_id}
            onClick={() => send(a.connection_id)} className="w-full">Send to {a.label}</Btn>
        ))}
        {data.links.length === 0 && <p className="m-0 text-[11.5px] text-slate-500">Sending creates the record there and keeps both in step: status, priority, assignee, comments and resolution.</p>}
        <FormError msg={err} />
      </div>
    </div>
  );
}
