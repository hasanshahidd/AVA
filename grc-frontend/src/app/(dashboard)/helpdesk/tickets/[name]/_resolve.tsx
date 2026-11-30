"use client";

/**
 * Resolve dialog: a resolution code + notes are required (POST /tickets/{n}/resolve
 * saves them in the same commit as the status change). Optional: email the notes to
 * the requester, and draft a KB article from them (needs helpdesk:kb:author; the draft
 * is linked to the ticket so it shows in its Knowledge card).
 * ai-kb: with knowledge capture on (and AI connected) the AI drafts the article itself
 * after the resolve; in auto-publish mode a KB author can tick "Publish" instead.
 * r13: an APPROVED RCA pre-fills the notes (cause + fix) and the code, tagged "From approved RCA", still editable
 * (resolvePrefill in ../../_flows.ts, self-checked); nothing typed is replaced.
 */
import { useEffect, useRef, useState } from "react";
import { CheckCircle2, Sparkles } from "lucide-react";
import { useHd } from "../../_ui";
import { RichEditor } from "@/components/editor/RichEditor";
import { isHtml, toEditorHtml } from "@/components/editor/content";
import { Btn, Field, FormError, Modal, Select, Textarea, hdCall } from "../../_admin";
import { AiSuggest } from "../../_ai_assist";
import { resolvePrefill } from "../../_flows";

/** r13 (prod #15): the banner states what really happened to knowledge capture, decided by the server. */
export function captureOutcome(kc: { state?: string; reason?: string }): string {
  if (kc.state === "queued") return "Saving to Knowledge base → To review (the AI is drafting the article).";
  if (kc.state === "exists") return "Already saved to Knowledge base → To review.";
  if (kc.state === "skipped") return `Not captured to the knowledge base: ${kc.reason || "nothing to capture"}.`;
  return "";
}

export function ResolveDialog({ t, rca, canAuthorKb, onClose, onResolved }: {
  t: any;
  /** the ticket's latest RCA run: when approved it pre-fills the notes and code */
  rca?: any;
  canAuthorKb: boolean;
  onClose: () => void;
  onResolved: (msg: string) => void;
}) {
  const { data } = useHd<{ codes: string[] }>("/helpdesk/resolution-codes");
  const cap = useHd<{ mode: string; ai: boolean; skip_codes?: string[] }>("/helpdesk/kb/capture-settings").data;
  const [publishKb, setPublishKb] = useState(false);
  const [code, setCode] = useState("");
  // deploy 4: a code set to be skipped writes no article, so capture (and its line) only applies to a code that does
  const capturing = !!cap?.ai && cap.mode !== "off" && !(cap.skip_codes || []).includes(code);
  const [notes, setNotes] = useState("");
  const [notify, setNotify] = useState(true);
  const [kb, setKb] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const id = encodeURIComponent(t.name);
  const [fromRca, setFromRca] = useState<{ code?: string; notes?: string }>({});
  const prefilled = useRef(false);
  useEffect(() => {
    if (prefilled.current || !data) return; // once, after the codes are known
    prefilled.current = true;
    const p = resolvePrefill(rca, { code, notes }, data.codes || []);
    if (p.notes) setNotes(p.notes);
    if (p.code) setCode(p.code);
    setFromRca(p);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data]);
  const rcaTag = (
    <p className="m-0 inline-flex w-fit items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] font-semibold text-emerald-700">
      <Sparkles size={11} /> From approved RCA: the code and notes below come from its cause and fix. Edit them as you need.
    </p>
  );

  const submit = async () => {
    if (!code) return setErr("Pick a resolution code.");
    if (!notes.trim()) return setErr("Describe how it was resolved.");
    setBusy(true); setErr(null);
    const r = await hdCall("post", `/helpdesk/tickets/${id}/resolve`, {
      resolution_code: code, notes: notes.trim(), notify_requester: notify,
      publish_kb: capturing && cap?.mode === "auto_publish" && canAuthorKb && publishKb,
    });
    if (!r.ok || r.data?.ok === false) {
      setBusy(false);
      return setErr(r.data?.error || r.error || "Couldn't resolve this ticket.");
    }
    let msg = `Resolved: ${code}.`;
    if (r.data?.notified === true) msg += " The notes were sent to the requester.";
    if (r.data?.notified === false) msg += " The reply to the requester couldn't be sent — reply manually.";
    const kc = r.data?.kb_capture as { state?: string; reason?: string } | undefined;
    if (capturing && kc?.state) {
      msg += " " + captureOutcome(kc);
    } else if (kb && canAuthorKb) {
      const a = await hdCall("post", `/helpdesk/tickets/${id}/kb-draft`); // one linked draft per ticket
      msg += a.ok && a.data?.article ? " A draft KB article was created." : " The KB draft couldn't be created.";
    }
    setBusy(false);
    onResolved(msg);
  };

  return (
    <Modal open onClose={() => { if (!busy) onClose(); }} title={`Resolve #${t.name}`} subtitle={t.subject || undefined}
      footer={<>
        <Btn onClick={onClose} disabled={busy}>Cancel</Btn>
        <Btn variant="primary" busy={busy} icon={<CheckCircle2 size={14} />} onClick={submit}>Resolve</Btn>
      </>}>
      <FormError msg={err} />
      <div className="flex flex-col gap-3.5">
        {((fromRca.notes && notes === fromRca.notes) || (fromRca.code && code === fromRca.code)) && rcaTag}
        <Field label="Resolution code" required>
          <Select value={code} onChange={(e) => setCode(e.target.value)} autoFocus>
            <option value="">— Select —</option>
            {(data?.codes || []).map((c) => <option key={c} value={c}>{c}</option>)}
          </Select>
        </Field>
        <Field label="Resolution notes" required hint="What was wrong and what fixed it. Kept on the ticket.">
          <RichEditor value={notes} onChange={setNotes} maxChars={10000} minHeight={110} compact placeholder="What was wrong and what fixed it…" />
        </Field>
        <AiSuggest form="resolve" ticket={t.name} text={{ notes }} fields={{ code: [code, setCode], notes: [notes, (v: string) => setNotes(toEditorHtml(v))] }} />
        <label className="flex items-center gap-2 text-[12.5px] text-[#334155]">
          <input type="checkbox" checked={notify} onChange={(e) => setNotify(e.target.checked)} className="h-4 w-4 accent-[#005B96]" />
          Email these notes to the requester
        </label>
        {capturing ? (
          <div className="rounded-lg bg-slate-50 px-3 py-2 text-[12px] text-slate-600">
            The AI will turn this ticket into a knowledge article (personal details removed) for review in Knowledge
            Base → Knowledge from resolved tickets.
            {cap?.mode === "auto_publish" && canAuthorKb && (
              <label className="mt-1.5 flex items-center gap-2 text-[12.5px] text-[#334155]">
                <input type="checkbox" checked={publishKb} onChange={(e) => setPublishKb(e.target.checked)} className="h-4 w-4 accent-[#005B96]" />
                Publish it to the knowledge base straight away
              </label>
            )}
          </div>
        ) : canAuthorKb && (
          <label className="flex items-center gap-2 text-[12.5px] text-[#334155]">
            <input type="checkbox" checked={kb} onChange={(e) => setKb(e.target.checked)} className="h-4 w-4 accent-[#005B96]" />
            Create a draft knowledge-base article from this
          </label>
        )}
      </div>
    </Modal>
  );
}
