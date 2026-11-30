"use client";

/**
 * Change approval-workflow controls: the approval_state badge, and a per-row
 * action menu that drives the §5 transition POSTs. `schedule`, the PIR and the
 * closure sign-off open a small modal; every other transition is a direct POST.
 *   POST /helpdesk/changes/{id}/{action}
 *   schedule body: {planned_start, planned_end}
 *   pir body: {outcome, objectives_met, incidents_caused, lessons_learned}
 *   complete body: {comment}  (recorded as the governance closure sign-off)
 * The menu is the shared portaled RowActionsMenu, so the table's overflow can
 * never clip it (a one-row table used to hide it).
 */
import { useState, type ElementType } from "react";
import { Ban, CalendarClock, CheckCircle2, ClipboardCheck, ClipboardList, Play, Send, ShieldAlert, ShieldCheck, XCircle } from "lucide-react";
import { Modal, Field, Input, Textarea, Select, Toggle, Btn, FormError, hdCall } from "../_admin";
import { AiSuggest } from "../_ai_assist";
import { RowActionsMenu, type RowAction } from "../../assets/_workspace/RowActionsMenu";
import { RichEditor } from "@/components/editor/RichEditor";
import { toEditorHtml } from "@/components/editor/content";
import { fromLocalInput, toLocalInput, windowError } from "../_datetime";
import { useMyEmail } from "../_me";
import { CancelChangeDialog } from "./_cancel";

// approval_state → the transitions allowed from it (mirrors change.py's map).
type ChangeModal = "schedule" | "pir" | "complete" | "cancel";
type Step = { action: string; label: string; icon: ElementType; modal?: ChangeModal; danger?: boolean; vote?: boolean };
export const NEXT_STEPS: Record<string, Step[]> = {
  draft: [{ action: "submit", label: "Submit for approval", icon: Send }],
  pending_approval: [
    { action: "approve", label: "Approve", icon: CheckCircle2, vote: true },
    { action: "reject", label: "Reject", icon: XCircle, danger: true, vote: true },
  ],
  approved: [{ action: "schedule", label: "Schedule…", icon: CalendarClock, modal: "schedule" }],
  scheduled: [{ action: "start", label: "Start implementation", icon: Play }],
  in_progress: [{ action: "review", label: "Move to review", icon: ClipboardList }],
  review: [
    { action: "pir", label: "Post-implementation review…", icon: ClipboardCheck, modal: "pir" },
    { action: "complete", label: "Complete & close…", icon: ShieldCheck, modal: "complete" },
  ],
};
const TERMINAL = new Set(["closed", "cancelled", "rejected"]);

// B25 PIR outcomes (mirrors change.PirBody.outcome).
export const PIR_OUTCOMES: Record<string, string> = {
  successful: "Successful",
  successful_with_issues: "Successful with issues",
  failed: "Failed",
  rolled_back: "Rolled back",
};

const STATE_CHIP: Record<string, string> = {
  draft: "bg-slate-100 text-slate-600",
  pending_approval: "bg-amber-50 text-amber-700",
  approved: "bg-emerald-50 text-emerald-700",
  rejected: "bg-rose-50 text-rose-600",
  scheduled: "bg-sky-50 text-sky-700",
  in_progress: "bg-indigo-50 text-indigo-700",
  review: "bg-violet-50 text-violet-700",
  closed: "bg-slate-100 text-slate-600",
  cancelled: "bg-rose-50 text-rose-600",
};
const titleize = (s: string) => s.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());

export function ApprovalBadge({ state }: { state?: string | null }) {
  if (!state) return <span className="text-[#CBD5E1]">—</span>;
  const key = state.toLowerCase();
  return <span className={`inline-flex rounded-full px-2 py-0.5 text-xs font-medium ${STATE_CHIP[key] || "bg-slate-100 text-slate-600"}`}>{titleize(state)}</span>;
}

/** hdCall + the 200 {ok:false, error} logical-rejection shape → one error string or null. */
export async function post(path: string, body: unknown, fallback: string): Promise<{ error: string | null; data?: any }> {
  const r = await hdCall("post", path, body);
  if (!r.ok) return { error: r.error || fallback };
  if (r.data?.ok === false) return { error: r.data.error || fallback };
  return { error: null, data: r.data };
}

