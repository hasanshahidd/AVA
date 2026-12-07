"use client";

// Settings → Custom fields (wave-e): typed ticket fields shown on the new-ticket form
// and the ticket detail. Backend: /helpdesk/custom-fields (custom_fields.py). Required
// fields are enforced when an agent creates a ticket (not on portal/email intake).
import { useState } from "react";
import { Pencil, SlidersHorizontal, Trash2 } from "lucide-react";
import { Chip, Empty, ErrorBanner, Loading, Table, useHd } from "../_ui";
import { Btn, Field, FormError, Input, Modal, NewBtn, Section, Select, Textarea, Toggle, hdCall, useConfirmDelete } from "../_admin";
import type { CustomFieldDef } from "../_customfields";
import { HowThisWorks } from "../_how";

const R = "/helpdesk/custom-fields";
const TYPES: [CustomFieldDef["field_type"], string][] = [
  ["text", "Text"], ["number", "Number"], ["select", "Dropdown"], ["date", "Date"], ["checkbox", "Checkbox"],
  ["yesno", "Yes or no"], ["aitool", "AI tools"],
];
const PROCESSES: [string, string][] = [
  ["incident", "Incident"], ["service_request", "Service request"], ["problem", "Problem"], ["change", "Change"], ["question", "Question"],
];
type Def = CustomFieldDef & { sort_order: number; enabled: boolean };
const BLANK: Def = { id: 0, label: "", field_type: "text", options: [], required: false, process: null, sort_order: 0, enabled: true };

export function CustomFieldsSection() {
  const { data, loading, error, reload } = useHd<{ fields: Def[] }>(R);
  const [edit, setEdit] = useState<Def | null>(null);
  const del = useConfirmDelete();
  const rows = data?.fields || [];
  return (
    <Section title="Custom fields" description="Extra typed fields agents fill in on tickets. Required ones must be filled when an agent raises a ticket."
      action={<NewBtn label="New field" onClick={() => setEdit({ ...BLANK, sort_order: (rows.length + 1) * 10 })} />}>
      <HowThisWorks id="settings-custom-fields">
        Each enabled field appears on the agent New ticket form and in the Custom fields card on the ticket, for every
        ticket or only the process you choose under Applies to. A required field must be filled before an agent can
        raise the ticket and can&apos;t be cleared later; tickets from the portal and email don&apos;t ask for these
        fields. The value is checked against the field&apos;s type and, for a dropdown, its options. Disable a field to
        stop asking for it; deleting it hides any values already stored.
      </HowThisWorks>
      {error && <ErrorBanner msg={error} />}
      {loading ? <Loading what="custom fields" />
        : rows.length === 0 ? <Empty icon={SlidersHorizontal} title="No custom fields yet" hint="Add your first field with New field, for example an asset tag or a cost centre dropdown." />
        : (
          <Table head={["Order", "Label", "Type", "Applies to", "Required", "Status", ""]}>
            {rows.map((f) => (
              <tr key={f.id} className="hover:bg-[#F9FAFC]">
                <td className="px-4 py-2.5 text-[12.5px] text-[#64748B]">{f.sort_order}</td>
                <td className="px-4 py-2.5 font-medium">{f.label}</td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">
                  {TYPES.find((t) => t[0] === f.field_type)?.[1]}{f.field_type === "select" ? ` (${f.options.length})` : ""}
                </td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">
                  {PROCESSES.find((p) => p[0] === f.process)?.[1] || "All tickets"}{f.category_key ? ` (category ${f.category_key})` : ""}
                </td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{f.required ? "Yes" : "No"}</td>
                <td className="px-4 py-2.5"><Chip value={f.enabled ? "Enabled" : "Disabled"} map={{ enabled: "bg-emerald-50 text-emerald-700", disabled: "bg-slate-100 text-slate-500" }} /></td>
                <td className="px-4 py-2.5">
                  <div className="flex justify-end gap-1">
                    <button aria-label={`Edit ${f.label}`} onClick={() => setEdit(f)} className="grid h-7 w-7 place-items-center rounded-lg text-[#64748B] hover:bg-[#F6F7FB]"><Pencil size={14} /></button>
                    <button aria-label={`Delete ${f.label}`} disabled={del.pending === String(f.id)}
                      onClick={() => del.run(String(f.id), f.label, () => hdCall("delete", `${R}/${f.id}`), reload)}
                      className="grid h-7 w-7 place-items-center rounded-lg text-rose-500 hover:bg-rose-50 disabled:opacity-40"><Trash2 size={14} /></button>
                  </div>
                </td>
              </tr>
            ))}
          </Table>
        )}
      {edit && <FieldEditor def={edit} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); reload(); }} />}
    </Section>
  );
}

