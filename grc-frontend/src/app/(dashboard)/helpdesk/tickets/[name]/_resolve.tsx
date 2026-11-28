"use client";

/**
 * Resolve dialog: a resolution code + notes are required (POST /tickets/{n}/resolve
 * saves them in the same commit as the status change). Optional: email the notes to
 * the requester, and draft a KB article from them (needs helpdesk:kb:author; the draft
 * is linked to the ticket so it shows in its Knowledge card).
 */
import { useState } from "react";
import { CheckCircle2 } from "lucide-react";
import { useHd } from "../../_ui";
import { RichEditor } from "@/components/editor/RichEditor";
import { isHtml } from "@/components/editor/content";
import { Btn, Field, FormError, Modal, Select, Textarea, hdCall } from "../../_admin";

const esc = (s: string) => s.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

export function ResolveDialog({ t, canAuthorKb, onClose, onResolved }: {
  t: any;
  canAuthorKb: boolean;
  onClose: () => void;
  onResolved: (msg: string) => void;
}) {
  const { data } = useHd<{ codes: string[] }>("/helpdesk/resolution-codes");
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
    });
    if (!r.ok || r.data?.ok === false) {
      setBusy(false);
      return setErr(r.data?.error || r.error || "Couldn't resolve this ticket.");
    }
    let msg = `Resolved: ${code}.`;
    if (r.data?.notified === true) msg += " The notes were sent to the requester.";
    if (r.data?.notified === false) msg += " The reply to the requester couldn't be sent — reply manually.";
    if (kb && canAuthorKb) {
      const a = await hdCall("post", "/helpdesk/articles", {
        title: t.subject || `Ticket #${t.name}`, status: "Draft",
        content: `<p><strong>Problem:</strong> ${esc(t.subject || "")}</p><p><strong>Resolution (${esc(code)}):</strong></p>${isHtml(notes) ? notes : `<p>${esc(notes.trim()).replace(/\n/g, "<br>")}</p>`}`,
      });
      const article = a.data?.article;
      const linked = article ? await hdCall("post", `/helpdesk/tickets/${id}/kb-links`, { article_id: Number(article) }) : null;
      msg += article && linked?.ok ? " A draft KB article was created." : " The KB draft couldn't be created.";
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
          <RichEditor value={notes} onChange={setNotes} maxChars={10000} minHeight={120} placeholder="What was wrong and what fixed it…" />
        </Field>
        <label className="flex items-center gap-2 text-[12.5px] text-[#334155]">
          <input type="checkbox" checked={notify} onChange={(e) => setNotify(e.target.checked)} className="h-4 w-4 accent-[#005B96]" />
          Email these notes to the requester
        </label>
        {canAuthorKb && (
          <label className="flex items-center gap-2 text-[12.5px] text-[#334155]">
            <input type="checkbox" checked={kb} onChange={(e) => setKb(e.target.checked)} className="h-4 w-4 accent-[#005B96]" />
            Create a draft knowledge-base article from this
          </label>
        )}
      </div>
    </Modal>
  );
}
