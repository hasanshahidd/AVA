"use client";

/** The ticket's progress (r14, owner on prod #82: "calm"): ONE slim bar of the process steps (names only, the
 *  current one highlighted) and under it ONE short "Next:" sentence (text only) and an (i) that holds the rest
 *  (who acts at each step, what it means). Its button is the header's primary action (NextButton), shown once (qa5).
 *  Which step and which button: flowPosition() / nextSentence() in ../../_flows.ts (self-checked). A change waiting
 *  for approval shows who it waits on, Approve / Reject for an approver and the segregation-of-duties line for its
 *  raiser. Private file: not a route. */
import { useState } from "react";
import Link from "next/link";
import { CalendarClock, CheckCircle2, ClipboardCheck, ClipboardList, GitPullRequest, ListChecks, Pencil, Play, Send, ShieldCheck, Sparkles, ThumbsDown, ThumbsUp, UserPlus, XCircle } from "lucide-react";
import { useMyEmail } from "../../_me";
import { useHd } from "../../_ui";
import { HowThisWorks } from "../../_how";
import { flowPosition, nextSentence, type Cta, type FlowCtx } from "../../_flows";
import { rcaBase } from "./_rca_parts";
import { FindRootCauseDialog } from "./_find_root_cause";
import { CompleteModal, PirModal, ScheduleModal, post as changePost } from "../../changes/_actions";
import { hdCall } from "../../_admin";
import { ConvertDialog } from "./_convert";

const BTN = "inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg bg-[var(--color-base)] px-3 text-[12.5px] font-semibold text-white hover:opacity-90 disabled:opacity-50";

export type FlowProps = {
  t: any; data: any; base: string; canEdit: boolean; rcaApproved: boolean;
  /** the latest RCA run (incident / problem), null before one ran */
  rca?: any;
  act: (path: string, body: any, ok: string) => Promise<boolean>;
  assign: (agent?: string | null, team?: string | null) => void;
  onResolve: () => void; onNote: (m: string) => void; reload: () => void;
  goTab: (tab: string, extra?: Record<string, string | null>) => void;
};

/** The flow context of the ticket page; the header's More menu reads the same one (one answer for the next step). */
export const ctxOf = (p: FlowProps): FlowCtx => ({
  canResolve: !!p.data?.can_resolve, autoCloseDays: p.data?.auto_close_days, fromAlert: !!p.data?.from_alert,
  hasChange: !!p.data?.related?.changes?.length, rcaApproved: p.rcaApproved, fulfilment: p.data?.fulfilment ?? null,
  rcaDraft: !p.rcaApproved && ["done", "running"].includes(p.rca?.status), changes: p.data?.related?.changes || [],
  approvers: Array.isArray(p.data?.approval?.waiting_on) ? p.data.approval.waiting_on.map((x: any) => x.name || x.email) : [],
});

export function FlowPanel(p: FlowProps) {
  const { t, data } = p;
  const ctx = ctxOf(p);
  const pos = flowPosition(t, ctx);
  const sentence = nextSentence(t, pos, ctx);
  const ended = pos.steps.some((s) => s.state === "ended");
  const f = ctx.fulfilment;
  return (
    <section aria-label="Where this ticket is" className="rounded-xl border border-slate-200 bg-white px-3 py-2.5">
      <div className="flex items-center gap-3">
        <ol aria-label="Process steps" className="m-0 flex min-w-0 flex-1 list-none gap-1 p-0">
          {pos.steps.map((s) => {
            const cls = s.state === "current" ? "bg-[#005B96] text-white font-semibold"
              : s.state === "done" ? "bg-[#005B96]/10 text-[#005B96]"
                : s.state === "ended" ? "bg-amber-100 text-amber-800 font-semibold"
                  : s.state === "skipped" ? "bg-slate-50 text-slate-300 line-through" : "bg-slate-100 text-slate-500";
            return (
              <li key={s.key} aria-current={s.state === "current" ? "step" : undefined} title={`${s.label}: ${s.who}. ${s.what}`}
                className={`min-w-0 flex-1 truncate rounded-md px-2 py-1 text-center text-[11.5px] ${cls}`}>{s.label}</li>
            );
          })}
        </ol>
        {f && f.total > 0 && <span className="shrink-0 text-[11.5px] font-medium text-slate-500">{f.done} of {f.total} tasks done</span>}
      </div>
      <div className="mt-2 flex items-center gap-2">
        <p className="m-0 min-w-0 flex-1 text-[12.5px] text-[#0F172A]">
          {sentence ? <><b className="font-semibold">Next:</b> {sentence}</>
            : <span className="text-slate-500">{ended ? `Ended${t.status ? ` as ${t.status}` : ""}: nothing more to do.` : "Every step is done."}</span>}
        </p>
        <FlowHelp t={t} pos={pos} note={pos.next?.note} />
      </div>
      {pos.next?.cta === "assign_me" && p.canEdit && data?.assign?.reason && <p className="m-0 mt-1 text-[11.5px] text-amber-800">{data.assign.reason}</p>}
      {pos.next?.cta === "close" && t.process === "incident" && p.rcaApproved && !data?.related?.problems?.length && p.canEdit
        && <Recurring name={t.name} onNote={p.onNote} reload={p.reload} />}
      {pos.next?.cta === "vote" && <Authorise t={t} ap={data?.approval} onNote={p.onNote} reload={p.reload} />}
    </section>
  );
}

