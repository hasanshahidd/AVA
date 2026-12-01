"use client";

/**
 * Resolve dialog (r14, owner: "Resolve isn't rich"): two columns. Left: the resolution code and rich notes (both
 * required; POST /tickets/{n}/resolve saves them with the status change), email the requester, knowledge capture.
 * Right: "What CAIVA knows" about this ticket: the thread in numbers, the approved RCA, linked changes, a knowledge
 * match (only when the server found a genuinely relevant one) and the remediation steps from the description.
 * "Fill with AI" composes the notes from the WHOLE ticket (server side: kb_ai.thread_text + context_lines) as What was
 * wrong / What was done / How it was verified / Follow-up, rendered as rich text; a few typed words are replaced
 * after a confirm, longer notes get "Insert AI draft below". It also picks the code and shows its real confidence.
 * An APPROVED RCA pre-fills the notes and code (resolvePrefill in ../../_flows.ts, self-checked).
 */
import { useEffect, useRef, useState } from "react";
import { CheckCircle2, Sparkles } from "lucide-react";
import { useHd } from "../../_ui";
import { RichEditor } from "@/components/editor/RichEditor";
import { aiMarkdownToHtml } from "@/components/editor/content";
import { Btn, Field, FormError, Modal, Select, hdCall } from "../../_admin";
import { confirmDialog } from "../../_confirm";
import { resolvePrefill } from "../../_flows";
import { aiNotesAction, remediationSteps, plainText } from "./_resolve_ai";

/** r13 (prod #15): the banner states what really happened to knowledge capture, decided by the server. */
export function captureOutcome(kc: { state?: string; reason?: string }): string {
  if (kc.state === "queued") return "Saving to Knowledge base → To review (the AI is drafting the article).";
  if (kc.state === "exists") return "Already saved to Knowledge base → To review.";
  if (kc.state === "skipped") return `Not captured to the knowledge base: ${kc.reason || "nothing to capture"}.`;
  return "";
}

type Suggestion = { field: string; value: string; label: string; confidence: number };

