"use client";

/** The Problem record tab on a problem ticket: symptom, root cause, workaround and permanent fix, each edited in
 *  place with the rich editor (PUT /helpdesk/problems/{id}, one field at a time), the known-error flag, the linked
 *  incidents, "Fill with AI" (symptom, workaround, impact, urgency from the ticket) and "Run root-cause analysis"
 *  (the root cause itself comes from an approved RCA). "Edit all" opens the Problems page's panel for impact,
 *  urgency and incident links. Editing needs helpdesk:processes:manage, as the API. */
import { useState } from "react";
import Link from "next/link";
import { Bug, Pencil, Sparkles, SlidersHorizontal } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { ProblemPanel, linkedIds } from "../../problems/_panel";
import { RichView } from "@/components/editor/RichView";
import { RichEditor } from "@/components/editor/RichEditor";
import { isEmptyHtml, toEditorHtml } from "@/components/editor/content";
import { Btn, FormError, Toggle, hdCall } from "../../_admin";
import { AiSuggest } from "../../_ai_assist";
import { humanize } from "@/lib/hdFormat";
import { Card, Label } from "./_kit";
import { useHd } from "../../_ui";
import { useQueryParam } from "@/lib/useQueryParam";
import { rcaBase } from "./_rca_parts"; // rd-rca-kb D4: what approving the RCA filled
import type { RcaAnswer } from "./_rca_types";

type Key = "symptom" | "root_cause" | "workaround" | "problem_resolution";
const FIELDS: { key: Key; label: string; empty: string; placeholder: string }[] = [
  { key: "symptom", label: "Symptom", empty: "What users see is not recorded yet.", placeholder: "What users observe: errors, behaviour, affected services." },
  { key: "root_cause", label: "Root cause", empty: "Not known yet. Run the root-cause analysis and approve it to fill this.", placeholder: "What is actually causing this?" },
  { key: "workaround", label: "Workaround", empty: "No workaround recorded.", placeholder: "Temporary mitigation while the fix is pending." },
  { key: "problem_resolution", label: "Permanent fix", empty: "No permanent fix recorded.", placeholder: "The permanent fix, or the change that delivers it." },
];

function Field({ label, value, empty, placeholder, canEdit, draft, onEdit, onDraft, onSave, onCancel, busy, fromRca }: {
  label: string; value?: string | null; empty: string; placeholder: string; canEdit: boolean; fromRca?: boolean;
  draft: string | null; onEdit: () => void; onDraft: (v: string) => void; onSave: () => void; onCancel: () => void; busy: boolean;
}) {
  return (
    <div className="min-w-0 rounded-lg border border-[#EEF1F5] bg-[#F9FAFC] p-3">
      <div className="flex items-center gap-2">
        <Label>{label}</Label>
        {fromRca && <span title="Written by approving the root cause analysis; editing it here keeps your text" className="mb-1 rounded-full bg-emerald-50 px-2 py-0.5 text-[10.5px] font-semibold text-emerald-700">From approved RCA</span>}
        {canEdit && draft === null && (
          <button onClick={onEdit} className="ml-auto mb-1 inline-flex items-center gap-1 text-[11.5px] font-semibold text-[var(--color-base)] hover:underline">
            <Pencil size={11} /> {value ? "Edit" : "Add"}
          </button>
        )}
      </div>
      {draft === null ? (
        <div className="break-words text-[13px] leading-relaxed text-slate-700">
          {value ? <RichView value={value} /> : <span className="text-slate-400">{empty}</span>}
        </div>
      ) : (
        <div className="space-y-2">
          <RichEditor value={draft} onChange={onDraft} minHeight={110} placeholder={placeholder} ariaLabel={label} autoFocus />
          <div className="flex justify-end gap-2">
            <Btn onClick={onCancel} disabled={busy}>Cancel</Btn>
            <Btn variant="primary" busy={busy} onClick={onSave}>Save</Btn>
          </div>
        </div>
      )}
    </div>
  );
}

