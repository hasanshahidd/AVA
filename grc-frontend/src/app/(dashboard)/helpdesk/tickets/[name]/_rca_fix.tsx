"use client";

/** The fix plan (port of Avacom fix-section.tsx + model/fix.ts): the RCA's steps turned into a plan a manager
 *  approves; CAIVA then runs its commands in order, waiting for a person at each manual step. Preparing, editing a
 *  step and marking a manual step done take helpdesk:tickets:edit; approve, reject and stop take
 *  helpdesk:processes:manage. With fixes turned off for the tenant every button is disabled (the API answers 403). */
import { useEffect, useState } from "react";
import { Btn, FormError, Input, hdCall } from "../../_admin";
import { useHd } from "../../_ui";
import type { FixStep, IncidentFix } from "./_rca_types";
import { Block, CARD, Callout, PRIMARY, Pill, RISK_TONE, ROW, Rows, TONE, plural, rcaBase, utcDateTime } from "./_rca_parts";

const POLL_MS = 3000;
const MOVING = ["approved", "running"];
const OPEN = ["proposed", "approved", "running", "waiting"];
const STATUS: Record<IncidentFix["status"], [string, string]> = {
  proposed: ["waiting for approval", TONE.blue], approved: ["approved, starting", TONE.amber], running: ["running", TONE.amber],
  waiting: ["waiting for a person", TONE.amber], done: ["done", TONE.green], failed: ["stopped: a step failed", TONE.red],
  rejected: ["rejected", TONE.gray], aborted: ["stopped by a manager", TONE.gray],
};
const STEP_MARK = {
  pending: "bg-slate-100 text-slate-500",
  running: "bg-[#005B96] text-white ring-2 ring-[#005B96]/30 ring-offset-1 motion-safe:animate-pulse",
  done: "bg-emerald-600 text-white", failed: "bg-rose-600 text-white",
} as const;
export const FIXES_OFF = "Fixes are turned off for this tenant (Help Desk settings)";

type Act = (method: "post" | "patch", path: string, body?: unknown) => Promise<boolean>;

function StepEditor({ step, onSave, busy }: { step: FixStep; onSave: (c: { command: string; host: string }) => void; busy: boolean }) {
  const [command, setCommand] = useState(step.command);
  const [host, setHost] = useState(step.host);
  return (
    <div className="mt-1 flex flex-wrap gap-2">
      <Input className="min-w-[16rem] flex-1 font-mono" value={command} onChange={(e) => setCommand(e.target.value)} placeholder="command (empty: a person does this step)" aria-label="Command" />
      <Input className="!w-48" value={host} onChange={(e) => setHost(e.target.value)} placeholder="host" aria-label="Host" />
      <Btn disabled={busy} onClick={() => onSave({ command, host })}>Save</Btn>
    </div>
  );
}

function Step({ fix, step, next, busy, canEdit, act, url }: {
  fix: IncidentFix; step: FixStep; next: boolean; busy: boolean; canEdit: boolean; act: Act; url: string;
}) {
  const [editing, setEditing] = useState(false);
  const [note, setNote] = useState("");
  const waitingHere = fix.status === "waiting" && next;
  return (
    <li className={`${ROW} flex gap-3`}>
      <span role="img" aria-label={`Step ${step.number}: ${step.status}`}
        className={`grid h-6 w-6 shrink-0 place-items-center rounded-full text-[11px] font-bold ${STEP_MARK[step.status] ?? STEP_MARK.pending}`}>
        {step.status === "done" ? "✓" : step.status === "failed" ? "✗" : step.number}
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-[13px] font-medium text-slate-700">{step.action}</span>
          <Pill cls={RISK_TONE[step.risk] ?? TONE.red}>{step.risk} risk</Pill>
          {step.runner
            ? <Pill cls={step.runner.kind === "simulated" ? TONE.amber : TONE.gray}>{step.host} · {step.runner.label}</Pill>
            : <Pill cls={TONE.gray} title={step.manual_reason ?? ""}>for a person</Pill>}
          {step.edited && <Pill cls={TONE.amber} title={`AI suggested: ${step.original_command || "no command"} on ${step.original_host || "no host"}`}>changed</Pill>}
          {fix.status === "proposed" && canEdit && <Btn variant="subtle" onClick={() => setEditing(!editing)}>{editing ? "Close" : "Change"}</Btn>}
        </div>
        {step.command && <pre className="mt-2 overflow-x-auto rounded-lg bg-slate-900 p-3 text-[12px] text-slate-100">{step.command}</pre>}
        {!step.runner && step.manual_reason && <p className="mt-1 text-[12px] text-slate-400">{step.manual_reason}</p>}
        {editing && fix.status === "proposed" && canEdit && (
          <StepEditor step={step} busy={busy} onSave={async (c) => { if (await act("patch", `${url}/steps/${step.number}`, c)) setEditing(false); }} />
        )}
        {(step.output || step.exit_code !== null) && (
          <details className="mt-1 text-[12px]" open={step.status === "failed"}>
            <summary className="cursor-pointer text-slate-400">
              {step.done_by ? `done by ${step.done_by}` : `exit code ${step.exit_code ?? "none"}`}{step.finished_at ? ` at ${utcDateTime(step.finished_at)} UTC` : ""}
            </summary>
            {step.output && <pre className="mt-1 whitespace-pre-wrap rounded-lg bg-slate-50 p-2 text-slate-700">{step.output}</pre>}
          </details>
        )}
        {waitingHere && canEdit && (
          <div className="mt-2 flex flex-wrap gap-2">
            <Input className="min-w-[16rem] flex-1" value={note} onChange={(e) => setNote(e.target.value)} placeholder="What was done (optional)" aria-label="What was done" />
            <Btn className={PRIMARY} disabled={busy} onClick={() => act("post", `${url}/steps/${step.number}/done`, { comment: note || null })}>Mark done, continue</Btn>
          </div>
        )}
      </div>
    </li>
  );
}

