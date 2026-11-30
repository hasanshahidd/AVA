"use client";

/**
 * Manual Escalate: header button + reason dialog. POST /tickets/{n}/escalate moves the
 * ticket to the next support tier (GRP-X-L1 -> L2 -> L3 when mapped; otherwise the team
 * stays and its lead is notified) and records the reason. `data.escalation` (detail API)
 * carries the current level; the button hides at the top tier or without edit rights.
 */
import { useState } from "react";
import { ArrowUpCircle } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { Btn, Field, FormError, Modal, Textarea, hdCall } from "../../_admin";
import { AiSuggest } from "../../_ai_assist";

export function EscalateButton({ t, esc, onDone }: {
  t: any;
  esc?: { level: number; max_level: number; reason?: string | null; can_escalate: boolean };
  onDone: (msg: string) => void;
}) {
  const { hasPermission } = usePermissions();
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  if (!esc?.can_escalate || !hasPermission("helpdesk:tickets:edit")) return null;

  const submit = async () => {
    if (!reason.trim()) return setErr("Say why this needs escalating.");
    setBusy(true); setErr(null);
    const r = await hdCall("post", `/helpdesk/tickets/${encodeURIComponent(t.name)}/escalate`, { reason: reason.trim() });
    setBusy(false);
    if (!r.ok) return setErr(r.error || "Couldn't escalate this ticket.");
    setOpen(false); setReason("");
    onDone(`Escalated to support tier L${r.data?.level}${r.data?.team ? ` (${r.data.team})` : ""}.`);
  };

  return (
    <>
      <button onClick={() => setOpen(true)} title={`Escalate: currently support tier L${esc.level}`} aria-label="Escalate"
        className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-amber-200 bg-amber-50 px-3 text-[13px] font-medium text-amber-700 hover:bg-amber-100">
        <ArrowUpCircle size={14} /> <span className="hidden min-[1420px]:inline">Escalate</span>
      </button>
      {open && (
        <Modal open onClose={() => { if (!busy) setOpen(false); }} title={`Escalate #${t.name} to support tier L${esc.level + 1}`}
          subtitle={t.subject || undefined}
          footer={<>
            <Btn onClick={() => setOpen(false)} disabled={busy}>Cancel</Btn>
            <Btn variant="primary" busy={busy} icon={<ArrowUpCircle size={14} />} onClick={submit}>Escalate</Btn>
          </>}>
          <FormError msg={err} />
          <Field label="Reason" required hint="Kept on the ticket and shown in its activity. The team lead is notified.">
            <Textarea value={reason} maxLength={1000} autoFocus onChange={(e) => setReason(e.target.value)} />
          </Field>
          <div className="mt-3"><AiSuggest form="escalate" ticket={t.name} text={{ reason }} fields={{ reason: [reason, setReason] }} /></div>
        </Modal>
      )}
    </>
  );
}
