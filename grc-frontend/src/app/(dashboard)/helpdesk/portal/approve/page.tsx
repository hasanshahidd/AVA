"use client";

/**
 * Approve-from-email landing: /helpdesk/portal/approve#t=<token>.
 *
 * The token sits in the URL fragment (never sent to a server or in Referer) and
 * is POSTed to the API, which only accepts it for the SAME signed-in approver —
 * the link identifies the approval, it never signs anyone in.
 *   POST /helpdesk/approval-links/lookup {token}
 *   POST /helpdesk/approval-links/vote   {token, decision, comment?}
 */
import { useEffect, useState } from "react";
import Link from "next/link";
import { ShieldCheck, ThumbsUp, ThumbsDown } from "lucide-react";
import { ErrorBanner, Loading, PageHeader } from "../../_ui";
import { Btn, Field, Textarea, hdCall } from "../../_admin";
import { HowThisWorks } from "../../_how";
import { RichView } from "@/components/editor/RichView";

export default function ApproveFromEmail() {
  const [token, setToken] = useState<string | null>(null);
  const [info, setInfo] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<string | null>(null);

  useEffect(() => {
    const t = new URLSearchParams(window.location.hash.replace(/^#/, "")).get("t");
    if (!t) { setErr("This approval link is incomplete. Open it again from the email."); return; }
    setToken(t);
    hdCall("post", "/helpdesk/approval-links/lookup", { token: t }).then((r) =>
      r.ok ? setInfo(r.data) : setErr(r.error || "This approval link can't be used."));
  }, []);

  const vote = async (decision: "approve" | "reject") => {
    if (!token) return;
    setBusy(true); setErr(null);
    const r = await hdCall("post", "/helpdesk/approval-links/vote", { token, decision, comment: comment.trim() || null });
    setBusy(false);
    if (!r.ok) return setErr(r.error || "Couldn't record your decision.");
    window.history.replaceState(null, "", window.location.pathname); // the link is spent; drop it from the URL
    setDone(decision === "approve"
      ? `Approved. The request is now ${r.data?.state === "approved" ? "fully approved" : "with the next approvers"}.`
      : "Rejected. The requester will see the outcome.");
  };

  return (
    <div className="mx-auto flex max-w-2xl flex-col gap-4 p-6">
      <PageHeader icon={ShieldCheck} title="Approval" subtitle="Your decision on a request sent to you by email" />
      <HowThisWorks>
        You reached this page from an approval email. Check the request below, add a comment if you want to, and press
        Approve or Reject. The link only works while you are signed in as the person it was sent to, it can be used
        once, and it expires after a while. If the request has more than one approval step, approving passes it to the next approvers. Anything else
        waiting for you is listed in My approvals.
      </HowThisWorks>

      {err && <ErrorBanner msg={err} />}
      {!err && !info && <Loading what="approval" />}
      {done && (
        <div className="rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-800">
          {done} <Link href="/helpdesk/portal/my-approvals" className="ml-1 font-semibold underline">My approvals</Link>
        </div>
      )}
      {info && !done && (
        <div className="rounded-xl border border-slate-200 bg-white p-5">
          <div className="text-[11.5px] font-semibold uppercase tracking-wide text-slate-400">
            #{info.ticket?.name} · Stage {info.stage} of {info.stages}
          </div>
          <h2 className="mt-1 text-[16px] font-semibold text-slate-900">{info.ticket?.subject}</h2>
          {info.ticket?.requested_by && <p className="mt-0.5 text-[12.5px] text-slate-500">Requested by {info.ticket.requested_by}</p>}
          {info.ticket?.description && (
            <RichView value={info.ticket.description} className="mt-3 text-[13px]"><p className="mt-3 whitespace-pre-wrap break-words text-[13px] text-slate-600">{info.ticket.description}</p></RichView>
          )}
          <div className="mt-4">
            <Field label="Comment (optional)">
              <Textarea value={comment} maxLength={2000} onChange={(e) => setComment(e.target.value)} />
            </Field>
          </div>
          <div className="mt-3 flex gap-2">
            <Btn variant="primary" className="!bg-[#005B96] !text-white" icon={<ThumbsUp size={14} />} busy={busy} onClick={() => vote("approve")}>Approve</Btn>
            <Btn variant="danger" icon={<ThumbsDown size={14} />} busy={busy} onClick={() => vote("reject")}>Reject</Btn>
          </div>
        </div>
      )}
    </div>
  );
}
