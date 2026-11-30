"use client";

/** Requester actions on their own request: reopen a recently resolved one (with a
 *  reason, inside the server's window) or cancel one that is still open.
 *  POST /helpdesk/portal/requests/{id}/reopen | /cancel — raiser-only server-side. */
import { useState } from "react";
import { RotateCcw, XCircle } from "lucide-react";
import { utcDate } from "../../../_ui";
import { Btn, Textarea, hdCall } from "../../../_admin";
import { fmtDate } from "../../../_dates";

export function RequestActions({ id, done, reopenUntil, onDone }: {
  id: string; done: boolean; reopenUntil?: string | null; onDone: (msg: string) => void;
}) {
  const [mode, setMode] = useState<"reopen" | "cancel" | null>(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const canReopen = done && !!reopenUntil && utcDate(reopenUntil).getTime() > Date.now();
  if (done && !canReopen) return null;

  const submit = async () => {
    setBusy(true); setErr(null);
    const r = await hdCall("post", `/helpdesk/portal/requests/${encodeURIComponent(id)}/${mode}`, { reason: reason.trim() });
    setBusy(false);
    if (!r.ok) { setErr(r.error || "Something went wrong."); return; }
    setMode(null); setReason("");
    onDone(mode === "reopen" ? "Your request has been reopened." : "Your request has been cancelled.");
  };

  if (!mode) {
    return (
      <div className="flex justify-end">
        {canReopen ? (
          <Btn icon={<RotateCcw size={14} />} onClick={() => setMode("reopen")}>
            Not fixed? Reopen (until {fmtDate(reopenUntil)})
          </Btn>
        ) : (
          <Btn variant="danger" icon={<XCircle size={14} />} onClick={() => setMode("cancel")}>Cancel this request</Btn>
        )}
      </div>
    );
  }
  const reopening = mode === "reopen";
  return (
    <div className="rounded-xl border border-[#EEF1F5] bg-white p-4">
      <div className="mb-2 text-sm font-medium text-[#0F172A]">
        {reopening ? "Why are you reopening this request?" : "Cancel this request? Tell us why (optional)."}
      </div>
      <Textarea value={reason} maxLength={2000} onChange={(e) => setReason(e.target.value)} rows={3}
        placeholder={reopening ? "What's still not working…" : "No longer needed…"} />
      {err && <p className="mt-1.5 text-xs text-rose-600">{err}</p>}
      <div className="mt-2 flex justify-end gap-2">
        <Btn onClick={() => { setMode(null); setErr(null); }}>Back</Btn>
        <Btn variant={reopening ? "primary" : "danger"} className={reopening ? "!bg-[#005B96] !text-white" : ""}
          busy={busy} disabled={reopening && !reason.trim()} onClick={submit}>
          {reopening ? "Reopen request" : "Yes, cancel it"}
        </Btn>
      </div>
    </div>
  );
}