type IncidentCategory = { id: number; key: string; name: string; parent_id: number | null; enabled: boolean };

/** F16: an incident category, by key, from Governance > Incident categories. A stored key that is no longer in the
 *  list (retired or renamed) stays selectable so saving the field doesn't drop it. */
function CategoryPicker({ value, onChange }: { value: string | null; onChange: (key: string | null) => void }) {
  const { data, loading } = useHd<{ categories: IncidentCategory[] }>("/helpdesk/admin/governance/incident-categories");
  const cats = data?.categories || [];
  const byId = new Map(cats.map((c) => [c.id, c]));
  const label = (c: IncidentCategory) => (c.parent_id && byId.get(c.parent_id) ? `${byId.get(c.parent_id)!.name} › ${c.name}` : c.name);
  const shown = cats.filter((c) => c.enabled || c.key === value).sort((a, b) => label(a).localeCompare(label(b)));
  return (
    <Select value={value || ""} onChange={(e) => onChange(e.target.value || null)}>
      <option value="">{loading ? "Loading categories…" : "Every incident"}</option>
      {value && !shown.some((c) => c.key === value) && <option value={value}>{value}</option>}
      {shown.map((c) => <option key={c.id} value={c.key}>{label(c)}{c.enabled ? "" : " (retired)"}</option>)}
    </Select>
  );
}

function FieldEditor({ def, onClose, onSaved }: { def: Def; onClose: () => void; onSaved: () => void }) {
  const [f, setF] = useState<Def>(def);
  const [opts, setOpts] = useState((def.options || []).join("\n"));
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const set = (p: Partial<Def>) => setF((x) => ({ ...x, ...p }));

  const save = async () => {
    if (!f.label.trim()) { setErr("Label is required."); return; }
    const options = f.field_type === "select" ? opts.split("\n").map((o) => o.trim()).filter(Boolean) : [];
    if (f.field_type === "select" && !options.length) { setErr("Add at least one option."); return; }
    setBusy(true); setErr(null);
    const body = { label: f.label.trim(), field_type: f.field_type, options, required: f.required, process: f.process, sort_order: Number(f.sort_order) || 0, enabled: f.enabled,
      category_key: f.process === "incident" ? f.category_key || null : null };
    const r = def.id ? await hdCall("put", `${R}/${def.id}`, body) : await hdCall("post", R, body);
    setBusy(false);
    if (r.ok) onSaved(); else setErr(r.error || "Save failed.");
  };

  return (
    <Modal open onClose={() => !busy && onClose()} title={def.id ? "Edit custom field" : "New custom field"}
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" className="!bg-[#005B96] !text-white" onClick={save} busy={busy}>Save</Btn></>}>
      <FormError msg={err} />
      <div className="flex flex-col gap-3.5">
        <Field label="Label" required><Input value={f.label} maxLength={120} autoFocus onChange={(e) => set({ label: e.target.value })} /></Field>
        <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2">
          <Field label="Type">
            <Select value={f.field_type} onChange={(e) => set({ field_type: e.target.value as Def["field_type"] })}>
              {TYPES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
            </Select>
          </Field>
          <Field label="Applies to">
            <Select value={f.process || ""} onChange={(e) => set({ process: e.target.value || null })}>
              <option value="">All tickets</option>
              {PROCESSES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
            </Select>
          </Field>
        </div>
        {f.process === "incident" && (
          <Field label="Incident category" hint="Optional: the field then shows only for incidents in that category or one under it.">
            <CategoryPicker value={f.category_key || null} onChange={(k) => set({ category_key: k })} />
          </Field>
        )}
        {f.field_type === "select" && (
          <Field label="Options" required hint="One per line.">
            <Textarea value={opts} onChange={(e) => setOpts(e.target.value)} />
          </Field>
        )}
        <Field label="Order" hint="Lower numbers show first.">
          <Input type="number" min={0} value={f.sort_order} onChange={(e) => set({ sort_order: Number(e.target.value) })} />
        </Field>
        <div className="flex flex-wrap gap-5">
          <Toggle checked={f.required} onChange={(v) => set({ required: v })} label={f.field_type === "checkbox" ? "Required (must be ticked)" : "Required"} />
          <Toggle checked={f.enabled} onChange={(v) => set({ enabled: v })} label="Enabled" />
        </div>
      </div>
    </Modal>
  );
}
