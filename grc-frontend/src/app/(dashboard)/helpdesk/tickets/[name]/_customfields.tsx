"use client";

// Custom fields card (wave-e) for the ticket detail rail. Shows the fields that apply
// to this ticket's process with their values; Edit switches to typed controls and
// Save PUTs /helpdesk/tickets/{id}/custom-fields (server validates types/options and
// won't let a required field be cleared). Renders nothing when no fields are defined.
import { useState } from "react";
import { Btn, hdCall } from "../../_admin";
import { CustomFieldControl, type CfValues, type CustomFieldDef } from "../../_customfields";
import { AiToolNames } from "../../_aitool";

const show = (d: CustomFieldDef, v: any) =>
  v === undefined || v === null || v === "" ? null
    : typeof v === "boolean" ? (v ? "Yes" : "No")
      : d.field_type === "aitool" && Array.isArray(v) ? <AiToolNames keys={v} /> : String(v);

export function TicketCustomFields({ name, block, onChanged }: {
  name: string; block?: { fields: CustomFieldDef[]; values: CfValues } | null; onChanged: () => void;
}) {
  const [draft, setDraft] = useState<CfValues | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const fields = block?.fields || [];
  if (!fields.length) return null;
  const values = block?.values || {};

  const save = async () => {
    if (!draft) return;
    // only what changed (null clears); an untouched, never-filled required field doesn't block the save
    const sent = Object.fromEntries(fields.map((d) => String(d.id))
      .filter((k) => (draft[k] ?? null) !== (values[k] ?? null)).map((k) => [k, draft[k] ?? null]));
    if (!Object.keys(sent).length) { setDraft(null); return; }
    setBusy(true); setErr(null);
    const r = await hdCall("put", `/helpdesk/tickets/${encodeURIComponent(name)}/custom-fields`, { values: sent });
    setBusy(false);
    if (r.ok) { setDraft(null); onChanged(); } else setErr(r.error || "Couldn't save the fields.");
  };

  return (
    <div className="space-y-2 rounded-xl border border-slate-200 bg-white p-3">
      <div className="flex items-center justify-between">
        <span className="text-xs font-semibold uppercase tracking-wide text-slate-400">Custom fields</span>
        {!draft && <button onClick={() => { setDraft({ ...values }); setErr(null); }} className="text-[12px] font-medium text-[var(--color-base)] hover:underline">Edit</button>}
      </div>
      {fields.map((d) => (
        <div key={d.id}>
          {(!draft || d.field_type !== "checkbox") && (
            <div className="mb-0.5 text-[11px] font-medium text-slate-400">{d.label}{d.required && <span className="text-rose-500"> *</span>}</div>
          )}
          {draft
            ? <CustomFieldControl def={d} value={draft[String(d.id)]} onChange={(v) => setDraft({ ...draft, [String(d.id)]: v })} />
            : <div className="text-sm text-slate-700">{show(d, values[String(d.id)]) ?? <span className="text-slate-300">—</span>}</div>}
        </div>
      ))}
      {err && <div role="alert" className="text-[11.5px] text-rose-600">{err}</div>}
      {draft && (
        <div className="flex justify-end gap-2 pt-1">
          <Btn onClick={() => setDraft(null)} disabled={busy}>Cancel</Btn>
          <Btn variant="primary" className="!bg-[#005B96] !text-white" onClick={save} busy={busy}>Save</Btn>
        </div>
      )}
    </div>
  );
}
