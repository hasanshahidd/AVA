"use client";

/**
 * Requester portal — one of my requests (rd-portal redesign).
 *
 * GET /helpdesk/portal/requests/{id} (404 unless it is the caller's own). A status stepper (Received →
 * Approval when it needs one → In progress → Resolved → Closed), the conversation as a clean timeline
 * (replies only, never internal notes or activity), a reply box with files, and on the right: the priority
 * and what the team is aiming for, the approval progress by name (who approved, who it's waiting on), the
 * attachments, and "Rate this request" once it's resolved (POST .../feedback: the comment reaches the agent).
 */
import { useMemo, useRef, useState } from "react";
import { useParams } from "next/navigation";
import Link from "next/link";
import {
  ArrowLeft, CalendarClock, Check, CheckCircle2, Circle, Clock, Download, ListChecks, MessageSquareText, Paperclip, Send, Server, ShieldCheck,
  ThumbsDown, ThumbsUp, Users, X,
} from "lucide-react";
import { apiClient } from "@/lib/api";
import { Btn, hdCall } from "../../../_admin";
import { ErrorBanner, Loading, TimelineItem, slaState, timeAgo, useHd } from "../../../_ui";
import { HowThisWorks } from "../../../_how";
import { BackLink } from "../../../_back";
import { RichComposer } from "../../../RichText";
import { fmtDateTime } from "../../../_dates";
import { EmptyCta } from "../../../_kit";
import { RequestActions } from "./_actions";
import { MissingAnswers, YourAnswers } from "./_form"; // r18: the request form's answers
import { RateCard, canRate } from "../_rate";
import { SideCard, StatusChip, bucketOf } from "../../_portal_ui";

const PRIO: Record<string, string> = { P1: "bg-red-100 text-red-700", P2: "bg-orange-100 text-orange-700", P3: "bg-amber-100 text-amber-700", P4: "bg-sky-100 text-sky-700", P5: "bg-slate-100 text-slate-600" };

