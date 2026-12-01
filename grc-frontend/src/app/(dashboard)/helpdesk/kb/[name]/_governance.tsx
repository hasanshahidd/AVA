"use client";

/**
 * Knowledge base article → controlled-document review (r18). A controlled article (marked here, or through its
 * category) is published only when its named reviewer approves it; the author submits a draft, the reviewer
 * approves or rejects with a comment. Owner and review-due date are shown; overdue ones show under the KB list's
 * "Due for review" filter.
 *   PUT  /helpdesk/articles/{name}/governance      (Settings admins) controlled, owner, reviewer, review due
 *   POST /helpdesk/articles/{name}/review/submit   (KB authors) {reviewer?}
 *   POST /helpdesk/articles/{name}/review/decide   (the named reviewer) {decision, comment}
 * Private file: not a route.
 */
import { useState } from "react";
import { CheckCircle2, Send, ShieldCheck, SlidersHorizontal, XCircle } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { useHd } from "../../_ui";
import { Btn, Field, FormError, Modal, Select, Textarea, Toggle, hdCall } from "../../_admin";
import { HouseDateInput } from "../../_house_date";
import { HowThisWorks } from "../../_how";
import { useMyEmail } from "../../_me";
import { fmtDate, fmtDateTime } from "../../_dates";

export type Governance = {
  controlled: boolean; controlled_by_category: boolean; owner?: string | null; reviewer?: string | null;
  review_due?: string | null; review_state?: "pending" | "approved" | "rejected" | null; review_comment?: string | null;
  reviewed_by?: string | null; reviewed_at?: string | null; due_for_review: boolean; version?: number | null;
};

const STATE = {
  pending: { label: "Waiting for review", cls: "bg-amber-50 text-amber-800" },
  approved: { label: "Approved", cls: "bg-emerald-50 text-emerald-700" },
  rejected: { label: "Rejected", cls: "bg-rose-50 text-rose-700" },
};

function usePeople() {
  const { data } = useHd<{ agents: { email: string; agent_name?: string }[] }>("/helpdesk/agents");
  return data?.agents || [];
}

function PersonSelect({ value, onChange, label, exclude }: { value: string; onChange: (v: string) => void; label: string; exclude?: string }) {
  const people = usePeople().filter((p) => p.email.toLowerCase() !== (exclude || "").toLowerCase());
  return (
    <Select aria-label={label} value={value} onChange={(e) => onChange(e.target.value)}>
      <option value="">— Select —</option>
      {value && !people.some((p) => p.email.toLowerCase() === value.toLowerCase()) && <option value={value}>{value}</option>}
      {people.map((p) => <option key={p.email} value={p.email}>{p.agent_name || p.email}</option>)}
    </Select>
  );
}

