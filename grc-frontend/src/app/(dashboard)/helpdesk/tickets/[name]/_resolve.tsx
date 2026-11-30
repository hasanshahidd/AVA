"use client";

/**
 * Resolve dialog: a resolution code + notes are required (POST /tickets/{n}/resolve
 * saves them in the same commit as the status change). Optional: email the notes to
 * the requester, and draft a KB article from them (needs helpdesk:kb:author; the draft
 * is linked to the ticket so it shows in its Knowledge card).
 * ai-kb: with knowledge capture on (and AI connected) the AI drafts the article itself
 * after the resolve; in auto-publish mode a KB author can tick "Publish" instead.
 */
import { useState } from "react";
import { CheckCircle2 } from "lucide-react";
import { useHd } from "../../_ui";
import { RichEditor } from "@/components/editor/RichEditor";
import { isHtml, toEditorHtml } from "@/components/editor/content";
import { Btn, Field, FormError, Modal, Select, Textarea, hdCall } from "../../_admin";
import { AiSuggest } from "../../_ai_assist";

export function ResolveDialog({ t, canAuthorKb, onClose, onResolved }: {
  t: any;
  canAuthorKb: boolean;
  onClose: () => void;
  onResolved: (msg: string) => void;
}) {
  const { data } = useHd<{ codes: string[] }>("/helpdesk/resolution-codes");
  const cap = useHd<{ mode: string; ai: boolean }>("/helpdesk/kb/capture-settings").data;
  const capturing = !!cap?.ai && cap.mode !== "off";
  const [publishKb, setPublishKb] = useState(false);
  const [code, setCode] = useState("");
  const [notes, setNotes] = useState("");
  const [notify, setNotify] = useState(true);
  const [kb, setKb] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const id = encodeURIComponent(t.name);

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
    if (capturing) {
      msg += " The AI is writing a knowledge article from this ticket (Knowledge Base → Knowledge from resolved tickets).";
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
