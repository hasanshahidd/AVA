"use client";

/** "Cancel change" with a confirm that takes a reason (deploy 4). The change ends Cancelled (r16: the status is
 *  created for a tenant that had none), its pending approval is withdrawn and its SLA stops. Private file: not a route. */
import { useState } from "react";
import { Btn, Field, FormError, Modal, Textarea, hdCall } from "../_admin";

export function CancelChangeDialog({ id, onClose, onDone }: { id: string; onClose: () => void; onDone: () => void }) {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const go = async () => {
    if (!reason.trim()) return setErr("Say why it is cancelled: the approvers and the change owner see it.");
    setBusy(true); setErr(null);
    const r = await hdCall("post", `/helpdesk/changes/${encodeURIComponent(id)}/cancel`, { reason: reason.trim() });
    setBusy(false);
    if (!r.ok) return setErr(r.error || "Couldn't cancel this change.");
    onDone();
  };
  return (
    <Modal open onClose={() => !busy && onClose()} title="Cancel this change?"
      subtitle="It ends now: any approval still waiting is withdrawn and its SLA stops. This can't be undone."
      footer={<><Btn onClick={onClose} disabled={busy}>Keep it</Btn><Btn variant="danger" busy={busy} disabled={!reason.trim()} title={reason.trim() ? undefined : "Write the reason first"} onClick={go}>Cancel change</Btn></>}>
      <FormError msg={err} />
      <Field label="Reason" required>
        <Textarea value={reason} onChange={(e) => setReason(e.target.value)} maxLength={2000} rows={3} autoFocus
          placeholder="e.g. The vendor withdrew the patch" />
      </Field>
    </Modal>
  );
}
