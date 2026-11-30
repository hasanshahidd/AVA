"use client";

/**
 * Requester portal — "My Approvals".
 *
 * Items waiting on THIS user's sign-off (service-request approvals and CAB
 * votes). Approve / Reject with an optional comment.
 *
 * Backend (live in portal.py; scoped server-side to the signed-in approver,
 * never trusting a client-supplied identity):
 *   GET  /helpdesk/portal/my-approvals
 *        -> { approvals: [{ id, kind: "request"|"cab"|"ecab", ticket_name, subject,
 *                           requested_by?, opened_at?, required_quorum?, approve_count?,
 *                           description?, process?, ci?, risk?, cost? }] }
 *        Context (description/ci/risk/cost) is included so the approver can decide
 *        WITHOUT opening the requester-owned ticket (which is own-ticket gated).
 *   POST /helpdesk/portal/approvals/{id}/vote   body { decision: "approve"|"reject", comment? }
 *        -> updated approval (wraps approvals.cast_vote with approver = current user)
 */
import { Suspense, useState } from "react";
import Link from "next/link";
import { usePermissions } from "@/hooks/usePermissions";
import { ShieldCheck, ThumbsUp, ThumbsDown, Clock, User, CheckCircle2, X, Server, History, Coins } from "lucide-react";
import { Avatar, Chip, ErrorBanner, Loading, RefreshBtn, timeAgo, useHd } from "../../_ui";
import { Btn, Modal, Field, Textarea, FormError, hdCall } from "../../_admin";
import { HowThisWorks } from "../../_how";
import { EmptyCta, KpiStrip, KpiTile } from "../../_kit";
import { fmtDateTime } from "../../_dates";
import { useQueryParam } from "@/lib/useQueryParam";
import { htmlToText, isHtml } from "@/components/editor/content";
import { PortalPage } from "../_portal_ui";

const KIND_LABEL: Record<string, string> = {
  request: "Service request",
  cab: "Change (CAB)",
  ecab: "Emergency change (ECAB)",
};
// Left accent + chip colour per approval kind, so emergency changes stand out.
const KIND_ACCENT: Record<string, string> = {
  request: "border-l-blue-400",
  cab: "border-l-indigo-400",
  ecab: "border-l-red-500",
};
const KIND_CHIP: Record<string, string> = {
  service_request: "bg-blue-50 text-blue-700",
  "change_(cab)": "bg-indigo-50 text-indigo-700",
  "emergency_change_(ecab)": "bg-red-100 text-red-700",
};
// Keys match the Chip lookup for "<level> risk" (lower-cased, spaces to underscores).
const RISK_CHIP: Record<string, string> = {
  low_risk: "bg-sky-50 text-sky-700", medium_risk: "bg-amber-50 text-amber-700",
  high_risk: "bg-orange-50 text-orange-700", critical_risk: "bg-red-50 text-red-700",
};

type Pending = { approval: any; decision: "approve" | "reject" };
const TABS = ["waiting", "decided"] as const;

export default function MyApprovalsPage() {
  return <Suspense fallback={<Loading what="your approvals" />}><MyApprovals /></Suspense>;
}