export function ReviewCard({ name, status, gov, onChanged }: { name: string; status: string; gov: Governance; onChanged: () => void }) {
  const { hasPermission } = usePermissions();
  const me = useMyEmail();
  const [modal, setModal] = useState<null | "settings" | "submit" | "approve" | "reject">(null);
  const canAdmin = hasPermission("helpdesk:settings:manage");
  if (!gov.controlled) {
    return canAdmin ? (
      <div className="flex justify-end">
        <Btn variant="subtle" icon={<ShieldCheck size={14} />} onClick={() => setModal("settings")}>Make it a controlled document</Btn>
        {modal && <GovernanceModal name={name} gov={gov} onClose={() => setModal(null)} onSaved={() => { setModal(null); onChanged(); }} />}
      </div>
    ) : null;
  }
  const isReviewer = !!me && me === (gov.reviewer || "").toLowerCase();
  const st = gov.review_state ? STATE[gov.review_state] : null;
  const close = () => setModal(null);
  const done = () => { setModal(null); onChanged(); };
  return (
    <section className="flex flex-wrap items-center gap-x-5 gap-y-2 rounded-xl border border-[#005B96]/20 bg-[#F5F9FC] px-4 py-2.5 text-[12.5px]">
      <span className="inline-flex items-center gap-1.5 font-semibold text-[#005B96]"><ShieldCheck size={15} /> Controlled document</span>
      <span><span className="text-slate-500">Owner</span> {gov.owner || "—"}</span>
      <span><span className="text-slate-500">Reviewer</span> {gov.reviewer || "Not named"}</span>
      <span className={gov.due_for_review && gov.review_state !== "pending" ? "font-semibold text-rose-700" : ""}>
        <span className="font-normal text-slate-500">Review due</span> {gov.review_due ? fmtDate(gov.review_due) : "Not set"}
      </span>
      {st && <span className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${st.cls}`}
        title={gov.reviewed_by ? `${st.label} by ${gov.reviewed_by}, ${fmtDateTime(gov.reviewed_at)}` : undefined}>{st.label}</span>}
      {gov.review_comment && <span className="text-slate-600">“{gov.review_comment}”</span>}
      <HowThisWorks compact>
        A controlled document is published only when its named reviewer approves it, for agents and for the portal
        alike. Save your changes as a Draft, then Submit for review. Any change after submitting withdraws it. The
        reviewer approves (it is published with its visibility) or rejects with a comment, and can&apos;t approve a
        version they wrote. Approving moves the review-due date on a year unless the reviewer picks another.
      </HowThisWorks>
      <span className="ml-auto flex gap-2">
        {gov.review_state === "pending" && isReviewer && <>
          <Btn variant="primary" icon={<CheckCircle2 size={14} />} onClick={() => setModal("approve")}>Approve</Btn>
          <Btn variant="danger" icon={<XCircle size={14} />} onClick={() => setModal("reject")}>Reject</Btn>
        </>}
        {gov.review_state !== "pending" && status !== "Published" && hasPermission("helpdesk:kb:author") &&
          <Btn variant="primary" icon={<Send size={14} />} onClick={() => setModal("submit")}>Submit for review</Btn>}
        {canAdmin && <Btn icon={<SlidersHorizontal size={14} />} onClick={() => setModal("settings")}>Governance</Btn>}
      </span>
      {modal === "settings" && <GovernanceModal name={name} gov={gov} onClose={close} onSaved={done} />}
      {modal === "submit" && <SubmitModal name={name} gov={gov} me={me} onClose={close} onSaved={done} />}
      {(modal === "approve" || modal === "reject") && <DecideModal name={name} decision={modal} onClose={close} onSaved={done} />}
    </section>
  );
}

function GovernanceModal({ name, gov, onClose, onSaved }: { name: string; gov: Governance; onClose: () => void; onSaved: () => void }) {
  const [controlled, setControlled] = useState(gov.controlled && !gov.controlled_by_category); // the article's own flag
  const [owner, setOwner] = useState(gov.owner || "");
  const [reviewer, setReviewer] = useState(gov.reviewer || "");
  const [due, setDue] = useState(gov.review_due || "");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const save = async () => {
    setBusy(true); setErr(null);
    const r = await hdCall("put", `/helpdesk/articles/${encodeURIComponent(name)}/governance`,
      { controlled, owner: owner || null, reviewer: reviewer || null, review_due: due || null });
    setBusy(false);
    if (r.ok) onSaved(); else setErr(r.error || "Couldn't save.");
  };
  return (
    <Modal open onClose={() => !busy && onClose()} title="Document governance"
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" busy={busy} onClick={save}>Save</Btn></>}>
      <div className="flex flex-col gap-3.5">
        <FormError msg={err} />
        {gov.controlled_by_category
          ? <p className="m-0 text-[12.5px] text-slate-600">Controlled through its category. Change that under Knowledge base → Categories.</p>
          : <Toggle checked={controlled} onChange={setControlled} label="Controlled document: published only with its reviewer's approval" />}
        <div className="grid grid-cols-2 gap-3">
          <Field label="Owner"><PersonSelect label="Owner" value={owner} onChange={setOwner} /></Field>
          <Field label="Reviewer"><PersonSelect label="Reviewer" value={reviewer} onChange={setReviewer} /></Field>
        </div>
        <Field label="Review due"><HouseDateInput label="Review due" value={due} onChange={setDue} /></Field>
      </div>
    </Modal>
  );
}

function SubmitModal({ name, gov, me, onClose, onSaved }: { name: string; gov: Governance; me: string; onClose: () => void; onSaved: () => void }) {
  const [reviewer, setReviewer] = useState(gov.reviewer && gov.reviewer.toLowerCase() !== me ? gov.reviewer : "");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const submit = async () => {
    if (!reviewer) { setErr("Name a reviewer."); return; }
    setBusy(true); setErr(null);
    const r = await hdCall("post", `/helpdesk/articles/${encodeURIComponent(name)}/review/submit`, { reviewer });
    setBusy(false);
    if (r.ok) onSaved(); else setErr(r.error || "Couldn't submit it.");
  };
  return (
    <Modal open onClose={() => !busy && onClose()} title="Submit for review"
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" busy={busy} icon={<Send size={14} />} onClick={submit}>Submit</Btn></>}>
      <div className="flex flex-col gap-3.5">
        <FormError msg={err} />
        <Field label="Reviewer" required><PersonSelect label="Reviewer" value={reviewer} onChange={setReviewer} exclude={me} /></Field>
      </div>
    </Modal>
  );
}

function DecideModal({ name, decision, onClose, onSaved }: { name: string; decision: "approve" | "reject"; onClose: () => void; onSaved: () => void }) {
  const [comment, setComment] = useState("");
  const [next, setNext] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const approve = decision === "approve";
  const send = async () => {
    if (!approve && !comment.trim()) { setErr("Say why it is rejected."); return; }
    setBusy(true); setErr(null);
    const r = await hdCall("post", `/helpdesk/articles/${encodeURIComponent(name)}/review/decide`,
      { decision, comment: comment.trim(), next_review_due: approve && next ? next : null });
    setBusy(false);
    if (r.ok) onSaved(); else setErr(r.error || "Couldn't record the decision.");
  };
  return (
    <Modal open onClose={() => !busy && onClose()} title={approve ? "Approve and publish" : "Reject"}
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn>
        <Btn variant={approve ? "primary" : "danger"} busy={busy} onClick={send}>{approve ? "Approve and publish" : "Reject"}</Btn></>}>
      <div className="flex flex-col gap-3.5">
        <FormError msg={err} />
        <Field label="Comment" required={!approve}><Textarea rows={4} maxLength={2000} value={comment} onChange={(e) => setComment(e.target.value)} /></Field>
        {approve && <Field label="Next review due" hint="Leave empty for a year from today"><HouseDateInput label="Next review due" value={next} onChange={setNext} /></Field>}
      </div>
    </Modal>
  );
}
