"use client";

/** AI classification waiting on a ticket (ai-fill): a ticket that arrived by email, WhatsApp, the portal, the intake
 *  API or a monitoring alert with no category gets the AI's
 *  category / type / priority as suggestions. Each one is applied (through the ticket's normal update, audited) or
 *  dismissed by an agent; nothing changes on its own. GET/POST /helpdesk/tickets/{id}/ai-suggestions. */
import { useState } from "react";
import { Sparkles } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { useHd } from "../../_ui";
import { Btn, hdCall } from "../../_admin";

type Pending = { id: number; field: string; field_label: string; value: string; label: string; confidence: number | null; reason: string | null };

export function AiTicketSuggestions({ name, onChanged }: { name: string; onChanged: () => void }) {
  const { hasPermission } = usePermissions();
  const canEdit = hasPermission("helpdesk:tickets:edit");
  const { data, reload } = useHd<{ suggestions: Pending[] }>(`/helpdesk/tickets/${encodeURIComponent(name)}/ai-suggestions`);
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const list = data?.suggestions || [];
  if (!list.length) return null;

  const decide = async (ids: number[], what: "apply" | "dismiss") => {
    setBusy(`${what}:${ids.join(",")}`); setErr(null);
    for (const id of ids) {
      const r = await hdCall("post", `/helpdesk/tickets/${encodeURIComponent(name)}/ai-suggestions/${id}/${what}`);
      if (!r.ok) { setErr(r.error || "That suggestion couldn't be applied."); break; }
    }
    setBusy(null);
    reload();
    if (what === "apply") onChanged();
  };

  return (
    <div className="rounded-xl border border-[#005B96]/20 bg-[#F5F9FC] p-3.5">
      <div className="mb-1 flex items-center gap-2">
        <Sparkles size={15} className="text-[#005B96]" />
        <span className="flex-1 text-[13px] font-semibold text-[#0F172A]">AI classification for this new ticket</span>
        {canEdit && list.length > 1 && (
          <Btn variant="subtle" className="!h-7 !px-2 !text-[12px]" busy={busy === `apply:${list.map((s) => s.id).join(",")}`}
            onClick={() => decide(list.map((s) => s.id), "apply")}>Apply all</Btn>
        )}
      </div>
      <p className="m-0 mb-2 text-[11.5px] text-[#64748B]">
        It arrived by email, WhatsApp, the portal, the API or an alert without a category, so the AI read the subject and body and suggests these. Nothing is changed until
        you apply one; applying goes through the normal ticket update and is recorded in the audit log.
      </p>
      {err && <p className="m-0 mb-2 text-[12px] text-rose-600">{err}</p>}
      <ul className="m-0 flex list-none flex-col gap-1.5 p-0">
        {list.map((s) => (
          <li key={s.id} className="flex items-start gap-2 rounded-lg bg-white px-2.5 py-1.5 text-[12.5px] shadow-[0_0_0_1px_#E2E5EC]">
            <div className="min-w-0 flex-1">
              <span className="text-[#64748B]">{s.field_label}:</span> <span className="font-semibold text-[#0F172A]">{s.label || s.value}</span>
              {s.confidence != null && (
                <span className="ml-1.5 rounded-full bg-[#005B96]/10 px-1.5 py-px text-[10.5px] font-semibold text-[#005B96]">{Math.round(s.confidence * 100)}%</span>
              )}
              {s.reason && <div className="text-[11.5px] text-[#64748B]">{s.reason}</div>}
            </div>
            {canEdit && (
              <>
                <Btn variant="ghost" className="!h-7 !px-2.5 !text-[12px]" busy={busy === `apply:${s.id}`} onClick={() => decide([s.id], "apply")}>Apply</Btn>
                <Btn variant="subtle" className="!h-7 !px-2 !text-[12px]" busy={busy === `dismiss:${s.id}`} onClick={() => decide([s.id], "dismiss")}>Dismiss</Btn>
              </>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}