export default function MyRequestDetail() {
  const params = useParams();
  const id = decodeURIComponent(String(params.id));
  const base = `/helpdesk/portal/requests/${encodeURIComponent(id)}`;
  const { data, loading, error, reload } = useHd<any>(base);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);

  // Attachments use the owner-gated ticket endpoints (a requester may upload / list / download on their OWN ticket).
  const attachBase = `/helpdesk/tickets/${encodeURIComponent(id)}/attachments`;
  const { data: attachData, reload: reloadAttachments } = useHd<any>(attachBase);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [uploading, setUploading] = useState(false);
  const attachments: any[] = attachData?.attachments || [];

  const upload = async (file: File) => {
    const form = new FormData();
    form.append("file", file);
    setUploading(true); setNote(null);
    try {
      await apiClient.post(attachBase, form, { headers: { "Content-Type": "multipart/form-data" } });
      setNote({ ok: true, text: `Attached ${file.name}.` }); reloadAttachments();
    } catch (err: any) {
      const msg = err?.response?.data?.detail;
      setNote({ ok: false, text: typeof msg === "string" && msg.length < 160 ? msg : "We couldn't attach that file. Try a PDF, image or Office file under 10 MB." });
    } finally { setUploading(false); }
  };
  const download = async (att: { id: number; filename?: string }) => {
    try {
      const res = await apiClient.get(`/helpdesk/attachments/${att.id}/download`, { responseType: "blob" });
      const url = window.URL.createObjectURL(res.data as Blob);
      const a = document.createElement("a");
      a.href = url; a.download = att.filename || `attachment-${att.id}`;
      document.body.appendChild(a); a.click(); document.body.removeChild(a);
      window.URL.revokeObjectURL(url);
    } catch { setNote({ ok: false, text: "We couldn't download that file. Try again in a moment." }); }
  };

  const t = data?.ticket;
  const conv: any[] = data?.conversation || [];
  // Requesters see replies and their own first message, never internal notes or activity.
  const replies = useMemo(() => {
    const out: any[] = [];
    if (t?.description) out.push({ type: "received", sender: "You", content: t.description, date: t.created || t.creation });
    for (const m of conv) if (!/activity|comment|note/i.test(m.type || "")) out.push(m);
    return out;
  }, [conv, t]);

  const send = async () => {
    if (!draft.replace(/<[^>]+>/g, "").trim()) return;
    setBusy(true); setNote(null);
    try {
      await apiClient.post(`${base}/reply`, { content: draft });
      setDraft(""); setNote({ ok: true, text: "Your reply was sent to the team." }); reload();
    } catch {
      setNote({ ok: false, text: "We couldn't send that reply. It's still in the box: please try again." });
    } finally { setBusy(false); }
  };

  if (loading) return <Loading what="your request" />;
  if (!t) return (
    <div className="w-full space-y-3">
      <BackLink fallback="/helpdesk/portal/my-requests" label="My requests" className="inline-flex items-center gap-1.5 text-[12.5px] font-semibold text-[#005B96] hover:underline"><ArrowLeft size={14} /></BackLink>
      {error ? <ErrorBanner msg="We couldn't open this request. It may not be one of yours, or the link is old." />
        : <EmptyCta icon={MessageSquareText} title="We couldn't find that request" hint="It may have been removed, or the link is old."
            action={<Link href="/helpdesk/portal/my-requests" className="text-[12.5px] font-semibold text-[#005B96] hover:underline">Open My requests</Link>} />}
    </div>
  );

  const bucket = bucketOf(t);
  const done = bucket === "resolved" || bucket === "closed";
  const ap = data?.approval;
  const ful: Fulfilment | null = data?.fulfilment || null; // r14: service request stages + tasks
  const prio = t.priority ? String(t.priority) : null;
  const confirm = async () => {
    setBusy(true); setNote(null);
    const r = await hdCall("post", `${base}/confirm`);
    setBusy(false);
    setNote(r.ok ? { ok: true, text: "Thanks! Your request is closed." } : { ok: false, text: r.error || "We couldn't confirm it. Try again." });
    if (r.ok) reload();
  };

  return (
    <div className="flex w-full flex-col gap-3 text-[#0F172A]">
      <BackLink fallback="/helpdesk/portal/my-requests" label="My requests" className="inline-flex w-fit items-center gap-1.5 text-[12.5px] font-semibold text-[#005B96] hover:underline"><ArrowLeft size={14} /></BackLink>

      <header className="flex flex-wrap items-start justify-between gap-3 rounded-xl border border-[#E2E5EC] bg-white px-5 py-4">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2 text-[12px] text-[#64748B]">
            <span className="font-mono">#{t.name || id}</span>
            <span>·</span><span>{t.process === "service_request" ? "Request" : "Issue"}</span>
            <span>·</span><span title={fmtDateTime(t.created)}>raised {timeAgo(t.created)}</span>
          </div>
          <h1 className="m-0 mt-1 text-[19px] font-semibold">{t.subject || `Request ${id}`}</h1>
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <StatusChip status={t.status} />
            {prio && <span className={`rounded-full px-2 py-0.5 text-[11.5px] font-semibold ${PRIO[prio.slice(0, 2)] || "bg-slate-100 text-slate-600"}`}>{prio}</span>}
          </div>
        </div>
        <RequestActions id={id} done={done} reopenUntil={data?.reopen_until} onDone={(m) => { setNote({ ok: true, text: m }); reload(); }} />
      </header>

      {ful ? <FulfilmentStepper f={ful} t={t} ap={ap} /> : <Stepper t={t} ap={ap} />}

      {ful?.stage === "Confirm" && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-[13px] text-emerald-800">
          <span>The team has finished. Is everything done?</span>
          <Btn variant="primary" busy={busy} icon={<Check size={14} />} onClick={confirm}>Confirm it&apos;s done</Btn>
        </div>
      )}

      <HowThisWorks>
        This is your request and your conversation with the support team. The steps at the top show where it is.
        Replies appear in the conversation; answer in the box below it and attach files if they help. Awaiting your
        reply means the team needs something from you before they can carry on. When it needs an approval, the
        Approval card shows who has approved and who it&apos;s waiting on. Once it&apos;s resolved, rate how we did (your
        comment goes to the team); if it isn&apos;t really fixed, you can reopen it for 7 days.
      </HowThisWorks>

      {note && (
        <div role="status" className={`flex items-center gap-2 rounded-[10px] border px-3 py-2 text-[12.5px] ${note.ok ? "border-emerald-200 bg-emerald-50 text-emerald-800" : "border-rose-200 bg-rose-50 text-rose-700"}`}>
          <span className="flex-1">{note.text}</span>
          <button type="button" aria-label="Dismiss" onClick={() => setNote(null)} className="rounded p-0.5 hover:bg-white/60"><X size={14} /></button>
        </div>
      )}

      <div className="grid items-start gap-4 lg:grid-cols-[minmax(0,1fr)_320px]">
        <div className="flex min-w-0 flex-col gap-4">
          <MissingAnswers base={base} block={data?.request_form} done={done} onDone={(m) => { setNote({ ok: true, text: m }); reload(); }} />
          {canRate(t) && <RateCard id={id} rating={t.feedback_rating ?? null} comment={t.feedback_comment} onDone={reload} />}
          <section className="rounded-xl border border-[#E2E5EC] bg-white">
            <div className="flex items-center justify-between border-b border-[#EEF1F5] px-4 py-2.5">
              <h2 className="m-0 text-[13.5px] font-bold">Conversation</h2>
              <span className="text-[12px] text-[#94A3B8]">{replies.length} {replies.length === 1 ? "message" : "messages"}</span>
            </div>
            <div className="flex flex-col gap-4 p-4">
              {replies.length === 0
                ? <p className="m-0 py-6 text-center text-[12.5px] text-[#94A3B8]">No messages yet. The team replies here; you can add details below in the meantime.</p>
                : replies.map((m, i) => <TimelineItem key={i} m={m} />)}
            </div>
            {done ? (
              <div className="border-t border-[#EEF1F5] px-4 py-3 text-[12.5px] text-[#64748B]">
                This request is {t.status ? String(t.status).toLowerCase() : "finished"}. Something else wrong?{" "}
                <Link href="/helpdesk/portal/report" className="font-semibold text-[#005B96] hover:underline">Report a new issue</Link>.
              </div>
            ) : (
              <div className="border-t border-[#EEF1F5] p-4">
                <div className="mb-2 flex items-center gap-1.5 text-[12.5px] font-semibold text-[#475569]"><MessageSquareText size={14} /> Reply to the team</div>
                <RichComposer value={draft} onChange={setDraft} ticket={id} placeholder="Type your reply… You can paste a screenshot." />
                <div className="mt-2 flex items-center justify-between gap-2">
                  <input ref={fileInputRef} type="file" className="hidden" accept=".pdf,.png,.jpg,.jpeg,.txt,.csv,.docx,.xlsx"
                    onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ""; if (f) void upload(f); }} />
                  <button type="button" onClick={() => fileInputRef.current?.click()} disabled={uploading}
                    className="inline-flex items-center gap-1.5 rounded-[9px] border border-[#E2E5EC] px-2.5 py-1.5 text-[12px] text-[#64748B] hover:bg-slate-50 disabled:opacity-40">
                    <Paperclip size={13} /> {uploading ? "Attaching…" : "Attach a file"}
                  </button>
                  <button type="button" onClick={send} disabled={busy || !draft.replace(/<[^>]+>/g, "").trim()}
                    className="inline-flex items-center gap-1.5 rounded-[9px] bg-[#005B96] px-3.5 py-1.5 text-[13px] font-semibold text-white transition hover:bg-[#014A81] disabled:opacity-40">
                    <Send size={14} /> {busy ? "Sending…" : "Send reply"}
                  </button>
                </div>
              </div>
            )}
          </section>
        </div>

        <aside className="flex flex-col gap-4 lg:sticky lg:top-4">
          <SideCard title="Details" icon={Clock}>
            <dl className="m-0 flex flex-col gap-2.5">
              <Detail k="Priority" v={prio || "Being set by the team"} />
              {!done && bucket !== "approval" && <Target t={t} />}
              {bucket === "approval" && <Detail k="Target" v="The clock starts once it's approved" />}
              {t.team && <Detail k="Handled by" v={t.team} icon={Users} />}
              {t.ci?.name && <Detail k="Device" v={t.ci.name} icon={Server} />}
              <Detail k="Raised" v={fmtDateTime(t.created)} icon={CalendarClock} />
              {t.resolution_date && <Detail k="Resolved" v={fmtDateTime(t.resolution_date)} icon={Check} />}
            </dl>
          </SideCard>
          <YourAnswers block={data?.request_form} />
          {ful && ful.total > 0 && <TasksCard f={ful} />}
          {ap && <ApprovalCard ap={ap} />}
          <SideCard title={`Attachments${attachments.length ? ` (${attachments.length})` : ""}`} icon={Paperclip}>
            {attachments.length === 0 ? (
              <p className="m-0 text-[12px] text-[#94A3B8]">No files yet.{!done && " Add one from the reply box."}</p>
            ) : (
              <ul className="m-0 flex list-none flex-col gap-1.5 p-0">
                {attachments.map((a) => (
                  <li key={a.id}>
                    <button type="button" onClick={() => download(a)} title={`Download ${a.filename}`}
                      className="flex w-full items-center gap-2 rounded-lg border border-[#EEF1F5] px-2 py-1.5 text-left text-[12px] hover:border-[#005B96]">
                      <Paperclip size={13} className="shrink-0 text-[#94A3B8]" />
                      <span className="min-w-0 flex-1 truncate">{a.filename}</span>
                      {typeof a.size_bytes === "number" && <span className="shrink-0 text-[#94A3B8]">{Math.max(1, Math.round(a.size_bytes / 1024))} KB</span>}
                      <Download size={13} className="shrink-0 text-[#005B96]" />
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </SideCard>
        </aside>
      </div>
    </div>
  );
}

function Detail({ k, v, icon: Icon }: { k: string; v: string; icon?: typeof Clock }) {
  return (
    <div className="flex gap-2">
      <dt className="w-24 shrink-0 text-[11.5px] font-semibold text-[#94A3B8]">{k}</dt>
      <dd className="m-0 flex min-w-0 items-start gap-1.5 break-words text-[#0F172A]">{Icon && <Icon size={13} className="mt-0.5 shrink-0 text-[#94A3B8]" />}{v}</dd>
    </div>
  );
}

/** What the team is aiming for next: the first reply until someone has answered, then the fix. */
function Target({ t }: { t: any }) {
  const responded = !!t.first_responded_on;
  const due = responded ? t.resolution_by : t.response_by;
  const s = slaState(due);
  const what = responded ? "Fix" : "First reply";
  const text = s.label.startsWith("in ") ? `within ${s.label.slice(3)}` : s.label.startsWith("Overdue ") ? `overdue by ${s.label.slice(8)}` : "as soon as we can";
  return (
    <div className="flex gap-2">
      <dt className="w-24 shrink-0 text-[11.5px] font-semibold text-[#94A3B8]">{what}</dt>
      <dd className={`m-0 font-medium ${s.cls}`} title={due ? fmtDateTime(due) : undefined}>{text}</dd>
    </div>
  );
}

type Fulfilment = { stages: string[]; stage: string; tasks: { title: string; done: boolean }[]; done: number; total: number };

/** A service request's steps (Submitted, Approval when needed, Fulfilment, Confirm, Closed), from the server. */
function FulfilmentStepper({ f, t, ap }: { f: Fulfilment; t: any; ap: any }) {
  const at = Math.max(0, f.stages.indexOf(f.stage));
  const rejected = !!ap && ap.kind !== "closure" && ap.state === "rejected";
  const cancelled = /cancel/i.test(t.status || "") || !!t.cancelled_on;
  return (
    <nav aria-label="Request progress" className="rounded-xl border border-[#E2E5EC] bg-white px-5 py-3">
      <ol className="m-0 flex list-none items-center gap-2 p-0">
        {f.stages.map((s, i) => {
          const done = i < at || (i === at && s === "Closed");
          const active = i === at;
          const bad = active && ((rejected && s === "Approval") || (cancelled && s === "Closed"));
          return (
            <li key={s} aria-current={active ? "step" : undefined} className={`flex items-center gap-2 ${i < f.stages.length - 1 ? "flex-1" : ""}`}>
              <span className={`grid h-7 w-7 shrink-0 place-items-center rounded-full text-[12px] font-semibold ${
                bad ? "bg-rose-500 text-white" : done ? "bg-emerald-500 text-white" : active ? "bg-[#005B96] text-white ring-4 ring-[#005B96]/15" : "bg-[#EEF1F5] text-[#94A3B8]"}`}>
                {bad ? <X size={14} strokeWidth={3} /> : done ? <Check size={14} strokeWidth={3} /> : i + 1}
              </span>
              <span className={`whitespace-nowrap text-[12.5px] font-medium ${active ? "text-[#0F172A]" : done ? "text-emerald-700" : "text-[#94A3B8]"}`}>
                {bad ? (rejected ? "Not approved" : "Cancelled") : s}
              </span>
              {i < f.stages.length - 1 && <span className={`h-0.5 min-w-3 flex-1 rounded-full ${i < at ? "bg-emerald-300" : "bg-[#E2E5EC]"}`} />}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}

/** "2 of 3 tasks done" and the task names with ticks (no owners). */
function TasksCard({ f }: { f: Fulfilment }) {
  return (
    <SideCard title="Tasks" icon={ListChecks}>
      <div className="text-[13px] font-semibold text-[#0F172A]">{f.done} of {f.total} tasks done</div>
      <div className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-slate-100">
        <div className="h-full rounded-full bg-emerald-500" style={{ width: `${f.total ? (f.done / f.total) * 100 : 0}%` }} />
      </div>
      <ul className="m-0 mt-3 flex list-none flex-col gap-1.5 p-0">
        {f.tasks.map((k, i) => (
          <li key={i} className="flex items-start gap-2 text-[12.5px]">
            {k.done ? <CheckCircle2 size={15} className="mt-px shrink-0 text-emerald-600" aria-label="Done" /> : <Circle size={15} className="mt-px shrink-0 text-slate-300" aria-label="Not done yet" />}
            <span className={k.done ? "text-[#64748B]" : "text-[#0F172A]"}>{k.title}</span>
          </li>
        ))}
      </ul>
    </SideCard>
  );
}

const STEP_WORDS = (needsApproval: boolean) => ["Received", ...(needsApproval ? ["Approval"] : []), "In progress", "Resolved", "Closed"];
/** Where the request is, as a row of steps. */
function Stepper({ t, ap }: { t: any; ap: any }) {
  const b = bucketOf(t);
  const needs = !!ap && ap.kind !== "closure";
  const steps = STEP_WORDS(needs);
  const rejected = needs && ap.state === "rejected";
  const cancelled = /cancel/i.test(t.status || "") || !!t.cancelled_on;
  let at = steps.indexOf("In progress");
  if (b === "approval") at = steps.indexOf("Approval");
  else if (b === "resolved") at = steps.indexOf("Resolved");
  else if (b === "closed") at = steps.indexOf("Closed");
  else if (/^(open|new)$/i.test(t.status || "") && !t.first_responded_on) at = needs && ap.state !== "approved" ? steps.indexOf("Approval") : 0;
  return (
    <nav aria-label="Request progress" className="rounded-xl border border-[#E2E5EC] bg-white px-5 py-3">
      <ol className="m-0 flex list-none items-center gap-2 p-0">
        {steps.map((s, i) => {
          const done = i < at || (i === at && (s === "Closed" || (s === "Resolved" && b === "resolved")));
          const active = i === at;
          const bad = active && (rejected || cancelled);
          return (
            <li key={s} aria-current={active ? "step" : undefined} className={`flex items-center gap-2 ${i < steps.length - 1 ? "flex-1" : ""}`}>
              <span className={`grid h-7 w-7 shrink-0 place-items-center rounded-full text-[12px] font-semibold ${
                bad ? "bg-rose-500 text-white" : done ? "bg-emerald-500 text-white" : active ? "bg-[#005B96] text-white ring-4 ring-[#005B96]/15" : "bg-[#EEF1F5] text-[#94A3B8]"}`}>
                {bad ? <X size={14} strokeWidth={3} /> : done ? <Check size={14} strokeWidth={3} /> : i + 1}
              </span>
              <span className={`whitespace-nowrap text-[12.5px] font-medium ${active ? "text-[#0F172A]" : done ? "text-emerald-700" : "text-[#94A3B8]"}`}>
                {bad ? (rejected ? "Not approved" : "Cancelled") : s}
              </span>
              {i < steps.length - 1 && <span className={`h-0.5 min-w-3 flex-1 rounded-full ${i < at ? "bg-emerald-300" : "bg-[#E2E5EC]"}`} />}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}

/** Approval progress by name: who approved (with their comment), who it's waiting on. */
function ApprovalCard({ ap }: { ap: any }) {
  const state = String(ap.state || "pending").toLowerCase();
  const q = Math.max(1, Number(ap.required_quorum) || 1);
  const n = Math.min(Number(ap.approve_count) || 0, q);
  const votes: any[] = Array.isArray(ap.votes) ? ap.votes : [];
  const waiting: string[] = Array.isArray(ap.waiting_on) ? ap.waiting_on : [];
  const head = state === "approved" ? ["Approved", "text-emerald-700"] : state === "rejected" ? ["Not approved", "text-rose-600"] : [`${n} of ${q} approved`, "text-amber-700"];
  return (
    <SideCard title="Approval" icon={ShieldCheck}>
      <div className={`text-[13px] font-semibold ${head[1]}`}>{head[0]}</div>
      <div className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-slate-100">
        <div className={`h-full rounded-full ${state === "rejected" ? "bg-rose-500" : "bg-emerald-500"}`} style={{ width: `${state === "approved" ? 100 : (n / q) * 100}%` }} />
      </div>
      {Array.isArray(ap.stages) && ap.stages.length > 1 && <p className="m-0 mt-2 text-[11.5px] text-[#94A3B8]">Steps: {ap.stages.join(", then ")}</p>}
      {votes.length > 0 && (
        <ul className="m-0 mt-3 flex list-none flex-col gap-2 p-0">
          {votes.map((v, i) => (
            <li key={i} className="flex items-start gap-2">
              {v.decision === "reject" ? <ThumbsDown size={14} className="mt-0.5 shrink-0 text-rose-600" /> : <ThumbsUp size={14} className="mt-0.5 shrink-0 text-emerald-600" />}
              <div className="min-w-0">
                <div className="text-[12.5px]"><b className="font-semibold text-[#0F172A]">{v.name}</b> {v.decision === "reject" ? "did not approve" : v.decision === "abstain" ? "abstained" : "approved"}
                  {v.at && <span className="text-[#94A3B8]"> · {timeAgo(v.at)}</span>}</div>
                {v.comment && <div className="text-[12px] text-[#64748B]">“{v.comment}”</div>}
              </div>
            </li>
          ))}
        </ul>
      )}
      {state === "pending" && (
        <p className="m-0 mt-3 text-[12px] text-[#64748B]">
          {waiting.length ? <>Waiting on <b className="font-semibold text-[#334155]">{waiting.slice(0, 3).join(", ")}</b>{waiting.length > 3 ? ` and ${waiting.length - 3} more` : ""}.</> : "Waiting for the approver."}
          {" "}You&apos;ll be told as soon as it&apos;s decided.
        </p>
      )}
    </SideCard>
  );
}