function MyApprovals() {
  const { data, loading, error, reload } = useHd<{ approvals: any[] }>("/helpdesk/portal/my-approvals");
  const rows: any[] = Array.isArray(data?.approvals) ? data!.approvals : [];
  const history = useHd<{ decisions: any[] }>("/helpdesk/portal/my-approvals/history");
  const decided: any[] = history.data?.decisions || [];
  const [tab, setTab] = useQueryParam<(typeof TABS)[number]>("tab", "waiting", TABS);
  // rd-flows: an agent approver can open the change itself (its Authorise step shows every vote)
  const canOpenTicket = usePermissions().hasPermission("helpdesk:tickets:view");

  const [pending, setPending] = useState<Pending | null>(null);
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const open = (approval: any, decision: "approve" | "reject") => {
    setPending({ approval, decision }); setComment(""); setErr(null); setNotice(null);
  };
  const close = () => { if (!busy) setPending(null); };

  const confirm = async () => {
    if (!pending) return;
    setBusy(true); setErr(null);
    const r = await hdCall("post", `/helpdesk/portal/approvals/${encodeURIComponent(String(pending.approval.id))}/vote`, {
      decision: pending.decision,
      comment: comment.trim() || null,
    });
    setBusy(false);
    if (!r.ok) { setErr(r.error || "Sorry — we couldn't record that. Please try again."); return; }
    setNotice(
      `${pending.decision === "approve" ? "Approved" : "Rejected"} “${pending.approval.subject || `#${pending.approval.ticket_name}`}”.`,
    );
    setPending(null);
    reload(); history.reload();
  };

  const isApprove = pending?.decision === "approve";

  const pa = pending?.approval;

  return (
    <PortalPage icon={ShieldCheck} title="My Approvals"
      subtitle={loading ? "Requests and changes waiting for your decision." : rows.length ? `${rows.length} ${rows.length === 1 ? "item is" : "items are"} waiting for your decision.` : "Nothing is waiting for your decision."}
      actions={<RefreshBtn onClick={() => { reload(); history.reload(); }} loading={loading} />}>

      <HowThisWorks>
        Requests and changes that need your sign-off show up here, and you get a notification when a new one arrives.
        Read the summary on the card, then press Approve or Reject; you can add a comment for the requester. One
        rejection stops the request. When it needs more than one approver, the bar shows how many have approved so far,
        and it goes ahead once enough people approve. You can't approve a request you raised yourself.
      </HowThisWorks>

      {error && <ErrorBanner msg="We couldn't load your approvals. Press Refresh to try again." />}
      <KpiStrip>
        <KpiTile label="Waiting on you" value={loading ? "…" : rows.length} tone={rows.length ? "warn" : "default"} sub="need your decision" hint="Show what is waiting for your decision" onClick={() => setTab("waiting")} />
        <KpiTile label="Decided by you" value={history.loading ? "…" : decided.length} sub="most recent first" hint="Show the decisions you made" onClick={() => setTab("decided")} />
        <KpiTile label="Approved" value={history.loading ? "…" : decided.filter((d) => d.decision === "Approved").length} tone="good" sub="by you" hint="Show the decisions you made" onClick={() => setTab("decided")} />
        <KpiTile label="Not approved" value={history.loading ? "…" : decided.filter((d) => d.decision === "Rejected").length} tone="bad" sub="by you" hint="Show the decisions you made" onClick={() => setTab("decided")} />
      </KpiStrip>
      <div role="tablist" aria-label="Approvals" className="flex gap-1 border-b border-[#E2E5EC]">
        {TABS.map((k) => (
          <button key={k} role="tab" type="button" aria-selected={tab === k} onClick={() => setTab(k)}
            className={`-mb-px border-b-2 px-3 py-2 text-[13px] font-semibold ${tab === k ? "border-[#005B96] text-[#005B96]" : "border-transparent text-[#64748B] hover:text-[#0F172A]"}`}>
            {k === "waiting" ? `Waiting on you (${rows.length})` : `Decided (${decided.length})`}
          </button>
        ))}
      </div>
      {notice && (
        <div role="status" className="flex items-center gap-2 rounded-lg border border-emerald-200 bg-emerald-50 px-3.5 py-2.5 text-[12.5px] text-emerald-700">
          <CheckCircle2 size={16} className="shrink-0" />
          <span className="flex-1">{notice}</span>
          <button
            type="button"
            onClick={() => setNotice(null)}
            aria-label="Dismiss message"
            className="grid h-6 w-6 place-items-center rounded-md text-emerald-600 hover:bg-emerald-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-emerald-400"
          >
            <X size={14} />
          </button>
        </div>
      )}

      {tab === "decided" ? <Decided rows={decided} loading={history.loading} /> : loading ? (
        <Loading what="your approvals" />
      ) : rows.length === 0 ? (
        <div className="rounded-xl border border-dashed border-slate-300 bg-white py-16 text-center">
          <div className="mx-auto mb-3 grid h-14 w-14 place-items-center rounded-full bg-emerald-50 text-emerald-600">
            <CheckCircle2 size={30} />
          </div>
          <p className="text-base font-semibold text-slate-700">You're all caught up</p>
          <p className="mx-auto mt-1 max-w-sm text-sm text-slate-400">
            Nothing is waiting on you right now. When someone needs your approval, it will show up here.
          </p>
        </div>
      ) : (
        <ul className="flex flex-col gap-3">
          {rows.map((a) => {
            const kind = (a.kind || "").toLowerCase();
            const kindLabel = KIND_LABEL[kind] || a.kind || "Approval";
            const quorum = typeof a.required_quorum === "number" && a.required_quorum > 1 ? a.required_quorum : 0;
            const got = Math.min(Number(a.approve_count) || 0, quorum);
            return (
              <li
                key={a.id}
                className={`rounded-xl border border-l-4 border-slate-200 bg-white p-4 transition hover:shadow-sm ${KIND_ACCENT[kind] || "border-l-slate-300"}`}
              >
                <div className="flex flex-wrap items-start justify-between gap-4">
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      {canOpenTicket && a.process === "change"
                        ? <Link href={`/helpdesk/tickets/${encodeURIComponent(a.ticket_name)}?tab=change&step=approve`} title="Open the change: plan, risk and every vote"
                            className="font-mono text-[11px] font-semibold text-[#005B96] hover:underline">Change #{a.ticket_name}</Link>
                        : <span className="font-mono text-[11px] text-[#94A3B8]">#{a.ticket_name}</span>}
                      <Chip value={kindLabel} map={KIND_CHIP} />
                      {a.risk && <Chip value={`${a.risk} risk`} map={RISK_CHIP} />}
                      {a.cost != null && a.cost !== "" && (
                        <span className="inline-flex items-center gap-1 rounded-full bg-slate-100 px-2 py-0.5 text-xs font-medium text-slate-600"><Coins size={11} /> Amount: {Number(a.cost).toLocaleString()}</span>
                      )}
                    </div>
                    {/* Not a link: the request detail is owner-gated and an approver
                        is never the raiser (SoD), so the context is shown inline instead. */}
                    <div className="mt-1.5 text-[15px] font-semibold text-[#0F172A]">
                      {a.subject || "(no subject)"}
                    </div>
                    {a.description && (
                      <p className="mt-1 line-clamp-3 text-[13px] text-slate-500">{isHtml(a.description) ? htmlToText(a.description) : a.description}</p>
                    )}
                    {a.ci?.name && (
                      <p className="mt-1 inline-flex items-center gap-1.5 text-[12px] text-[#64748B]">
                        <Server size={12} className="text-slate-400" /> {a.ci.name}
                      </p>
                    )}
                    <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-1.5 text-[11.5px] text-[#64748B]">
                      {a.requested_by && (
                        <span className="inline-flex items-center gap-1.5">
                          <Avatar name={a.requested_by} size={20} />
                          <span className="inline-flex items-center gap-1"><User size={12} className="text-[#94A3B8]" /> Requested by {a.requested_by}</span>
                        </span>
                      )}
                      {a.opened_at && (
                        <span className="inline-flex items-center gap-1" title={fmtDateTime(a.opened_at)}><Clock size={12} className="text-[#94A3B8]" /> opened {timeAgo(a.opened_at)}</span>
                      )}
                    </div>
                    {quorum > 0 && (
                      <div className="mt-3 max-w-xs">
                        <div className="mb-1 flex justify-between text-[11px] text-[#64748B]">
                          <span>Approvals so far</span>
                          <span className="font-medium">{got} of {quorum}</span>
                        </div>
                        <div className="h-1.5 overflow-hidden rounded-full bg-slate-100">
                          <div className="h-full rounded-full bg-emerald-500" style={{ width: `${(got / quorum) * 100}%` }} />
                        </div>
                      </div>
                    )}
                  </div>
                  <div className="flex w-full shrink-0 items-center gap-2 sm:w-auto">
                    <Btn
                      variant="danger"
                      className="!h-9 flex-1 sm:flex-none"
                      icon={<ThumbsDown size={14} />}
                      onClick={() => open(a, "reject")}
                      aria-label={`Reject ${a.subject || `request #${a.ticket_name}`}`}
                    >
                      Reject
                    </Btn>
                    <Btn
                      variant="primary"
                      className="!h-9 flex-1 sm:flex-none"
                      icon={<ThumbsUp size={14} />}
                      onClick={() => open(a, "approve")}
                      aria-label={`Approve ${a.subject || `request #${a.ticket_name}`}`}
                    >
                      Approve
                    </Btn>
                  </div>
                </div>
              </li>
            );
          })}
        </ul>
      )}

      <Modal
        open={!!pending}
        onClose={close}
        title={isApprove ? "Approve this request?" : "Reject this request?"}
        subtitle={pa ? pa.subject || `#${pa.ticket_name}` : undefined}
        footer={
          <>
            <Btn variant="ghost" onClick={close} disabled={busy}>Cancel</Btn>
            <Btn variant={isApprove ? "primary" : "danger"} onClick={confirm} busy={busy}>
              {isApprove ? "Yes, approve" : "Yes, reject"}
            </Btn>
          </>
        }
      >
        <FormError msg={err} />
        <div className="flex flex-col gap-4">
          {pa && (
            <div
              className={`flex items-start gap-3 rounded-xl border px-3.5 py-3 text-[12.5px] ${
                isApprove ? "border-emerald-200 bg-emerald-50 text-emerald-800" : "border-rose-200 bg-rose-50 text-rose-800"
              }`}
            >
              {isApprove ? <ThumbsUp size={16} className="mt-0.5 shrink-0" /> : <ThumbsDown size={16} className="mt-0.5 shrink-0" />}
              <div className="min-w-0">
                <div className="font-semibold">
                  {isApprove ? "You're approving" : "You're rejecting"} {KIND_LABEL[(pa.kind || "").toLowerCase()]?.toLowerCase() || "this item"}
                  {pa.requested_by ? ` from ${pa.requested_by}` : ""}.
                </div>
                <div className="mt-0.5 opacity-80">
                  {isApprove
                    ? "It moves on to the next step once it has enough approvals."
                    : "Adding a short reason helps the requester know what to change."}
                </div>
              </div>
            </div>
          )}
          <Field
            label="Comment"
            hint={isApprove ? "Optional — add a note for the requester." : "Optional, but a short reason helps the requester understand."}
          >
            <Textarea
              value={comment}
              onChange={(e) => setComment(e.target.value)}
              placeholder={isApprove ? "e.g. Approved — go ahead." : "e.g. Please add a cost centre and resubmit."}
              autoFocus
            />
          </Field>
        </div>
      </Modal>
    </PortalPage>
  );
}

/** The decisions this person made, newest first (GET /helpdesk/portal/my-approvals/history). */
function Decided({ rows, loading }: { rows: any[]; loading: boolean }) {
  if (loading) return <Loading what="your decisions" />;
  if (!rows.length) return <EmptyCta icon={History} title="No decisions yet" hint="When you approve or reject something, it is listed here with your comment and what happened next." />;
  return (
    <div className="overflow-hidden rounded-xl border border-[#E2E5EC] bg-white">
      <table className="w-full table-fixed text-[13px]">
        <thead className="bg-[#EEF3F8] text-left text-[11px] font-bold uppercase tracking-wider text-[#475569]">
          <tr><th className="w-[70px] px-4 py-2">No.</th><th className="px-3 py-2">Request</th><th className="w-[150px] px-3 py-2">Requested by</th>
            <th className="w-[130px] px-3 py-2">Your decision</th><th className="w-[150px] px-3 py-2">Outcome</th><th className="w-[100px] px-3 py-2">When</th></tr>
        </thead>
        <tbody className="divide-y divide-[#EEF1F5]">
          {rows.map((d, i) => (
            <tr key={`${d.approval_id}-${i}`}>
              <td className="px-4 py-2.5 align-top font-mono text-[11.5px] text-[#94A3B8]">#{d.ticket_name}</td>
              <td className="px-3 py-2.5 align-top"><span className="line-clamp-2 font-medium" title={d.subject || undefined}>{d.subject || "Untitled request"}</span>
                {d.comment && <span className="mt-0.5 block truncate text-[11.5px] text-[#64748B]" title={d.comment}>“{d.comment}”</span>}</td>
              <td className="px-3 py-2.5 align-top text-[#475569]">{d.requested_by || "Not recorded"}</td>
              <td className="px-3 py-2.5 align-top"><span className={`inline-flex items-center gap-1 font-semibold ${d.decision === "Rejected" ? "text-rose-600" : d.decision === "Approved" ? "text-emerald-700" : "text-[#475569]"}`}>
                {d.decision === "Rejected" ? <ThumbsDown size={13} /> : <ThumbsUp size={13} />} {d.decision === "Rejected" ? "Not approved" : d.decision}</span></td>
              <td className="px-3 py-2.5 align-top text-[#475569]">{d.outcome === "Rejected" ? "Not approved" : d.outcome}</td>
              <td className="px-3 py-2.5 align-top text-[11.5px] text-[#94A3B8]" title={fmtDateTime(d.decided_at)}>{timeAgo(d.decided_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