export function ProblemRecord({ t, onChanged }: { t: any; onChanged: () => void }) {
  const { hasPermission } = usePermissions();
  const canManage = hasPermission("helpdesk:tickets:edit") && hasPermission("helpdesk:processes:manage");
  const [drafts, setDrafts] = useState<Partial<Record<Key, string>>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [ai, setAi] = useState(false);
  const [fill, setFill] = useQueryParam<string>("fill", ""); // ?fill=1: the header AI menu's "Fill problem record"
  const aiOpen = ai || fill === "1";
  const [panel, setPanel] = useState(false);
  const id = encodeURIComponent(t.name);
  const incidents = linkedIds(t.linked_incident_ids);
  const { data: rca } = useHd<RcaAnswer>(rcaBase(t.name));
  const filled = (rca?.analysis?.approved_by && rca.analysis.report_meta?.record_filled) || {};
  // owner G3: say what the AI reads (ai_assist._problem_sources: up to 5 linked incidents + the approved RCA)
  const uses = `Uses: this problem${incidents.length ? `, linked incident${incidents.length === 1 ? "" : "s"} ${incidents.slice(0, 5).map((i) => `#${i}`).join(", ")}${incidents.length > 5 ? " (the first 5)" : ""} and their notes` : " (no incidents linked yet)"}, and the RCA once it is approved.`;

  const put = async (body: Record<string, unknown>, what: string, done: string) => {
    setBusy(what); setErr(null); setNote(null);
    const r = await hdCall("put", `/helpdesk/problems/${id}`, body);
    setBusy(null);
    if (!r.ok || r.data?.ok === false) { setErr(r.error || "That change couldn't be saved. Refresh the page and try again."); return false; }
    setNote(done); onChanged(); return true;
  };
  const save = async (k: Key, label: string) => {
    const v = drafts[k] ?? "";
    if (await put({ [k]: isEmptyHtml(v) ? null : v }, k, `${label} saved.`)) setDrafts(({ [k]: _, ...rest }) => rest);
  };
  const knownError = async (v: boolean) => {
    setBusy("known"); setErr(null);
    const r = await hdCall("post", `/helpdesk/problems/${id}/known-error`, { known_error: v });
    setBusy(null);
    if (!r.ok || r.data?.ok === false) return setErr(r.error || "The known-error flag didn't change.");
    onChanged();
  };
  // AI text lands in the field's editor for review (nothing saved until Save); impact/urgency save on Apply.
  const aiText = (k: Key) => (v: string) => setDrafts((d) => ({ ...d, [k]: toEditorHtml(String(v ?? ""), "markdown") }));
  const aiLevel = (k: "impact" | "urgency", label: string) => (v: string) => { put({ [k]: v || null }, k, `${label} set to ${humanize(v)}; the priority follows impact × urgency.`); };

  return (
    <Card title={`Problem #${t.name}`} icon={<Bug size={14} className="text-slate-400" />}
      sub="The cause behind recurring incidents. Record what users see, find the root cause, then the workaround and the permanent fix."
      actions={<>
        {canManage && <Btn variant={aiOpen ? "subtle" : "ghost"} icon={<Sparkles size={14} className="text-[#005B96]" />} onClick={() => { if (aiOpen) { setAi(false); if (fill) setFill(null, { replace: true }); } else setAi(true); }}
          title={uses}>Fill with AI</Btn>}
        {canManage && <Btn icon={<SlidersHorizontal size={14} />} onClick={() => setPanel(true)} title="Impact, urgency and incident links">Edit all</Btn>}
      </>}>
      <FormError msg={err} />
      {note && <p className="m-0 mb-2 text-[12px] text-emerald-700" role="status">{note}</p>}
      {aiOpen && (
        <div className="mb-3">
          <p className="m-0 mb-1.5 text-[11.5px] text-slate-500">{uses}</p>
          <AiSuggest form="problem" ticket={t.name}
            text={{ subject: t.subject, description: t.description, symptom: drafts.symptom ?? t.symptom, root_cause: t.root_cause }}
            fields={{
              symptom: [drafts.symptom ?? t.symptom ?? "", aiText("symptom")],
              workaround: [drafts.workaround ?? t.workaround ?? "", aiText("workaround")],
              impact: [t.impact || "", aiLevel("impact", "Impact")],
              urgency: [t.urgency || "", aiLevel("urgency", "Urgency")],
            }} />
        </div>
      )}
      <div className="mb-3 flex flex-wrap items-center gap-x-5 gap-y-2 rounded-lg border border-[#EEF1F5] px-3 py-2">
        <div className="flex items-center gap-2">
          {canManage ? <Toggle checked={!!t.known_error} onChange={knownError} ariaLabel="Known error" /> : null}
          <div>
            <p className="m-0 text-[12.5px] font-semibold text-[#0F172A]">{t.known_error ? "Known error" : "Not a known error yet"}</p>
            <p className="m-0 text-[11px] text-[#64748B]">Root cause understood and a workaround available.</p>
          </div>
        </div>
        <span className="text-[12px] text-[#64748B]">Impact <b className="text-[#0F172A]">{t.impact ? humanize(t.impact) : "not set"}</b></span>
        <span className="text-[12px] text-[#64748B]">Urgency <b className="text-[#0F172A]">{t.urgency ? humanize(t.urgency) : "not set"}</b></span>
      </div>
      {/* qa7 #2: minmax(0,1fr) columns + min-w-0 cells: the editor's ribbon must not widen the column */}
      <div className="grid grid-cols-1 gap-3 2xl:grid-cols-2">
        {FIELDS.map((f) => (
          <Field key={f.key} label={f.label} value={t[f.key]} empty={f.empty} placeholder={f.placeholder} canEdit={canManage}
            draft={drafts[f.key] ?? null} busy={busy === f.key} fromRca={!!t[f.key] && filled[f.key] === t[f.key]}
            onEdit={() => setDrafts((d) => ({ ...d, [f.key]: t[f.key] || "" }))}
            onDraft={(v) => setDrafts((d) => ({ ...d, [f.key]: v }))}
            onSave={() => save(f.key, f.label)}
            onCancel={() => setDrafts(({ [f.key]: _, ...rest }) => rest)} />
        ))}
      </div>
      <div className="mt-3">
        <Label>Linked incidents ({incidents.length})</Label>
        {incidents.length === 0 ? (
          <p className="m-0 text-[12px] text-slate-400">No incidents linked yet.{canManage ? " Use Edit all to link the incidents this problem causes." : ""}</p>
        ) : (
          <div className="flex flex-wrap gap-1.5">
            {incidents.map((i) => (
              <Link key={i} href={`/helpdesk/tickets/${i}`} title={`Open incident #${i}`}
                className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[11px] text-[var(--color-base)] hover:underline">#{i}</Link>
            ))}
          </div>
        )}
      </div>
      {/* link/unlink save immediately inside the panel, so refresh on any close */}
      {panel && <ProblemPanel problem={t} onClose={() => { setPanel(false); onChanged(); }} onChanged={() => { setPanel(false); onChanged(); }} />}
    </Card>
  );
}
