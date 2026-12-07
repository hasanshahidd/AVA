"use client";

// Typed custom ticket fields (wave-e): one control per definition type. Definitions
// come from Settings → Custom fields (GET /helpdesk/custom-fields?process=). Values
// are {field id: value}; the server validates types, options and required fields.
// Private file: not a route.
import { useEffect } from "react";
import { useHd } from "./_ui";
import { Field, Input, Select } from "./_admin";
import { AiToolPicker } from "./_aitool";

export type CustomFieldDef = {
  id: number; label: string; field_type: "text" | "number" | "select" | "date" | "checkbox" | "yesno" | "aitool";
  options: string[]; required: boolean; process: string | null;
  category_key?: string | null; // F16: an incident field shown only for this incident category (and those under it)
};
export type CfValues = Record<string, any>;

export function CustomFieldControl({ def, value, onChange }: { def: CustomFieldDef; value: any; onChange: (v: any) => void }) {
  const label = def.label;
  switch (def.field_type) {
    case "checkbox":
      return (
        <label className="inline-flex items-center gap-2 text-[13px] text-[#334155]">
          <input type="checkbox" checked={value === true} onChange={(e) => onChange(e.target.checked)} className="h-4 w-4 accent-[#005B96]" />
          {label}{def.required && <span className="text-rose-500"> *</span>}
        </label>
      );
    case "select":
      return (
        <Select aria-label={label} value={value ?? ""} onChange={(e) => onChange(e.target.value || null)}>
          <option value="">— Select —</option>
          {def.options.map((o) => <option key={o} value={o}>{o}</option>)}
        </Select>
      );
    case "number":
      return <Input aria-label={label} type="number" value={value ?? ""} onChange={(e) => onChange(e.target.value === "" ? null : Number(e.target.value))} />;
    case "date":
      return <Input aria-label={label} type="date" value={value ?? ""} onChange={(e) => onChange(e.target.value || null)} />;
    case "yesno":
      return (
        <Select aria-label={label} value={value === true ? "yes" : value === false ? "no" : ""}
          onChange={(e) => onChange(e.target.value === "" ? null : e.target.value === "yes")}>
          <option value="">— Select —</option>
          <option value="yes">Yes</option>
          <option value="no">No</option>
        </Select>
      );
    case "aitool":
      return <AiToolPicker label={label} value={value} onChange={onChange} />;
    default:
      return <Input aria-label={label} maxLength={2000} value={value ?? ""} onChange={(e) => onChange(e.target.value)} />;
  }
}

/** The new-ticket block: every enabled field for `process` (for an incident, also those of its category),
 *  nothing when none exist. */
export function CustomFieldInputs({ process, categoryId, values, onChange }: {
  process: string; categoryId?: number | null; values: CfValues; onChange: (v: CfValues) => void;
}) {
  const cat = process === "incident" && categoryId ? `&incident_category_id=${categoryId}` : "";
  const { data, stale } = useHd<{ fields: CustomFieldDef[] }>(`/helpdesk/custom-fields?process=${encodeURIComponent(process)}${cat}`);
  const defs = data?.fields || [];
  // switching process changes the field set: drop values for fields that no longer apply
  useEffect(() => {
    // r12: `data` still answers the previous process until the new list loads: pruning against it
    // wiped a restored draft's values (its process's fields aren't in the old list)
    if (!data || stale) return;
    const ids = new Set((data.fields || []).map((d) => String(d.id)));
    if (Object.keys(values).some((k) => !ids.has(k))) onChange(Object.fromEntries(Object.entries(values).filter(([k]) => ids.has(k))));
  }, [data, stale, values, onChange]);
  if (!defs.length) return null;
  return (
    <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2">
      {defs.map((d) => {
        const ctl = <CustomFieldControl def={d} value={values[String(d.id)]} onChange={(v) => onChange({ ...values, [String(d.id)]: v })} />;
        return d.field_type === "checkbox"
          ? <div key={d.id} className="self-end pb-2">{ctl}</div>
          : <Field key={d.id} label={d.label} required={d.required}>{ctl}</Field>;
      })}
    </div>
  );
}

/** Drop empty values before sending. */
export const cfPayload = (values: CfValues) =>
  Object.fromEntries(Object.entries(values).filter(([, v]) => v !== null && v !== "" && v !== undefined
    && !(Array.isArray(v) && v.length === 0)));
