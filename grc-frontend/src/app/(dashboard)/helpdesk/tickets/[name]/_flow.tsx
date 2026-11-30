"use client";

/** The ticket's guided flow (owner, 30 Nov): the process steps with WHO acts at each, the current one highlighted,
 *  and under it what happens next, who does it and the button for it. Which step and which button: flowPosition()
 *  in ../../_flows.ts (self-checked). A change waiting for approval shows who it waits on, Approve / Reject for an
 *  approver, the segregation-of-duties line for its raiser, and who to ask for everyone else. Private file. */
import { useState } from "react";
import Link from "next/link";
import { ArrowRight, CalendarClock, Check, CheckCircle2, ClipboardCheck, ClipboardList, GitPullRequest, Pencil, Play, Send, ShieldCheck, Sparkles, ThumbsDown, ThumbsUp, UserPlus, X, XCircle } from "lucide-react";
import { useMyEmail } from "../../_me";
import { useHd, utcDate } from "../../_ui";
import { fmtDateTime } from "../../_dates";
import { flowPosition, rcaSub, type Cta } from "../../_flows";
import { rcaBase } from "./_rca_parts";
import { FindRootCauseDialog } from "./_find_root_cause";
import { CompleteModal, PirModal, ScheduleModal, post as changePost } from "../../changes/_actions";
import { ConvertDialog } from "./_convert";

const BTN = "inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg bg-[var(--color-base)] px-3 text-[12.5px] font-semibold text-white hover:opacity-90 disabled:opacity-50";
const BTN2 = "inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 text-[12.5px] font-medium text-slate-700 hover:bg-slate-50";

type Props = {
  t: any; data: any; base: string; canEdit: boolean; rcaApproved: boolean;
  /** the latest RCA run (incident / problem), null before one ran */
  rca?: any;
  act: (path: string, body: any, ok: string) => Promise<boolean>;
  assign: (agent?: string | null, team?: string | null) => void;
  onResolve: () => void; onNote: (m: string) => void; reload: () => void;
  goTab: (tab: string, extra?: Record<string, string | null>) => void;
};

export function FlowPanel(p: Props) {
  const { t, data } = p;
  const pos = flowPosition(t, {
    canResolve: !!data?.can_resolve, autoCloseDays: data?.auto_close_days, fromAlert: !!data?.from_alert,
    hasChange: !!data?.related?.changes?.length, rcaApproved: p.rcaApproved,
  });
  const sub = rcaSub(t, p.rca);
  const openRca = () => p.goTab("rca", { view: null, run: null, step: sub?.action === "Review" ? "approve" : null });
  return (
    <section aria-label="Where this ticket is" className="rounded-xl border border-slate-200 bg-white">
      <ol aria-label="Process steps" className="m-0 grid list-none px-2 pb-2 pt-3"
        style={{ gridTemplateColumns: `repeat(${pos.steps.length}, minmax(0, 1fr))` }}>
        {pos.steps.map((s, i) => {
          const reached = s.state === "done" || s.state === "current" || s.state === "ended";
          const circle = s.state === "ended" ? "bg-amber-500 text-white"
            : s.state === "done" ? "bg-[#005B96] text-white"
              : s.state === "current" ? "border-2 border-[#005B96] bg-white text-[#005B96] ring-4 ring-[#005B96]/10"
                : s.state === "skipped" ? "border border-dashed border-slate-300 bg-slate-50 text-slate-400"
                  : "border border-slate-300 bg-white text-slate-400";
          return (
            <li key={s.key} aria-current={s.state === "current" ? "step" : undefined} title={`${s.who}: ${s.what}`}
              className="relative flex min-w-0 flex-col items-center px-1 text-center">
              {i > 0 && <span aria-hidden className={`absolute -left-1/2 top-3 h-0.5 w-full -translate-y-1/2 ${reached ? "bg-[#005B96]" : "bg-slate-200"}`} />}
              <span className={`relative z-10 grid h-6 w-6 place-items-center rounded-full text-[11px] font-semibold ${circle}`}>
                {s.state === "ended" ? <X size={13} strokeWidth={3} /> : s.state === "done" ? <Check size={13} strokeWidth={3} /> : s.state === "skipped" ? "–" : i + 1}
              </span>
              <span className={`mt-1.5 text-[12px] font-semibold leading-tight ${reached ? "text-[#0F172A]" : "text-slate-400"}`}>{s.label}</span>
              <span className="mt-0.5 text-[10.5px] leading-snug text-slate-500">{s.state === "skipped" ? "Not needed" : s.state === "ended" ? (t.status || "Ended") : s.who}</span>
              {sub && sub.step === s.key && (
                <button type="button" onClick={openRca} title={`${sub.text}. Open the Root cause tab.`}
                  className="mt-0.5 line-clamp-2 max-w-full rounded px-1 text-[10.5px] leading-snug text-[#005B96] hover:bg-[#005B96]/10">
                  <span className="text-slate-600">{sub.text}</span> · <span className="font-semibold underline-offset-2 hover:underline">{sub.action}</span>
                </button>
              )}
            </li>
          );
        })}
      </ol>
      {pos.next && <NextBar {...p} next={pos.next} />}
      {pos.steps.some((s) => s.state === "current" && (s.key === "work" || s.key === "investigate")) && (
        <p className="m-0 flex flex-wrap items-center gap-x-1.5 border-t border-slate-100 px-4 py-1.5 text-[11.5px] text-slate-500">
          {/* r13 (#30): the Work step happens in these two tabs */}
          Work it in
          <button type="button" onClick={() => p.goTab("conversation")} className="font-semibold text-[#005B96] hover:underline">Conversation</button>
          (replies and working notes) ·
          <button type="button" onClick={openRca} className="font-semibold text-[#005B96] hover:underline">Root cause</button>
          (why it happened)
        </p>
      )}
      {!pos.next && (
        <p className="m-0 border-t border-slate-100 px-4 py-2 text-[12px] text-slate-500">
          {pos.steps.some((s) => s.state === "ended") ? `This ${t.process === "service_request" ? "request" : t.process || "ticket"} ended ${t.status ? `as ${t.status}` : ""}: nothing more to do.` : "Every step is done."}
        </p>
      )}
    </section>
  );
}

