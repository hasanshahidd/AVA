"use client";

/**
 * B13/B19 convert: "Convert to Problem" / "Raise Change Request" on the ticket header.
 * Each creates a new linked record, so it asks first in a small in-app dialog that says
 * exactly what will be created and copied. POST /helpdesk/tickets/{name}/convert {target}.
 */
import { useState } from "react";
import { useRouter } from "next/navigation";
import { Btn, FormError, Modal, hdCall } from "../../_admin";
import { HowThisWorks } from "../../_how";

type Target = "problem" | "change";
const COPY: Record<Target, { title: string; body: string; go: string }> = {
  problem: {
    title: "Convert to a problem?",
    body: "This creates a new problem record linked to this ticket. The subject, description, priority, impact, urgency, affected CI, department and category are copied. This ticket stays open.",
    go: "Create problem",
  },
  change: {
    title: "Raise a change request?",
    body: "This creates a new draft Normal change linked to this ticket. The subject, description, priority, affected CI and department are copied. Add the planned window and plans before you submit it for approval.",
    go: "Create change",
  },
};

export type ConvertTarget = Target;

/** owner #30: Convert to problem / Raise change are header More-menu items (which apply: headerActions in
 *  _view.ts); this is the confirm dialog for the chosen one. */
export function ConvertDialog({ base, target, onClose }: { base: string; target: Target; onClose: () => void }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const run = async () => {
    if (!target) return;
    setBusy(true); setErr(null);
    const r = await hdCall("post", `${base}/convert`, { target });
    setBusy(false);
    if (r.ok && r.data?.ok && r.data.name) {
      onClose();
      router.push(`/helpdesk/tickets/${encodeURIComponent(r.data.name)}`);
      return;
    }
    setErr(r.error || (r.data?.error === "not found" ? "This ticket no longer exists." : r.data?.error) || "Couldn't create the record. Try again.");
  };
  const close = () => { if (!busy) onClose(); };

  return (
    <Modal open onClose={close} title={COPY[target].title}
      footer={<>
        <Btn variant="ghost" onClick={close} disabled={busy}>Cancel</Btn>
        <Btn variant="primary" onClick={run} busy={busy}>{COPY[target].go}</Btn>
      </>}>
      <FormError msg={err} />
      <div className="flex items-start gap-1">
        <p className="m-0 flex-1 text-[13px] leading-relaxed text-slate-600">{COPY[target].body}</p>
        {target === "problem" && (
          <HowThisWorks compact>
            <p className="m-0 mb-1 font-semibold">When to convert to a problem</p>
            <ul className="m-0 list-disc space-y-0.5 pl-4">
              <li>The same cause hit two or more incidents.</li>
              <li>A P1 was fixed only with a workaround.</li>
              <li>The permanent fix needs a change.</li>
              <li>The cause is unknown and needs investigating.</li>
            </ul>
          </HowThisWorks>
        )}
      </div>
    </Modal>
  );
}
