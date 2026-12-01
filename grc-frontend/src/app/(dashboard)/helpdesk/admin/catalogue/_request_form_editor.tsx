"use client";

/** "Request form" on a request item's editor (r18): the ordered questions a requester answers on the portal.
 *  Each has a label, a type, required, help text (shown behind (i)), choices for a choice question, and an
 *  optional "show only when" on an earlier choice or yes/no question. Saved with the item (the dialog's Save
 *  calls the function this registers): PUT /helpdesk/admin/catalogue/requests/{id}/form replaces the form, a
 *  kept question keeps its answers. Private file: not a route. */
import { useEffect, useRef, useState } from "react";
import { ArrowDown, ArrowUp, Plus, Trash2 } from "lucide-react";
import { apiClient } from "@/lib/api";
import { Btn, Input, Select, Textarea, Toggle, hdCall } from "../../_admin";
import { HowThisWorks } from "../../_how";
import { TYPE_LABEL, type FormQuestion, type QType } from "../../_request_form";

type Draft = {
  key: string; id?: number; label: string; field_type: QType; options: string; required: boolean;
  help_text: string; showIf: string; equals: string; // showIf = the key of an earlier question, "" = always shown
};
const CHOICE: QType[] = ["select", "multiselect"];
const TYPES = Object.keys(TYPE_LABEL) as QType[];
let seq = 0;
const blank = (): Draft => ({ key: `n${++seq}`, label: "", field_type: "text", options: "", required: false, help_text: "", showIf: "", equals: "" });
const answersOf = (q?: Draft) => (!q ? [] : q.field_type === "yesno" ? ["Yes", "No"] : q.options.split("\n").map((o) => o.trim()).filter(Boolean));

function fromServer(qs: FormQuestion[]): Draft[] {
  return qs.map((q) => ({
    key: `q${q.id}`, id: q.id, label: q.label, field_type: q.field_type, options: (q.options || []).join("\n"),
    required: q.required, help_text: q.help_text || "", showIf: q.show_if ? `q${q.show_if.field_id}` : "", equals: q.show_if?.equals || "",
  }));
}

/** The body PUT sends, or an error to show (a show-if pointing below its question or at a removed one). */
function payload(qs: Draft[]): { questions: any[] } | string {
  const out: any[] = [];
  for (let i = 0; i < qs.length; i++) {
    const q = qs[i];
    if (!q.label.trim()) return `Question ${i + 1} needs a label.`;
    const at = q.showIf ? qs.findIndex((x) => x.key === q.showIf) : -1;
    if (q.showIf && (at < 0 || at >= i)) return `“${q.label}” can only depend on a question above it.`;
    if (q.showIf && !q.equals) return `Pick the answer that shows “${q.label}”.`;
    out.push({
      ...(q.id ? { id: q.id } : {}), label: q.label.trim(), field_type: q.field_type, required: q.required,
      options: CHOICE.includes(q.field_type) ? answersOf(q) : [], help_text: q.help_text.trim() || null,
      show_if: q.showIf ? { index: at, equals: q.equals } : null,
    });
  }
  return { questions: out };
}