/** "Reply due …" / "Resolve by …" on the current step of an incident or request whose SLA clock runs. */
function dueLine(t: any): { text: string; late: boolean } | null {
  if (t.process === "change" || t.process === "problem" || /resolved|closed/i.test(t.status_category || "")) return null;
  const [label, iso] = !t.first_responded_on && t.response_by ? ["Reply due", t.response_by] : t.resolution_by ? ["Resolve by", t.resolution_by] : [null, null];
  if (!label || !iso) return null;
  const late = utcDate(iso).getTime() < Date.now();
  return { text: `${late ? "Overdue: " : ""}${label.toLowerCase().replace(/^./, (c) => c.toUpperCase())} ${fmtDateTime(iso)}`, late };
}

function NextBar(p: Props & { next: NonNullable<ReturnType<typeof flowPosition>["next"]> }) {
  const { t, data, next, canEdit } = p;
  const me = useMyEmail();
  const [modal, setModal] = useState<"schedule" | "pir" | "complete" | "change" | null>(null);
  const [busy, setBusy] = useState(false);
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

  const B = (cta: Cta, label: string, icon: React.ReactNode, onClick: () => void, title: string, primary = true) =>
    <button key={cta + label} className={primary ? BTN : BTN2} disabled={busy} onClick={onClick} title={title}>{icon} {label}</button>;
  const buttons: Record<string, React.ReactNode> = {
    assign_me: canTake && B("assign_me", "Assign to me", <UserPlus size={13} />, () => p.assign(me, undefined), "Make yourself the person working this ticket"),
    start: start && B("start", "Start work", <Play size={13} />, () => p.act("update", { status: start.name }, `Work started: the ticket is ${start.name}.`), `Move it to ${start.name} so everyone sees it is being worked`),
    resolve: B("resolve", "Resolve", <CheckCircle2 size={13} />, p.onResolve, "Add a resolution code and notes; the requester is told"),
    close: closed && B("close", "Close", <XCircle size={13} />, () => p.act("status", { status: "Closed" }, "Closed."), "Close it now"),
    rca: B("rca", "Run root-cause analysis", <Sparkles size={13} />, () => p.goTab("rca", { view: null, run: "1", step: "analyse" }), "Open Root cause and start the analysis"),
    problem_record: B("problem_record", "Open the problem record", <Pencil size={13} />, () => p.goTab("rca", { view: null, run: null, step: "record" }), "Step 3 of the Root cause tab: workaround and known error"),
    raise_change: B("raise_change", "Raise change", <GitPullRequest size={13} />, () => setModal("change"), "Create a linked draft change for the permanent fix"),
    edit_plan: B("edit_plan", "Write the plan", <ClipboardList size={13} />, () => p.goTab("change", { step: "plan" }), "Open Change steps, 1. Plan"),
    submit: B("submit", "Submit for approval", <Send size={13} />, () => change("submit", "Submitted: the approvers are told."), "Send it to the approvers"),
    schedule: B("schedule", "Schedule", <CalendarClock size={13} />, () => setModal("schedule"), "Set the planned window"),
    start_impl: B("start_impl", "Start implementation", <Play size={13} />, () => change("start", "Implementation started."), "The window is open: start the work"),
    to_review: B("to_review", "Move to review", <ClipboardList size={13} />, () => change("review", "Moved to review: record how it went."), "The work is done: review the outcome"),
    pir: <>{B("pir", t.pir ? "Edit review" : "Record the review", <ClipboardCheck size={13} />, () => setModal("pir"), "Successful, failed or rolled back", !t.pir)}
      {B("complete", "Complete & close", <ShieldCheck size={13} />, () => setModal("complete"), "Your sign-off is recorded on the approval trail", !!t.pir)}</>,
  };
  const due = dueLine(t);
  return (
    <div className="border-t border-slate-100">
      <div role="note" aria-label="Next step" className="flex flex-wrap items-start gap-x-3 gap-y-1.5 bg-[#F5F9FC] px-4 py-2.5">
        <ArrowRight size={15} className="mt-0.5 shrink-0 text-[#005B96]" />
        <div className="min-w-0 flex-1">
          <p className="m-0 text-[12.5px] text-[#0F172A]"><b className="font-semibold">{next.title}.</b> {next.text}</p>
          <p className="m-0 mt-0.5 text-[11.5px] text-slate-500">
            Who: <span className="font-medium text-slate-700">{next.who}</span>
            {due && <span className={`ml-2 font-medium ${due.late ? "text-rose-600" : "text-amber-700"}`}>· {due.text}</span>}
          </p>
          {next.cta === "assign_me" && data?.assign?.reason && <p className="m-0 mt-0.5 text-[12px] text-amber-800">{data.assign.reason}</p>}
          {next.note && <p className="m-0 mt-0.5 text-[11.5px] text-[#64748B]">{next.note}</p>}
          {next.cta === "close" && t.process === "incident" && p.rcaApproved && !data?.related?.problems?.length && canEdit
            && <Recurring name={t.name} onNote={p.onNote} reload={p.reload} />}
        </div>
        {canEdit && next.cta && next.cta !== "vote" && buttons[next.cta]}
      </div>
      {next.cta === "vote" && <Authorise t={t} ap={data?.approval} me={me} onNote={p.onNote} reload={p.reload} />}
      {modal === "schedule" && <ScheduleModal change={t} onClose={() => setModal(null)} onDone={done} />}
      {modal === "pir" && <PirModal change={t} onClose={() => setModal(null)} onDone={done} />}
      {modal === "complete" && <CompleteModal change={t} onClose={() => setModal(null)} onDone={done} />}
      {modal === "change" && <ConvertDialog base={p.base} target="change" onClose={() => setModal(null)} />}
    </div>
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
    <p className="m-0 mt-0.5 flex flex-wrap items-center gap-1.5 text-[12px] text-amber-800">
      It has happened before ({n} similar {n === 1 ? "incident" : "incidents"}).
      <button type="button" onClick={() => setOpen(true)} className="font-semibold text-[#005B96] hover:underline">Track as a problem</button>
      {open && <FindRootCauseDialog name={name} onClose={() => setOpen(false)} onDone={(m) => { setOpen(false); onNote(m); reload(); }} />}
    </p>
  );
}