/** The (i): who acts at each step and what it means, plus the alert note; never shown as standing text. */
function FlowHelp({ t, pos, note }: { t: any; pos: ReturnType<typeof flowPosition>; note?: string }) {
  return (
    <HowThisWorks compact>
      <ol className="m-0 space-y-1 pl-4">
        {pos.steps.map((s) => <li key={s.key}><b>{s.label}</b> ({s.who}): {s.what}</li>)}
      </ol>
      {note && <p className="m-0 mt-2">{note}</p>}
      <p className="m-0 mt-2 text-[#64748B]">
        Replies and working notes go in Conversation{t.process === "service_request" ? "; the fulfilment tasks in Work" : t.process === "change" ? "; the plan, approval and review in Work" : ""}.
        Every AI action is in the AI menu; Escalate, Convert and the rest are under More. Properties save the moment you pick them.
      </p>
    </HowThisWorks>
  );
}

/** The ONE next-step button (the progress line and the header's primary action), with the dialogs it opens. */
export function NextButton(p: FlowProps) {
  const { t, data } = p;
  const ctx = ctxOf(p);
  const next = flowPosition(t, ctx).next;
  const me = useMyEmail();
  const [modal, setModal] = useState<"schedule" | "pir" | "complete" | "change" | null>(null);
  const [busy, setBusy] = useState(false);
  if (!p.canEdit || !next?.cta) return null;
  const statuses: { name: string; category?: string; current?: boolean }[] = data?.next_statuses || [];
  const start = statuses.find((s) => !s.current && (s.category || "Open") === "Open" && /progress|work/i.test(s.name));
  const closed = statuses.find((s) => !s.current && s.name === "Closed");
  const eligible: { email: string }[] | null = data?.assign?.eligible ?? null;
  const canTake = !!me && (eligible === null || eligible.some((e) => e.email.toLowerCase() === me));
  const id = encodeURIComponent(t.name);
  const change = async (action: string, ok: string) => {
    setBusy(true);
    const r = await changePost(`/helpdesk/changes/${id}/${action}`, undefined, "That step didn't go through. Refresh the page and try again.");
    setBusy(false);
    p.onNote(r.error || r.data?.escalation_reason || ok);
    if (!r.error) p.reload();
  };
  const done = () => { setModal(null); p.reload(); };
  const B = (label: string, icon: React.ReactNode, onClick: () => void, title: string) =>
    <button className={BTN} disabled={busy} onClick={onClick} title={title}>{icon} {label}</button>;
  const by: Partial<Record<Cta, React.ReactNode>> = {
    assign_me: canTake && B("Assign to me", <UserPlus size={13} />, () => p.assign(me, undefined), "Make yourself the person working this ticket"),
    start: start && B("Start work", <Play size={13} />, () => p.act("update", { status: start.name }, `Work started: the ticket is ${start.name}.`), `Move it to ${start.name}`),
    fulfil: B("Fulfil", <ListChecks size={13} />, () => p.goTab("work"), "Open the fulfilment tasks"),
    resolve: data?.can_resolve && B("Resolve", <CheckCircle2 size={13} />, p.onResolve, "Add a resolution code and notes; the requester is told"),
    close: closed && B("Close", <XCircle size={13} />, () => p.act("status", { status: "Closed" }, "Closed."), "Close it now"),
    rca: B("Run root-cause analysis", <Sparkles size={13} />, () => p.goTab("rca", { view: null, run: "1", step: "analyse" }), "Open Root cause and start the analysis"),
    rca_review: B("Review the root cause", <Sparkles size={13} />, () => p.goTab("rca", { view: null, run: null, step: "analyse" }), "Open the AI's draft analysis and approve it"),
    mark_known: B("Mark as known error", <ShieldCheck size={13} />, async () => {
      setBusy(true);
      const r = await hdCall("post", `/helpdesk/problems/${id}/known-error`, { known_error: true });
      setBusy(false);
      p.onNote(!r.ok || r.data?.ok === false ? r.error || "The known-error flag didn't change. Try again." : "Marked as a known error: agents and the portal AI now offer the workaround.");
      if (r.ok && r.data?.ok !== false) p.reload();
    }, "Publish the workaround to agents and the portal AI"),
    problem_record: B("Open the problem record", <Pencil size={13} />, () => p.goTab("rca", { view: null, run: null, step: "record" }), "Workaround and known error"),
    raise_change: B("Raise change", <GitPullRequest size={13} />, () => setModal("change"), "Create a linked draft change for the permanent fix"),
    edit_plan: B("Write the plan", <ClipboardList size={13} />, () => p.goTab("change", { step: "plan" }), "Open Work, 1. Plan"),
    submit: B("Submit for approval", <Send size={13} />, () => change("submit", "Submitted: the approvers are told."), "Send it to the approvers"),
    schedule: B("Schedule", <CalendarClock size={13} />, () => setModal("schedule"), "Set the planned window"),
    start_impl: B("Start implementation", <Play size={13} />, () => change("start", "Implementation started."), "The window is open: start the work"),
    to_review: B("Move to review", <ClipboardList size={13} />, () => change("review", "Moved to review: record how it went."), "The work is done: review the outcome"),
    pir: t.pir ? B("Complete & close", <ShieldCheck size={13} />, () => setModal("complete"), "Your sign-off is recorded on the approval trail")
      : B("Record the review", <ClipboardCheck size={13} />, () => setModal("pir"), "Successful, failed or rolled back"),
  };
  const button = by[next.cta];
  if (!button) return null;
  return (
    <>
      {button}
      {modal === "schedule" && <ScheduleModal change={t} onClose={() => setModal(null)} onDone={done} />}
      {modal === "pir" && <PirModal change={t} onClose={() => setModal(null)} onDone={done} />}
      {modal === "complete" && <CompleteModal change={t} onClose={() => setModal(null)} onDone={done} />}
      {modal === "change" && <ConvertDialog base={p.base} target="change" onClose={() => setModal(null)} />}
    </>
  );
}

