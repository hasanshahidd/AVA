"use client";

/**
 * "Apply macro" on the ticket header. A macro is a saved reply with actions
 * (built in Canned responses & macros). Pick one → the server renders its reply
 * against this ticket and lists the actions that still apply → Apply sends the
 * reply (optional) and then runs the actions.
 *   GET  /helpdesk/canned-responses
 *   GET  /helpdesk/saved-replies/{id}/rendered?ticket_id={name}
 *   POST /helpdesk/tickets/{name}/reply                       (when sending the reply)
 *   POST /helpdesk/tickets/{name}/apply-saved-reply-actions   {saved_reply_id} (server runs the stored actions)
 */
import { useState } from "react";
import Link from "next/link";
import { Wand2 } from "lucide-react";
import { useHd } from "../../_ui";
import { Btn, Field, FormError, Modal, Select, hdCall } from "../../_admin";
import { AiSuggest } from "../../_ai_assist";
import { isEmptyHtml } from "../../RichText";
import { sanitizeHtml } from "../../_sanitize";
import { apiClient } from "@/lib/api";

type Rendered = { title: string; message: string; actions: { action_type: string; value: string; label: string }[] };

export function ApplyMacro({ name, onDone }: { name: string; onDone: (msg: string) => void }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button onClick={() => setOpen(true)} title="Apply macro: send a saved reply and run its actions in one go" aria-label="Apply macro"
        className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 text-[13px] text-slate-600 hover:bg-slate-50">
        <Wand2 size={14} /> <span className="hidden min-[1420px]:inline">Apply macro</span>
      </button>
      {open && <MacroDialog name={name} onClose={() => setOpen(false)} onDone={(m) => { setOpen(false); onDone(m); }} />}
    </>
  );
}

function MacroDialog({ name, onClose, onDone }: { name: string; onClose: () => void; onDone: (msg: string) => void }) {
  const { data, loading } = useHd<{ responses: any[] }>("/helpdesk/canned-responses");
  const [pick, setPick] = useState("");
  const [preview, setPreview] = useState<Rendered | null>(null);
  const [send, setSend] = useState(true);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const id = encodeURIComponent(name);
  const list = data?.responses || [];

  const choose = async (v: string) => {
    setPick(v); setPreview(null); setErr(null);
    if (!v) return;
    try {
      const res = await apiClient.get(`/helpdesk/saved-replies/${encodeURIComponent(v)}/rendered`, { params: { ticket_id: name } });
      setPreview(res.data);
      setSend(!isEmptyHtml(res.data?.message || ""));
    } catch (e: any) {
      setErr(e?.response?.data?.detail || "Couldn't load that macro.");
    }
  };

  const apply = async () => {
    if (!preview) return;
    setBusy(true); setErr(null);
    if (send && !isEmptyHtml(preview.message)) {
      const r = await hdCall("post", `/helpdesk/tickets/${id}/reply`, { content: preview.message, body: preview.message, internal: false });
      if (!r.ok || r.data?.ok === false) { setBusy(false); return setErr(r.data?.error || r.error || "The reply couldn't be sent, so no actions ran."); }
    }
    let msg = send ? "Macro reply sent." : "";
    if (preview.actions.length) {
      const r = await hdCall("post", `/helpdesk/tickets/${id}/apply-saved-reply-actions`, { saved_reply_id: pick });
      if (!r.ok) { setBusy(false); return setErr(`${msg} The actions failed: ${r.error || "unknown error"}`.trim()); }
      const applied = r.data?.applied?.length || 0;
      const skipped: { action_type: string; reason?: string }[] = r.data?.skipped || [];
      msg += ` ${applied} action${applied === 1 ? "" : "s"} applied.`;
      if (skipped.length) msg += ` Skipped: ${skipped.map((s) => `${s.action_type} (${s.reason || "no longer valid"})`).join("; ")}.`;
    }
    setBusy(false);
    onDone(msg.trim() || "Nothing to apply.");
  };

  return (
    <Modal open wide onClose={() => !busy && onClose()} title="Apply macro" subtitle={`Ticket #${name}`}
      footer={<>
        <Btn onClick={onClose} disabled={busy}>Cancel</Btn>
        <Btn variant="primary" busy={busy} disabled={!preview || (!send && !preview.actions.length)} onClick={apply} icon={<Wand2 size={14} />}>Apply</Btn>
      </>}>
      <FormError msg={err} />
      <div className="flex flex-col gap-3.5">
        <p className="m-0 rounded-lg bg-slate-50 px-3 py-2 text-[12px] text-slate-600">
          A macro sends a saved reply and updates the ticket in one step (status, priority, team, assignee, tags, internal note).
          Check the preview below, then Apply. Build and edit macros under{" "}
          <Link href="/helpdesk/canned" className="font-medium text-[#005B96] hover:underline">Canned responses &amp; macros</Link>.
        </p>
        <Field label="Macro">
          <Select value={pick} onChange={(e) => choose(e.target.value)} disabled={loading || busy} autoFocus>
            <option value="">{loading ? "Loading…" : list.length ? "— Pick a macro or saved reply —" : "No saved replies yet"}</option>
            {list.map((r) => (
              <option key={r.name} value={r.name}>{r.title}{r.actions?.length ? ` · ${r.actions.length} action${r.actions.length === 1 ? "" : "s"}` : ""}</option>
            ))}
          </Select>
        </Field>
        <AiSuggest form="macro_pick" ticket={name} text={{}} fields={{ macro: [pick, (v: string) => choose(v)] }} />
        {preview && (
          <>
            <div>
              <div className="mb-1 text-[11.5px] font-semibold text-[#475569]">Reply to the requester (filled in for this ticket)</div>
              {isEmptyHtml(preview.message) ? (
                <p className="m-0 text-[12px] text-slate-400">This macro has no reply text — only its actions will run.</p>
              ) : (
                <div className="prose prose-sm max-h-60 max-w-none overflow-y-auto whitespace-pre-wrap rounded-lg border border-slate-200 bg-white p-3 text-slate-700"
                  dangerouslySetInnerHTML={{ __html: sanitizeHtml(preview.message) }} />
              )}
              {!isEmptyHtml(preview.message) && (
                <label className="mt-2 inline-flex items-center gap-2 text-[12.5px] text-[#334155]">
                  <input type="checkbox" checked={send} onChange={(e) => setSend(e.target.checked)} className="h-4 w-4 accent-[#005B96]" />
                  Send this reply
                </label>
              )}
            </div>
            <div>
              <div className="mb-1 text-[11.5px] font-semibold text-[#475569]">Actions</div>
              {preview.actions.length ? (
                <ul className="m-0 list-none space-y-1 p-0">
                  {preview.actions.map((a, i) => (
                    <li key={i} className="flex gap-2 text-[12.5px]">
                      <span className="w-32 shrink-0 font-medium text-[#0F172A]">{a.action_type}</span>
                      <span className="min-w-0 break-words text-[#475569]">{a.label || "—"}</span>
                    </li>
                  ))}
                </ul>
              ) : <p className="m-0 text-[12px] text-slate-400">No actions — this only sends the reply.</p>}
            </div>
          </>
        )}
      </div>
    </Modal>
  );
}