export function ChangeActions({ change, onChanged }: { change: any; onChanged: () => void }) {
  const [busy, setBusy] = useState(false);
  const [modal, setModal] = useState<ChangeModal | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null); // e.g. "CAB required: …" after submit

  const id = encodeURIComponent(change.name);
  const state = String(change.approval_state || "draft").toLowerCase();
  const steps = NEXT_STEPS[state] || [];
  const canCancel = !TERMINAL.has(state);
  // segregation of duties (change.vote enforces it): the raiser can't vote on their own change
  const me = useMyEmail();
  const isRaiser = !!me && me === String(change.raised_by || "").trim().toLowerCase();
  const SOD = "You raised this change, so someone else must approve or reject it (segregation of duties).";

  const run = async (action: string) => {
    setBusy(true); setErr(null); setNotice(null);
    const r = await post(`/helpdesk/changes/${id}/${action}`, undefined, `Could not ${action} this change.`);
    setBusy(false);
    if (r.error) { setErr(r.error); return; }
    // The backend escalates an exposure-sensitive Standard change to CAB on submit.
    const reason = r.data?.escalation_reason;
    if (reason) setNotice(reason);  // reason already reads "CAB required: …"
    onChanged();
  };

  if (steps.length === 0 && !canCancel) return <span className="text-[11.5px] text-[#94A3B8]">No actions</span>;

  const actions: RowAction[] = [
    ...steps.map((s): RowAction => ({
      key: s.action, label: s.label, icon: s.icon, variant: s.danger ? "danger" : "default",
      disabled: s.vote && isRaiser, reason: SOD,
      onClick: () => { setErr(null); if (s.modal) setModal(s.modal); else run(s.action); },
    })),
    { key: "cancel", label: "Cancel change", icon: Ban, variant: "danger", hidden: !canCancel, onClick: () => { setErr(null); setModal("cancel"); } },
  ];
  const done = () => { setModal(null); onChanged(); };

  return (
    <div className="inline-block text-left">
      {busy ? <Btn variant="ghost" busy>Actions</Btn> : <RowActionsMenu actions={actions} label="Actions" title="Change actions" />}
      {err && <p className="mt-1 max-w-[220px] text-[11px] text-rose-600">{err}</p>}
      {isRaiser && state === "pending_approval" && <p className="mt-1 max-w-[220px] text-[11px] text-slate-500">Waiting for the approvers. {SOD}</p>}
      {notice && (
        <div className="mt-1 inline-flex max-w-xs items-start gap-1 rounded-md border border-amber-200 bg-amber-50 px-2 py-1 text-left text-[11px] font-medium text-amber-800">
          <ShieldAlert size={12} className="mt-0.5 shrink-0" /> {notice}
        </div>
      )}
      {modal === "schedule" && <ScheduleModal change={change} onClose={() => setModal(null)} onDone={done} />}
      {modal === "pir" && <PirModal change={change} onClose={() => setModal(null)} onDone={done} />}
      {modal === "complete" && <CompleteModal change={change} onClose={() => setModal(null)} onDone={done} />}
      {modal === "cancel" && <CancelChangeDialog id={change.name} onClose={() => setModal(null)} onDone={done} />}
    </div>
  );
}

export function ScheduleModal({ change, onClose, onDone }: { change: any; onClose: () => void; onDone: () => void }) {
  const [start, setStart] = useState(toLocalInput(change.planned_start));
  const [end, setEnd] = useState(toLocalInput(change.planned_end));
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const submit = async () => {
    if (!start || !end) { setErr("Both a planned start and end are required."); return; }
    const bad = windowError(start, end);
    if (bad) { setErr(bad); return; }
    setBusy(true); setErr(null);
    const r = await post(`/helpdesk/changes/${encodeURIComponent(change.name)}/schedule`, {
      planned_start: fromLocalInput(start),
      planned_end: fromLocalInput(end),
    }, "Could not schedule this change.");
    setBusy(false);
    if (r.error) { setErr(r.error); return; }
    onDone();
  };

  return (
    <Modal
      open
      onClose={() => { if (!busy) onClose(); }}
      title={`Schedule change #${change.name}`}
      subtitle="Set the planned implementation window"
      footer={
        <>
          <Btn variant="ghost" onClick={onClose} disabled={busy}>Cancel</Btn>
          <Btn variant="primary" onClick={submit} busy={busy}>Schedule</Btn>
        </>
      }
    >
      <FormError msg={err} />
      <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2">
        <Field label="Planned start" required><Input type="datetime-local" value={start} onChange={(e) => setStart(e.target.value)} /></Field>
        <Field label="Planned end" required><Input type="datetime-local" value={end} onChange={(e) => setEnd(e.target.value)} /></Field>
      </div>
    </Modal>
  );
}