/** owner 30 Nov: "Waiting for approval: from whom, how, and where?" answered on the change itself. */
function Authorise({ t, ap, me, onNote, reload }: { t: any; ap: any; me: string; onNote: (m: string) => void; reload: () => void }) {
  const [busy, setBusy] = useState(false);
  if (!ap) return <p className="m-0 px-4 pb-3 text-[12px] text-slate-500">The approval record is still being set up. Refresh in a moment.</p>;
  const people: { email: string; name: string }[] = Array.isArray(ap.waiting_on) ? ap.waiting_on : [];
  const roles: { name: string; met?: boolean }[] = Array.isArray(ap.required_roles) ? ap.required_roles : [];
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
    <div className="space-y-2 px-4 pb-3 pt-1">
      <p className="m-0 text-[12.5px] text-slate-700">
        <b className="font-semibold">Waiting on: </b>
        {people.length ? people.map((x) => x.name).join(", ") : <span className="text-rose-600">nobody can approve this yet: map the approver role in Settings → Approvals & escalations → CAB.</span>}
        {roles.length > 0 && <span className="text-slate-500"> ({roles.map((r) => `${r.name}${r.met ? " ✓" : ""}`).join(", ")})</span>}
        <span className="text-slate-500"> · {Number(ap.approve_count) || 0} of {q} approval{q === 1 ? "" : "s"}</span>
      </p>
      {canVote ? (
        <div className="flex flex-wrap items-center gap-2">
          <button disabled={busy} onClick={() => vote("approve")} className="inline-flex h-9 items-center gap-1.5 rounded-lg bg-emerald-600 px-4 text-[13px] font-semibold text-white hover:bg-emerald-700 disabled:opacity-50"><ThumbsUp size={15} /> Approve</button>
          <button disabled={busy} onClick={() => vote("reject")} className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-rose-200 bg-white px-4 text-[13px] font-semibold text-rose-700 hover:bg-rose-50 disabled:opacity-50"><ThumbsDown size={15} /> Reject</button>
          <span className="text-[11.5px] text-slate-500">You are one of the approvers. One rejection stops the change.</span>
        </div>
      ) : raiser ? (
        <p className="m-0 rounded-md border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-[12px] text-amber-800">You raised this change, so someone else must approve it (segregation of duties).</p>
      ) : voted ? (
        <p className="m-0 text-[12px] text-emerald-700">You have voted. It goes ahead once {q} approval{q === 1 ? "" : "s"} are in.</p>
      ) : (
        <p className="m-0 text-[12px] text-slate-500">
          Ask one of them to approve it here or in <Link href="/helpdesk/portal/my-approvals" className="font-medium text-[#005B96] hover:underline">My Approvals</Link>; they were notified. The CAB approval tab shows every vote.
        </p>
      )}
    </div>
  );
}
