"use client";

/**
 * B13/B19 convert: "Convert to Problem" / "Raise Change Request" on the ticket header.
 * Each creates a new linked record, so it asks first in a small in-app dialog that says
 * exactly what will be created and copied. POST /helpdesk/tickets/{name}/convert {target}.
 */
import { useState } from "react";
import { useRouter } from "next/navigation";
import { Bug, GitPullRequest } from "lucide-react";
import { Btn, FormError, Modal, hdCall } from "../../_admin";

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

/** Which of the two apply (process, state, permission) is decided by headerActions in _view.ts. */
export function ConvertButtons({ base, problem, change }: { base: string; problem: boolean; change: boolean }) {
  const router = useRouter();
  const [target, setTarget] = useState<Target | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  if (!problem && !change) return null;
  const btn = "inline-flex h-8 items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 text-[13px] text-slate-600 hover:bg-slate-50";

  const run = async () => {
    if (!target) return;
    setBusy(true); setErr(null);
    const r = await hdCall("post", `${base}/convert`, { target });
    setBusy(false);
    if (r.ok && r.data?.ok && r.data.name) {
      setTarget(null);
      router.push(`/helpdesk/tickets/${encodeURIComponent(r.data.name)}`);
      return;
    }
    setErr(r.error || (r.data?.error === "not found" ? "This ticket no longer exists." : r.data?.error) || "Couldn't create the record. Try again.");
  };
  const close = () => { if (!busy) { setTarget(null); setErr(null); } };

  return (
    <>
      {problem && (
        <button onClick={() => setTarget("problem")} className={btn} title="Convert to problem" aria-label="Convert to problem"><Bug size={14} /> <span className="hidden min-[1420px]:inline">Convert to problem</span></button>
      )}
      {change && (
        <button onClick={() => setTarget("change")} className={btn} title="Raise change" aria-label="Raise change"><GitPullRequest size={14} /> <span className="hidden min-[1420px]:inline">Raise change</span></button>
      )}
      {target && (
        <Modal open onClose={close} title={COPY[target].title}
          footer={<>
            <Btn variant="ghost" onClick={close} disabled={busy}>Cancel</Btn>
            <Btn variant="primary" onClick={run} busy={busy}>{COPY[target].go}</Btn>
          </>}>
          <FormError msg={err} />
          <p className="text-[13px] leading-relaxed text-slate-600">{COPY[target].body}</p>
        </Modal>
      )}
    </>
  );
}