function Decision({ fix, busy, act, url }: { fix: IncidentFix; busy: boolean; act: Act; url: string }) {
  const [comment, setComment] = useState("");
  const [ticket, setTicket] = useState("");
  const commands = fix.steps.filter((s) => s.runner).length;
  return (
    <div className={`${CARD} flex flex-col gap-2 p-4`}>
      <p className="text-[13px] text-slate-500">
        Approving runs {plural(commands, "command")} exactly as shown, in order, on the hosts shown; the run waits at each step for a person and stops at the first command that fails.
        {fix.four_eyes ? ` Someone other than ${[fix.requested_by, ...(fix.editors ?? [])].join(", ")} must approve.` : " Four eyes is not enforced on this server."}
      </p>
      <div className="flex flex-wrap gap-2">
        <Input className="!w-48" value={ticket} onChange={(e) => setTicket(e.target.value)} placeholder="Change ticket" aria-label="Change ticket" />
        <Input className="min-w-[16rem] flex-1" value={comment} onChange={(e) => setComment(e.target.value)} placeholder="Comment" aria-label="Comment" />
        <Btn className={PRIMARY} disabled={busy} onClick={() => act("post", `${url}/approve`, { revision: fix.revision, comment: comment || null, change_ticket: ticket.trim() || null })}>Approve and run</Btn>
        <Btn variant="danger" disabled={busy} onClick={() => act("post", `${url}/reject`, { comment: comment || null })}>Reject</Btn>
      </div>
    </div>
  );
}

function FixPlan({ fix, busy, canEdit, canDecide, act, base }: { fix: IncidentFix; busy: boolean; canEdit: boolean; canDecide: boolean; act: Act; base: string }) {
  const url = `${base}/${encodeURIComponent(fix.id)}`;
  const next = fix.steps.find((s) => s.status === "pending")?.number;
  const simulated = fix.steps.some((s) => s.runner?.kind === "simulated");
  const open = OPEN.includes(fix.status);
  const [label, cls] = STATUS[fix.status] ?? [fix.status, TONE.gray];
  return (
    <Block title="Fix plan" action={<Pill cls={cls}>{label}</Pill>} intro={<>
      prepared by {fix.requested_by} at {utcDateTime(fix.created_at)} UTC
      {fix.decided_by ? `; ${fix.status === "rejected" ? "rejected" : "approved"} by ${fix.decided_by} at ${utcDateTime(fix.decided_at)} UTC` : ""}
      {fix.change_ticket ? ` under ${fix.change_ticket}` : ""}
    </>}>
      {fix.decision_comment && <p className="text-[13px] text-slate-500">“{fix.decision_comment}”</p>}
      {simulated && <Callout title="Simulated: nothing runs on any host">This server simulates commands on hosts without a runner. Results are not real.</Callout>}
      {fix.interrupted && <Callout title="Nothing has happened for a while: the run may have been interrupted">Check the hosts, then stop the fix and prepare a new one.</Callout>}
      {fix.error && <Callout tone="red" title={fix.error} />}
      <Rows as="ol">
        {fix.steps.map((s) => <Step key={s.number} fix={fix} step={s} next={s.number === next} busy={busy || !open} canEdit={canEdit && open} act={act} url={url} />)}
      </Rows>
      {fix.status === "proposed" && (canDecide
        ? <Decision fix={fix} busy={busy} act={act} url={url} />
        : <p className="text-[13px] text-slate-400">Waiting for a manager to approve or reject it.</p>)}
      {open && fix.status !== "proposed" && canDecide && (
        <div><Btn variant="danger" disabled={busy} onClick={() => act("post", `${url}/abort`, { comment: null })}>Stop the fix</Btn></div>
      )}
    </Block>
  );
}

export function FixSection({ name, hasSteps, canEdit, canDecide }: { name: string; hasSteps: boolean; canEdit: boolean; canDecide: boolean }) {
  const base = `${rcaBase(name)}/fix`;
  const { data, reload } = useHd<{ fix: IncidentFix | null; enabled: boolean }>(base);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const fix = data?.fix ?? null;
  const enabled = !!data?.enabled;
  const moving = !!fix && MOVING.includes(fix.status);
  useEffect(() => {
    if (!moving) return;
    const t = setInterval(reload, POLL_MS);
    return () => clearInterval(t);
  }, [moving, reload]);

  const act: Act = async (method, path, body) => {
    setBusy(true); setErr(null);
    const r = await hdCall(method, path, body);
    setBusy(false);
    if (!r.ok) setErr(r.error || "Something went wrong.");
    reload();
    return r.ok;
  };

  if (!data) return null;
  const open = !!fix && OPEN.includes(fix.status);
  const off = !enabled;
  return (
    <>
      <FormError msg={err} />
      {off && (fix || hasSteps) && <p className="text-[12.5px] text-amber-800">{FIXES_OFF}</p>}
      {fix && <FixPlan fix={fix} busy={busy || off} canEdit={canEdit && !off} canDecide={canDecide && !off} act={act} base={base} />}
      {!open && hasSteps && canEdit && (
        <div className={`${CARD} flex flex-wrap items-center justify-between gap-4 p-4`}>
          <p className="text-[13px] text-slate-500">Turn the fix steps into a plan a manager approves; CAIVA then runs its commands in order and records every result on the ticket.</p>
          <Btn className={PRIMARY} disabled={busy || off} title={off ? FIXES_OFF : undefined} onClick={() => act("post", base)}>Prepare fix</Btn>
        </div>
      )}
    </>
  );
}