/** Resolved with an approved RCA and similar incidents in the memory: offer "Track as a problem" (pre-filled from
 *  the approved root cause, the Root cause tab's step 3 dialog). */
function Recurring({ name, onNote, reload }: { name: string; onNote: (m: string) => void; reload: () => void }) {
  const { data } = useHd<{ items: unknown[] }>(`${rcaBase(name)}/similar`);
  const [open, setOpen] = useState(false);
  const n = data?.items?.length || 0;
  if (!n) return null;
  return (
    <p className="m-0 mt-1 flex flex-wrap items-center gap-1.5 text-[12px] text-amber-800">
      It has happened before ({n} similar {n === 1 ? "incident" : "incidents"}).
      <button type="button" onClick={() => setOpen(true)} className="font-semibold text-[#005B96] hover:underline">Track as a problem</button>
      {open && <FindRootCauseDialog name={name} onClose={() => setOpen(false)} onDone={(m) => { setOpen(false); onNote(m); reload(); }} />}
    </p>
  );
}

/** A change waiting for approval: Approve / Reject for an approver, the SoD line for its raiser, else who to ask. */
function Authorise({ t, ap, onNote, reload }: { t: any; ap: any; onNote: (m: string) => void; reload: () => void }) {
  const me = useMyEmail();
  const [busy, setBusy] = useState(false);
  if (!ap) return <p className="m-0 mt-1 text-[12px] text-slate-500">The approval record is still being set up. Refresh in a moment.</p>;
  const people: { email: string; name: string }[] = Array.isArray(ap.waiting_on) ? ap.waiting_on : [];
  const q = Math.max(1, Number(ap.required_quorum) || 1);
  const raiser = !!me && me === String(t.raised_by || "").trim().toLowerCase();
  const voted = (ap.votes || []).some((v: any) => String(v.approver || "").toLowerCase() === me);
  const canVote = !!me && !raiser && !voted && people.some((x) => x.email === me);
  const vote = async (action: "approve" | "reject") => {
    setBusy(true);
    const r = await changePost(`/helpdesk/changes/${encodeURIComponent(t.name)}/${action}`, undefined, `Your ${action === "approve" ? "approval" : "rejection"} wasn't recorded. Try again.`);
    setBusy(false);
    onNote(r.error || (action === "approve" ? "Approved: your vote is recorded." : "Rejected: the change stops here."));
    if (!r.error) reload();
  };
  return (
    <div className="mt-2 flex flex-wrap items-center gap-2 text-[12px]">
      {!people.length && <span className="text-rose-600">Nobody can approve this yet: map the approver role in Settings → Approvals & escalations → CAB.</span>}
      <span className="text-slate-500">{Number(ap.approve_count) || 0} of {q} approval{q === 1 ? "" : "s"}</span>
      {canVote ? (
        <>
          <button disabled={busy} onClick={() => vote("approve")} className="inline-flex h-8 items-center gap-1.5 rounded-lg bg-emerald-600 px-3 text-[12.5px] font-semibold text-white hover:bg-emerald-700 disabled:opacity-50"><ThumbsUp size={14} /> Approve</button>
          <button disabled={busy} onClick={() => vote("reject")} className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-rose-200 bg-white px-3 text-[12.5px] font-semibold text-rose-700 hover:bg-rose-50 disabled:opacity-50"><ThumbsDown size={14} /> Reject</button>
        </>
      ) : raiser ? (
        <span className="rounded-md bg-amber-50 px-2 py-0.5 text-amber-800">You raised it, so someone else must approve it.</span>
      ) : voted ? (
        <span className="text-emerald-700">You have voted.</span>
      ) : (
        <Link href="/helpdesk/portal/my-approvals" className="font-medium text-[#005B96] hover:underline">My approvals</Link>
      )}
    </div>
  );
}