export function RequestFormEditor({ itemId, register }: { itemId: number | null; register: (save: (() => Promise<string | null>) | null) => void }) {
  const [qs, setQs] = useState<Draft[] | null>(null);
  const [loadErr, setLoadErr] = useState<string | null>(null);
  const loaded = useRef("");

  useEffect(() => {
    if (itemId == null) { setQs(null); return; }
    let alive = true;
    apiClient.get(`/helpdesk/admin/catalogue/requests/${itemId}/form`)
      .then((r) => { if (!alive) return; const d = fromServer(r.data?.questions || []); setQs(d); loaded.current = JSON.stringify(payload(d)); })
      .catch(() => { if (alive) setLoadErr("Couldn't load this item's form."); });
    return () => { alive = false; };
  }, [itemId]);

  // the dialog's Save runs this after the item itself saved; nothing changed = no request
  const latest = useRef(qs);
  latest.current = qs;
  useEffect(() => {
    if (itemId == null) { register(null); return; }
    register(async () => {
      const cur = latest.current;
      if (!cur) return null;
      const body = payload(cur);
      if (typeof body === "string") return body;
      if (JSON.stringify(body) === loaded.current) return null;
      const r = await hdCall("put", `/helpdesk/admin/catalogue/requests/${itemId}/form`, body);
      return r.ok ? null : `Request form: ${r.error || "couldn't save it."}`;
    });
    return () => register(null);
  }, [itemId, register]);

  const set = (key: string, patch: Partial<Draft>) => setQs((l) => (l || []).map((q) => (q.key === key ? { ...q, ...patch } : q)));
  const move = (i: number, d: -1 | 1) => setQs((l) => {
    const n = [...(l || [])];
    [n[i], n[i + d]] = [n[i + d], n[i]];
    return n;
  });

  return (
    <section aria-label="Request form" className="border-t border-[#EEF1F5] pt-3.5">
      <div className="mb-2 flex items-center gap-1">
        <h3 className="m-0 text-[13px] font-bold text-[#0F172A]">Request form</h3>
        <HowThisWorks compact>
          The questions a requester answers when they pick this item on the portal, in this order. Required answers
          must be given before the request can be sent; the help text shows behind an (i) next to the question.
          &ldquo;Show only when&rdquo; hides a question until an earlier choice or yes/no question has that answer. The
          answers appear on the ticket as Request details, where agents can correct them.
        </HowThisWorks>
      </div>
      {itemId == null ? <p className="m-0 text-[12.5px] text-[#94A3B8]">Create the item first, then add its request form.</p>
        : loadErr ? <p className="m-0 text-[12.5px] text-rose-600">{loadErr}</p>
          : qs === null ? <p className="m-0 text-[12.5px] text-[#94A3B8]">Loading the form…</p> : (
            <div className="space-y-2">
              {qs.length === 0 && <p className="m-0 text-[12.5px] text-[#94A3B8]">No questions: requesters only describe what they need.</p>}
              {qs.map((q, i) => {
                const sources = qs.slice(0, i).filter((s) => s.field_type === "yesno" || CHOICE.includes(s.field_type));
                return (
                  <div key={q.key} className="space-y-2 rounded-lg border border-[#E2E5EC] p-2.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="w-5 text-center text-[11.5px] font-semibold text-[#94A3B8]">{i + 1}</span>
                      <div className="min-w-[180px] flex-1"><Input aria-label={`Question ${i + 1} label`} placeholder="Question" maxLength={120} value={q.label} onChange={(e) => set(q.key, { label: e.target.value })} /></div>
                      <div className="w-44"><Select aria-label={`Question ${i + 1} type`} value={q.field_type} onChange={(e) => set(q.key, { field_type: e.target.value as QType })}>
                        {TYPES.map((t) => <option key={t} value={t}>{TYPE_LABEL[t]}</option>)}
                      </Select></div>
                      <Toggle checked={q.required} onChange={(v) => set(q.key, { required: v })} label="Required" />
                      <div className="ml-auto flex items-center">
                        <button type="button" aria-label="Move up" disabled={i === 0} onClick={() => move(i, -1)} className="rounded p-1 text-slate-400 hover:bg-slate-100 disabled:opacity-30"><ArrowUp size={14} /></button>
                        <button type="button" aria-label="Move down" disabled={i === qs.length - 1} onClick={() => move(i, 1)} className="rounded p-1 text-slate-400 hover:bg-slate-100 disabled:opacity-30"><ArrowDown size={14} /></button>
                        <button type="button" aria-label={`Remove question ${i + 1}`} onClick={() => setQs(qs.filter((x) => x.key !== q.key))} className="rounded p-1 text-slate-400 hover:bg-rose-50 hover:text-rose-600"><Trash2 size={14} /></button>
                      </div>
                    </div>
                    <div className="grid gap-2 pl-7 md:grid-cols-2">
                      {CHOICE.includes(q.field_type) && (
                        <Textarea aria-label={`Question ${i + 1} choices`} rows={3} placeholder="Choices, one per line" value={q.options} onChange={(e) => set(q.key, { options: e.target.value })} />
                      )}
                      <Input aria-label={`Question ${i + 1} help text`} placeholder="Help text (optional)" maxLength={500} value={q.help_text} onChange={(e) => set(q.key, { help_text: e.target.value })} />
                      {sources.length > 0 && (
                        <div className="flex gap-2">
                          <Select aria-label={`Question ${i + 1} show only when`} value={q.showIf} onChange={(e) => set(q.key, { showIf: e.target.value, equals: "" })}>
                            <option value="">Always shown</option>
                            {sources.map((s) => <option key={s.key} value={s.key}>Only when “{s.label || "Untitled"}” is…</option>)}
                          </Select>
                          {q.showIf && (
                            <Select aria-label={`Question ${i + 1} shown for answer`} value={q.equals} onChange={(e) => set(q.key, { equals: e.target.value })}>
                              <option value="">Choose…</option>
                              {answersOf(qs.find((s) => s.key === q.showIf)).map((a) => <option key={a} value={a}>{a}</option>)}
                            </Select>
                          )}
                        </div>
                      )}
                    </div>
                  </div>
                );
              })}
              <Btn variant="subtle" icon={<Plus size={14} />} onClick={() => setQs([...qs, blank()])}>Add question</Btn>
            </div>
          )}
    </section>
  );
}
