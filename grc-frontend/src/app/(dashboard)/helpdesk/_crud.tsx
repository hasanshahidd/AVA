"use client";

// Small create/edit/delete helpers shared by the Canned responses, Customers and
// Contacts editors. Delete is confirmed in-page (window.confirm is blocked in
// some embedded views). Private file: not a route.
import { useEffect, useState } from "react";
import { Trash2 } from "lucide-react";
import { Btn, Field, FormError, Input, Modal, Textarea, Toggle, hdCall } from "./_admin";
import { AiSuggest } from "./_ai_assist";

// toggle: an on/off field, sent as "true" / "false" (pydantic reads both as a bool)
export type FieldSpec = { key: string; label: string; required?: boolean; textarea?: boolean; type?: string; max?: number; toggle?: boolean; hint?: string };

/** One modal for create (row = null) and edit. `save` gets the trimmed values. */
export function EditModal({ open, title, fields, row, onClose, save, onSaved, ai }: {
  open: boolean; title: string; fields: FieldSpec[]; row: Record<string, any> | null; ai?: string; // ai: AI-suggest form key
  onClose: () => void; save: (v: Record<string, string>) => ReturnType<typeof hdCall>; onSaved: () => void;
}) {
  const [v, setV] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    if (open) { setV(Object.fromEntries(fields.map((f) => [f.key, f.toggle ? String(!!row?.[f.key]) : String(row?.[f.key] ?? "")]))); setErr(null); }
  }, [open, row, fields]);
  const missing = fields.some((f) => f.required && !(v[f.key] || "").trim());
  const submit = async () => {
    setBusy(true); setErr(null);
    const r = await save(Object.fromEntries(Object.entries(v).map(([k, x]) => [k, x.trim()])));
    setBusy(false);
    if (r.ok) onSaved(); else setErr(r.error || "Save failed.");
  };
  return (
    <Modal open={open} onClose={onClose} title={title}
      footer={<><Btn onClick={onClose}>Cancel</Btn><Btn variant="primary" className="!bg-[#005B96] !text-white" busy={busy} disabled={missing} onClick={submit}>Save</Btn></>}>
      <FormError msg={err} />
      <div className="grid gap-3">
        {fields.map((f) => f.toggle ? (
          <div key={f.key}>
            <Toggle checked={v[f.key] === "true"} onChange={(b) => setV({ ...v, [f.key]: String(b) })} label={f.label} />
            {f.hint && <p className="mt-1 text-[11.5px] text-slate-500">{f.hint}</p>}
          </div>
        ) : (
          <Field key={f.key} label={f.label} required={f.required}>
            {f.textarea
              ? <Textarea value={v[f.key] || ""} maxLength={f.max} onChange={(e) => setV({ ...v, [f.key]: e.target.value })} />
              : <Input type={f.type || "text"} value={v[f.key] || ""} maxLength={f.max ?? 255} onChange={(e) => setV({ ...v, [f.key]: e.target.value })} />}
          </Field>
        ))}
        {ai && <AiSuggest form={ai} text={v} obj={v} patch={(p) => setV((x) => ({ ...x, ...p }))} />}
      </div>
    </Modal>
  );
}

/** Trash icon → inline "Delete? Yes / No". Shows the server error in place. */
export function ConfirmDelete({ label, run, onDone }: { label: string; run: () => ReturnType<typeof hdCall>; onDone: () => void }) {
  const [ask, setAsk] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  if (!ask) {
    return (
      <button onClick={() => { setAsk(true); setErr(null); }} aria-label={`Delete ${label}`} className="text-slate-300 hover:text-rose-500">
        <Trash2 size={15} />
      </button>
    );
  }
  return (
    <span className="inline-flex items-center gap-2 text-[12px]">
      {err ? <span className="text-rose-600">{err}</span> : <span className="text-slate-500">Delete?</span>}
      <button disabled={busy} className="font-semibold text-rose-600 disabled:opacity-50" onClick={async () => {
        setBusy(true);
        const r = await run();
        setBusy(false);
        if (r.ok) { setAsk(false); onDone(); } else setErr(r.error || "Delete failed.");
      }}>Yes</button>
      <button className="text-slate-400" onClick={() => setAsk(false)}>No</button>
    </span>
  );
}