/** B25 — structured Post-Implementation Review, recorded in the Review stage.
 * Reviewed-by/at are stamped server-side from the signed-in user + clock. */
export function PirModal({ change, onClose, onDone }: { change: any; onClose: () => void; onDone: () => void }) {
  const prev = change.pir || {};
  const [outcome, setOutcome] = useState<string>(prev.outcome || "successful");
  const [objectivesMet, setObjectivesMet] = useState<boolean>(prev.objectives_met ?? true);
  const [incidents, setIncidents] = useState<string>(String(prev.incidents_caused ?? 0));
  const [lessons, setLessons] = useState<string>(prev.lessons_learned || "");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const submit = async () => {
    const n = Number(incidents);
    if (!Number.isInteger(n) || n < 0) { setErr("Incidents caused must be a whole number (0 or more)."); return; }
    setBusy(true); setErr(null);
    const r = await post(`/helpdesk/changes/${encodeURIComponent(change.name)}/pir`, {
      outcome, objectives_met: objectivesMet, incidents_caused: n, lessons_learned: lessons,
    }, "Could not save the review.");
    setBusy(false);
    if (r.error) { setErr(r.error); return; }
    onDone();
  };

  return (
    <Modal
      open
      onClose={() => { if (!busy) onClose(); }}
      title={`Post-implementation review · #${change.name}`}
      subtitle="Record how the change went before it is closed"
      footer={
        <>
          <Btn variant="ghost" onClick={onClose} disabled={busy}>Cancel</Btn>
          <Btn variant="primary" onClick={submit} busy={busy}>Save review</Btn>
        </>
      }
    >
      <FormError msg={err} />
      <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2">
        <Field label="Outcome" required>
          <Select value={outcome} onChange={(e) => setOutcome(e.target.value)}>
            {Object.entries(PIR_OUTCOMES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </Select>
        </Field>
        <Field label="Incidents caused" hint="How many incidents this change caused">
          <Input type="number" min={0} step={1} value={incidents} onChange={(e) => setIncidents(e.target.value)} />
        </Field>
        <Field label="Objectives met">
          <Toggle checked={objectivesMet} onChange={setObjectivesMet} label={objectivesMet ? "Yes" : "No"} />
        </Field>
      </div>
      <div className="mt-3.5">
        <Field label="Lessons learned">
          <RichEditor value={lessons} onChange={setLessons} minHeight={120} placeholder="What went well, what to do differently next time" />
        </Field>
        <div className="mt-3"><AiSuggest form="pir" ticket={String(change.name)} text={{ lessons_learned: lessons }} fields={{ outcome: [outcome, setOutcome], lessons_learned: [lessons, (v: string) => setLessons(toEditorHtml(v, "markdown"))] }} /></div>
      </div>
    </Modal>
  );
}

/** B22 — "Complete & close" is a recorded governance sign-off: the closer, time
 * and comment land on the change's approval trail as a 'closure' approval. */
export function CompleteModal({ change, onClose, onDone }: { change: any; onClose: () => void; onDone: () => void }) {
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const pir = change.pir;

  const submit = async () => {
    setBusy(true); setErr(null);
    const r = await post(`/helpdesk/changes/${encodeURIComponent(change.name)}/complete`, { comment }, "Could not close this change.");
    setBusy(false);
    if (r.error) { setErr(r.error); return; }
    onDone();
  };

  return (
    <Modal
      open
      onClose={() => { if (!busy) onClose(); }}
      title={`Complete & close change #${change.name}`}
      subtitle="Your governance sign-off is recorded on the change's approval trail"
      footer={
        <>
          <Btn variant="ghost" onClick={onClose} disabled={busy}>Cancel</Btn>
          <Btn variant="primary" onClick={submit} busy={busy}>Sign off &amp; close</Btn>
        </>
      }
    >
      <FormError msg={err} />
      <p className={`mb-3 rounded-lg border px-3 py-2 text-[12.5px] ${pir ? "border-emerald-200 bg-emerald-50 text-emerald-800" : "border-amber-200 bg-amber-50 text-amber-800"}`}>
        {pir
          ? `Post-implementation review: ${PIR_OUTCOMES[pir.outcome] || pir.outcome}, objectives ${pir.objectives_met ? "met" : "not met"}.`
          : "No post-implementation review has been recorded for this change yet."}
      </p>
      <Field label="Sign-off comment">
        <Textarea value={comment} maxLength={2000} onChange={(e) => setComment(e.target.value)} placeholder="e.g. PIR reviewed, change accepted" />
      </Field>
    </Modal>
  );
}