export function ResolveDialog({ t, data: ticketData, rca, canAuthorKb, autoAi, onClose, onResolved }: {
  t: any;
  /** the ticket detail payload (thread, related records) for "What CAIVA knows" */
  data?: any;
  /** the ticket's latest RCA run: when approved it pre-fills the notes and code */
  rca?: any;
  canAuthorKb: boolean;
  /** opened from the AI menu: fill with AI straight away */
  autoAi?: boolean;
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
  const [editorKey, setEditorKey] = useState(0); // remount the editor when the AI writes into it
  const [notify, setNotify] = useState(true);
  const [kb, setKb] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const id = encodeURIComponent(t.name);
  const [fromRca, setFromRca] = useState<{ code?: string; notes?: string }>({});
  const [ai, setAi] = useState<{ busy?: boolean; note?: string; code?: Suggestion; draft?: string; kb?: { title: string; name?: string } }>({});
  const prefilled = useRef(false);
  useEffect(() => {
    if (prefilled.current || !data) return; // once, after the codes are known
    prefilled.current = true;
    const p = resolvePrefill(rca, { code, notes }, data.codes || []);
    if (p.notes) { setNotes(p.notes); setEditorKey((k) => k + 1); }
    if (p.code) setCode(p.code);
    setFromRca(p);
    if (autoAi) void fillWithAi(p.notes || "", p.code || "");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data]);

  const setNotesFromAi = (html: string) => { setNotes(html); setEditorKey((k) => k + 1); };
  const fillWithAi = async (curNotes = notes, curCode = code) => {
    setAi({ busy: true });
    const r = await hdCall("post", "/helpdesk/ai/suggest-fields", {
      form: "resolve", ticket: String(t.name), text: { notes: plainText(curNotes) }, values: {}, fields: ["code", "notes"],
    });
    const res = r.data || {};
    if (!r.ok || res.error || res.configured === false) {
      return setAi({ note: res.message || res.error || r.error || "The AI couldn't answer. Try again." });
    }
    const sug: Suggestion[] = res.suggestions || [];
    const c = sug.find((s) => s.field === "code");
    const n = sug.find((s) => s.field === "notes");
    const next: typeof ai = { kb: res.kb_match || undefined, note: !c && !n ? (res.note || "No confident suggestion from this ticket yet.") : undefined };
    if (c && !curCode) setCode(String(c.value));
    if (c) next.code = c;
    if (n) {
      const html = aiMarkdownToHtml(String(n.value));
      const how = aiNotesAction(curNotes);
      if (how === "fill") setNotesFromAi(html);
      else if (how === "ask") {
        const words = plainText(curNotes).split(/\s+/).filter(Boolean).length;
        const ok = await confirmDialog({ title: "Use the AI draft?", message: `Replace your ${words} word${words === 1 ? "" : "s"} with the AI draft?`,
          confirmLabel: "Replace", cancelLabel: "Keep mine" });
        if (ok) setNotesFromAi(html); else next.draft = html;
      } else next.draft = html;
    }
    setAi(next);
    const after = [c && { field: "code", before: curCode || null, after: c.value }, n && { field: "notes", before: null, after: "(AI draft)" }].filter(Boolean);
    if (after.length) void hdCall("post", "/helpdesk/ai/accepted", { form: "resolve", fields: after }); // audit only
  };

  const submit = async () => {
    if (!code) return setErr("Pick a resolution code.");
    if (!plainText(notes)) return setErr("Describe how it was resolved.");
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
    if (!notify) msg += " The requester was not emailed.";
    else if (r.data?.notified === true) msg += " The notes were sent to the requester.";
    else if (r.data?.notified === false) msg += " The reply to the requester couldn't be sent — reply manually.";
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

  const fromRcaNow = (fromRca.notes && notes === fromRca.notes) || (fromRca.code && code === fromRca.code);
  return (
    <Modal open xwide onClose={() => { if (!busy) onClose(); }} title={`Resolve #${t.name}`} subtitle={t.subject || undefined}
      footer={<>
        <Btn onClick={onClose} disabled={busy}>Cancel</Btn>
        <Btn variant="primary" busy={busy} icon={<CheckCircle2 size={14} />} onClick={submit}>Resolve</Btn>
      </>}>
      <FormError msg={err} />
      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_300px]">
        <div className="flex min-w-0 flex-col gap-3">
          {fromRcaNow && (
            <p className="m-0 inline-flex w-fit items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] font-semibold text-emerald-700">
              <Sparkles size={11} /> From the approved root cause: edit as you need.
            </p>
          )}
          <Field label="Resolution code" required>
            <div className="flex items-center gap-2">
              <Select value={code} onChange={(e) => setCode(e.target.value)} autoFocus>
                <option value="">— Select —</option>
                {(data?.codes || []).map((c) => <option key={c} value={c}>{c}</option>)}
              </Select>
              {ai.code && (ai.code.value === code ? (
                <span title="How sure the AI is, from the ticket's evidence" className="shrink-0 rounded-full bg-[#005B96]/10 px-2 py-0.5 text-[11px] font-semibold text-[#005B96]">AI · {Math.round(ai.code.confidence * 100)}%</span>
              ) : (
                <button type="button" onClick={() => setCode(String(ai.code!.value))} className="shrink-0 rounded-full border border-[#005B96]/30 px-2 py-0.5 text-[11px] font-semibold text-[#005B96] hover:bg-[#005B96]/10">
                  AI: {ai.code.label} · {Math.round(ai.code.confidence * 100)}%
                </button>
              ))}
            </div>
          </Field>
          <div>
            <div className="mb-1 flex items-center justify-between gap-2">
              <span className="text-[12.5px] font-medium text-[#334155]">Resolution notes <span className="text-rose-600">*</span></span>
              <button type="button" onClick={() => void fillWithAi()} disabled={ai.busy}
                title="Writes the notes from the whole ticket: description, remediation steps, every reply and note, the approved root cause, linked changes and the CI"
                className="inline-flex h-7 items-center gap-1.5 rounded-lg border border-[#005B96]/25 bg-[#005B96]/[0.06] px-2.5 text-[12px] font-semibold text-[#005B96] hover:bg-[#005B96]/10 disabled:opacity-50">
                <Sparkles size={13} /> {ai.busy ? "Reading the ticket…" : "Fill with AI"}
              </button>
            </div>
            <RichEditor key={editorKey} value={notes} onChange={setNotes} maxChars={10000} minHeight={180} compact placeholder="What was wrong, what was done, how it was verified…" />
            {ai.note && <p className="m-0 mt-1 text-[11.5px] text-slate-500">{ai.note}</p>}
            {ai.draft && (
              <div className="mt-1.5 flex flex-wrap items-center gap-2 text-[12px]">
                <span className="text-slate-500">The AI has a draft.</span>
                <button type="button" onClick={() => { setNotesFromAi(`${notes}${ai.draft}`); setAi((a) => ({ ...a, draft: undefined })); }}
                  className="font-semibold text-[#005B96] hover:underline">Insert AI draft below</button>
                <button type="button" onClick={() => setAi((a) => ({ ...a, draft: undefined }))} className="text-slate-400 hover:text-slate-600">Dismiss</button>
              </div>
            )}
          </div>
          <label className="flex items-center gap-2 text-[12.5px] text-[#334155]">
            <input type="checkbox" checked={notify} onChange={(e) => setNotify(e.target.checked)} className="h-4 w-4 accent-[#005B96]" />
            Email these notes to the requester
          </label>
          {capturing ? (
            <div className="text-[12px] text-slate-500">
              The AI turns it into a knowledge article for review (personal details removed).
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
        <Knows t={t} data={ticketData} rca={rca} kb={ai.kb} />
      </div>
    </Modal>
  );
}

/** "What CAIVA knows": the facts the resolution should rest on, each one line; empty parts are left out. */
function Knows({ t, data, rca, kb }: { t: any; data?: any; rca?: any; kb?: { title: string; name?: string } }) {
  const conv: any[] = data?.conversation || [];
  const n = (re: RegExp) => conv.filter((m) => re.test(m.type || "")).length;
  const replies = conv.length - n(/activity/i) - n(/comment|note/i);
  const notes = n(/comment|note/i);
  const system = n(/activity/i);
  const cause = rca?.approved_by ? plainText(rca.approved_root_cause || rca.report?.probable_cause?.statement || "") : "";
  const changes: any[] = data?.related?.changes || [];
  const problems: any[] = data?.related?.problems || [];
  const steps = remediationSteps(t.description || "");
  const Label = ({ children }: { children: React.ReactNode }) => <div className="mb-0.5 text-[10.5px] font-semibold uppercase tracking-[.07em] text-[#64748B]">{children}</div>;
  return (
    <aside aria-label="What CAIVA knows" className="space-y-3 rounded-xl border border-[#E2E5EC] bg-[#F9FAFC] p-3 text-[12.5px] text-[#334155]">
      <div className="text-[12.5px] font-bold text-[#0F172A]">What CAIVA knows</div>
      <div>
        <Label>Timeline</Label>
        {replies} repl{replies === 1 ? "y" : "ies"} · {notes} internal note{notes === 1 ? "" : "s"} · {system} system event{system === 1 ? "" : "s"}
      </div>
      {cause && <div><Label>Approved root cause</Label><p className="m-0 line-clamp-4" title={cause}>{cause}</p></div>}
      {(changes.length > 0 || problems.length > 0) && (
        <div>
          <Label>Linked records</Label>
          <ul className="m-0 list-none space-y-0.5 p-0">
            {[...problems.map((x) => ({ ...x, kind: "Problem" })), ...changes.map((x) => ({ ...x, kind: "Change" }))].slice(0, 5).map((x) => (
              <li key={x.kind + x.name} className="truncate" title={x.subject}>{x.kind} #{x.name}{x.status ? ` · ${x.status}` : ""}{x.subject ? `: ${x.subject}` : ""}</li>
            ))}
          </ul>
        </div>
      )}
      {kb && <div><Label>Knowledge match</Label>{kb.title}</div>}
      {steps.length > 0 && (
        <div>
          <Label>Remediation steps (description)</Label>
          <ol className="m-0 list-decimal space-y-0.5 pl-4">{steps.map((s, i) => <li key={i}>{s}</li>)}</ol>
        </div>
      )}
      {t.ci?.name && <div><Label>Affected CI</Label>{t.ci.name}</div>}
    </aside>
  );
}
