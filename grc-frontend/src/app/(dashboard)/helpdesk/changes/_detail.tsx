"use client";

/**
 * Change detail blocks for the ticket side panel: the implementation / backout
 * plans + planned window (editable via PUT /helpdesk/changes/{id} until the change
 * is finished), the recorded Post-Implementation Review (B25) and the governance
 * closure sign-off (B22, data.closure_approval).
 */
import { useState } from "react";
import { Pencil, ShieldCheck } from "lucide-react";
import { PropRow } from "../_ui";
import { fmtLocal, fromLocalInput, toLocalInput, windowError } from "../_datetime";
import { Modal, Field, Input, Textarea, Btn, FormError, hdCall } from "../_admin";
import { AiSuggest } from "../_ai_assist";
import { PIR_OUTCOMES } from "./_actions";
import { RichEditor } from "@/components/editor/RichEditor";
import { RichView } from "@/components/editor/RichView";
import { planHtml, stepsAsHtml } from "./_steps";
import { fmtDateTime } from "../_dates";

const FINISHED = new Set(["closed", "cancelled", "rejected"]);
const fmt = (v?: string | null) => fmtDateTime(v);
const dash = <span className="text-slate-300">—</span>;

export function TextBlock({ label, text, steps }: { label: string; text?: string | null; steps?: boolean }) {
  return (
    <div>
      <div className="mb-1 text-[11px] font-medium text-slate-400">{label}</div>
      <div className="max-h-40 overflow-y-auto whitespace-pre-wrap break-words rounded-md border border-slate-200 bg-slate-50/60 px-2.5 py-1.5 text-[12.5px] text-slate-700">
        {!text?.trim() ? dash : <RichView value={planHtml(text, steps)} />}
      </div>
    </div>
  );
}

export function ChangePlan({ t, onChanged }: { t: any; onChanged: () => void }) {
  const [editing, setEditing] = useState(false);
  const editable = !FINISHED.has(String(t.approval_state || "draft").toLowerCase());
  return (
    <>
      <div className="flex items-center justify-between pt-1">
        <span className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">Implementation</span>
        {editable && (
          <button onClick={() => setEditing(true)} className="inline-flex items-center gap-1 text-[11.5px] font-medium text-[var(--color-base)] hover:underline">
            <Pencil size={11} /> Edit
          </button>
        )}
      </div>
      <PropRow label="Planned window"><span className="text-[12px]">{t.planned_start || t.planned_end ? `${fmt(t.planned_start)} → ${fmt(t.planned_end)}` : dash}</span></PropRow>
      <TextBlock label="Implementation plan" text={t.implementation_plan} steps />
      <TextBlock label="Test plan" text={t.test_plan} steps />
      <TextBlock label="Backout plan" text={t.backout_plan} steps />
      {editing && <PlanModal t={t} onClose={() => setEditing(false)} onDone={() => { setEditing(false); onChanged(); }} />}
    </>
  );
}

function PlanModal({ t, onClose, onDone }: { t: any; onClose: () => void; onDone: () => void }) {
  const [impl, setImpl] = useState<string>(t.implementation_plan || "");
  const [backout, setBackout] = useState<string>(t.backout_plan || "");
  const [test, setTest] = useState<string>(t.test_plan || "");
  const [start, setStart] = useState(toLocalInput(t.planned_start));
  const [end, setEnd] = useState(toLocalInput(t.planned_end));
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const submit = async () => {
    const bad = windowError(start, end);
    if (bad) { setErr(bad); return; }
    setBusy(true); setErr(null);
    const r = await hdCall("put", `/helpdesk/changes/${encodeURIComponent(t.name)}`, {
      implementation_plan: impl, test_plan: test, backout_plan: backout, planned_start: fromLocalInput(start), planned_end: fromLocalInput(end),
    });
    setBusy(false);
    if (!r.ok || r.data?.ok === false) { setErr(r.error || r.data?.error || "Could not save the plan."); return; }
    onDone();
  };

  return (
    <Modal
      open
      onClose={() => { if (!busy) onClose(); }}
      title={`Edit change #${t.name}`}
      subtitle="Implementation details"
      footer={
        <>
          <Btn variant="ghost" onClick={onClose} disabled={busy}>Cancel</Btn>
          <Btn variant="primary" onClick={submit} busy={busy}>Save</Btn>
        </>
      }
    >
      <FormError msg={err} />
      <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2">
        <Field label="Planned start"><Input type="datetime-local" value={start} onChange={(e) => setStart(e.target.value)} /></Field>
        <Field label="Planned end"><Input type="datetime-local" value={end} onChange={(e) => setEnd(e.target.value)} /></Field>
      </div>
      <div className="mt-3.5 space-y-3.5">
        <Field label="Implementation plan"><RichEditor value={impl} onChange={setImpl} minHeight={120} placeholder="Steps to implement the change…" /></Field>
        <Field label="Test plan"><RichEditor value={test} onChange={setTest} minHeight={100} placeholder="How you will prove it worked…" /></Field>
        <Field label="Backout plan"><RichEditor value={backout} onChange={setBackout} minHeight={120} placeholder="How to roll back if it goes wrong…" /></Field>
        <AiSuggest form="change_plan" text={{ subject: t.subject, description: t.description, implementation_plan: impl, test_plan: test, backout_plan: backout }} fields={{ implementation_plan: [impl, (v: string) => setImpl(stepsAsHtml(v))], test_plan: [test, (v: string) => setTest(stepsAsHtml(v))], backout_plan: [backout, (v: string) => setBackout(stepsAsHtml(v))] }} />
      </div>
    </Modal>
  );
}

/** Recorded PIR (B25) + closure sign-off (B22). Renders nothing until either exists. */
export function ChangeReview({ pir, closure }: { pir?: any; closure?: any }) {
  const vote = closure?.votes?.[0];
  if (!pir && !closure) return null;
  return (
    <>
      {pir && (
        <>
          <div className="pt-1 text-[11px] font-semibold uppercase tracking-wide text-slate-400">Post-implementation review</div>
          <PropRow label="Outcome">{PIR_OUTCOMES[pir.outcome] || pir.outcome}</PropRow>
          <div className="grid grid-cols-2 gap-2">
            <PropRow label="Objectives met">{pir.objectives_met ? "Yes" : "No"}</PropRow>
            <PropRow label="Incidents caused">{pir.incidents_caused ?? 0}</PropRow>
          </div>
          <TextBlock label="Lessons learned" text={pir.lessons_learned} />
          <p className="text-[11px] text-slate-400">Reviewed by {pir.reviewed_by || "—"} · {fmt(pir.reviewed_at)}</p>
        </>
      )}
      {closure && (
        <div className="rounded-lg border border-emerald-200 bg-emerald-50/70 p-2.5 text-[11.5px] text-emerald-800">
          <div className="mb-0.5 inline-flex items-center gap-1.5 font-semibold"><ShieldCheck size={12} /> Closure signed off</div>
          <div>{vote?.approver_name || vote?.approver || closure.opened_by || "—"} · {fmt(closure.decided_at)}</div>
          {vote?.comment && <div className="mt-1 whitespace-pre-wrap break-words text-emerald-900">“{vote.comment}”</div>}
        </div>
      )}
    </>
  );
}
