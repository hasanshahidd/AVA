"use client";

/**
 * Settings → Templates. Each template carries the values the New ticket form fills in
 * when an agent picks it (GET /helpdesk/request-templates serves them). The pickers
 * read the same sources as the New ticket form: departments, the service catalogue,
 * and the AVA Administration teams.
 */
import { useMemo, useState } from "react";
import { FileText } from "lucide-react";
import { ComboBoxInput } from "@/components/ui/ComboBoxInput";
import { Chip, Empty, ErrorBanner, Loading, Table, useHd } from "../_ui";
import {
  Modal, Field, Input, Textarea, Select, Toggle, Btn, NewBtn, FormError, Section, hdCall, useConfirmDelete,
} from "../_admin";
import { HowThisWorks } from "../_how";
import { RichEditor } from "@/components/editor/RichEditor";
import { AiSuggest } from "../_ai_assist";
import { RowActions } from "./_sections";

const PROCESSES = [
  { value: "service_request", label: "Service Request" },
  { value: "incident", label: "Incident" },
  { value: "problem", label: "Problem" },
  { value: "change", label: "Change" },
];
const LEVELS = ["low", "medium", "high"].map((l) => ({ value: l, label: l[0].toUpperCase() + l.slice(1) }));
const processLabel = (v?: string | null) => PROCESSES.find((p) => p.value === v)?.label || "Incident";

export function TemplatesSection() {
  const { data, loading, error, reload } = useHd<{ ticket_templates: any[] }>("/helpdesk/ticket-templates");
  const [edit, setEdit] = useState<any | null>(null);
  const [open, setOpen] = useState(false);
  const del = useConfirmDelete();
  const rows = data?.ticket_templates || [];
  const startNew = () => { setEdit(null); setOpen(true); };

  return (
    <Section title="Ticket templates" description="Ready-made requests that fill in the New ticket form in one click."
      action={<NewBtn label="New template" onClick={startNew} />}>
      <HowThisWorks id="settings-templates">
        A template is a ready-made request, such as &quot;Request a new laptop&quot;. When an agent raises a Service
        Request on the New ticket form, every enabled template is listed under Common requests. Picking one fills in the
        values set here: process, department, subject, description, category and subcategory, impact, urgency and
        team. Any value the template sets replaces what is in the form; a value you leave blank here leaves the agent&apos;s
        own entry alone. Agents can still change anything before saving. Set the process and subject first, then the
        department or team (who gets the ticket) and impact/urgency (its priority). Turn a template off to hide it from the form
        without deleting it. To collect extra information on every ticket, add it under Custom fields instead.
      </HowThisWorks>
      {error && <ErrorBanner msg={error} />}
      {loading ? <Loading what="templates" />
        : rows.length === 0 ? (
          <div className="flex flex-col items-center gap-3">
            <Empty icon={FileText} title="Add your first template"
              hint="Pick the requests your team gets most often, like a password reset or a new laptop, so agents raise them in one click." />
            <Btn variant="primary" onClick={startNew}>New template</Btn>
          </div>
        ) : (
          <Table head={["Template", "Process", "Fills in", "On form", ""]}>
            {rows.map((t) => (
              <tr key={t.name} className="hover:bg-[#F9FAFC]">
                <td className="px-4 py-2.5">
                  <div className="font-medium text-[#0F172A]">{t.template_name}</div>
                  {t.default_subject && t.default_subject !== t.template_name && (
                    <div className="text-[12px] text-[#64748B]">{t.default_subject}</div>
                  )}
                </td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{processLabel(t.process)}</td>
                <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{summary(t) || "Subject only"}</td>
                <td className="px-4 py-2.5"><Chip value={t.enabled ? "Enabled" : "Off"} /></td>
                <td className="px-4 py-2.5">
                  <RowActions onEdit={() => { setEdit(t); setOpen(true); }} deleting={del.pending === t.name}
                    deleteDisabled={t.template_name === "Default"} title={t.template_name === "Default" ? "The Default template can't be deleted" : undefined}
                    onDelete={() => del.run(t.name, t.template_name, () => hdCall("delete", `/helpdesk/ticket-templates/${t.name}`), reload)} />
                </td>
              </tr>
            ))}
          </Table>
        )}
      {open && <TemplateForm row={edit} onClose={() => setOpen(false)} onSaved={() => { setOpen(false); reload(); }} />}
    </Section>
  );
}

// One short line of what a template fills in, for the list.
function summary(t: any): string {
  return [
    t.department,
    [t.default_category, t.default_subcategory].filter(Boolean).join(" › "),
    t.default_impact && `impact ${t.default_impact}`,
    t.default_urgency && `urgency ${t.default_urgency}`,
    t.default_team && `team ${t.default_team}`,
  ].filter(Boolean).join(" · ");
}

function TemplateForm({ row, onClose, onSaved }: { row: any | null; onClose: () => void; onSaved: () => void }) {
  const depts = useHd<{ departments: { id: number; name: string; enabled?: boolean }[] }>("/helpdesk/departments");
  const sc = useHd<any>("/helpdesk/service-catalog");
  const teamsRes = useHd<{ teams: { id: number; name: string; team_name?: string | null; disabled?: boolean }[] }>("/helpdesk/teams");

  const [f, setF] = useState(() => ({
    template_name: row?.template_name || "",
    enabled: row ? row.enabled !== false : true,
    process: row?.process || "service_request",
    department_id: row?.department_id ? String(row.department_id) : "",
    default_subject: row?.default_subject || "",
    default_description: row?.default_description || "",
    default_category: row?.default_category || "",
    default_subcategory: row?.default_subcategory || "",
    default_impact: row?.default_impact || "",
    default_urgency: row?.default_urgency || "",
    default_team_id: row?.default_team_id ? String(row.default_team_id) : "",
    icon: row?.icon || "",
    about: row?.about || "",
  }));
  const set = (k: keyof typeof f) => (v: any) => setF((p) => ({ ...p, [k]: v }));
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  // Same shape handling as the New ticket form: {category: [subcategories]} (or {catalog: …}).
  const catalog: Record<string, string[]> = useMemo(() => {
    const raw = sc.data;
    const map = raw?.catalog && typeof raw.catalog === "object" ? raw.catalog : raw || {};
    return Object.fromEntries(Object.entries(map).filter(([, v]) => Array.isArray(v))) as Record<string, string[]>;
  }, [sc.data]);
  const subs = f.default_category ? catalog[f.default_category] || [] : [];
  const deptOpts = (depts.data?.departments || [])
    .filter((d) => d.enabled !== false || String(d.id) === f.department_id)
    .map((d) => ({ value: String(d.id), label: d.name }));
  const teamOpts = (teamsRes.data?.teams || [])
    .filter((t) => !t.disabled || String(t.id) === f.default_team_id)
    .map((t) => ({ value: String(t.id), label: t.team_name || t.name }));

  const save = async () => {
    if (!f.template_name.trim()) { setErr("Template name is required."); return; }
    setBusy(true); setErr(null);
    const txt = (v: string) => v.trim() || null;
    const body = {
      template_name: f.template_name.trim(),
      enabled: f.enabled,
      process: f.process,
      department_id: f.department_id ? Number(f.department_id) : null,
      default_subject: txt(f.default_subject),
      default_description: txt(f.default_description),
      default_category: txt(f.default_category),
      default_subcategory: txt(f.default_subcategory),
      default_impact: f.default_impact || null,
      default_urgency: f.default_urgency || null,
      default_team_id: f.default_team_id ? Number(f.default_team_id) : null,
      icon: txt(f.icon),
      about: txt(f.about),
    };
    const r = row ? await hdCall("put", `/helpdesk/ticket-templates/${row.name}`, body) : await hdCall("post", "/helpdesk/ticket-templates", body);
    setBusy(false);
    r.ok ? onSaved() : setErr(r.error || "Save failed.");
  };

  return (
    <Modal open wide onClose={() => !busy && onClose()} title={row ? "Edit template" : "New template"}
      subtitle="Leave a value blank to let the agent fill it in."
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" onClick={save} busy={busy}>Save</Btn></>}>
      <FormError msg={err} />
      <div className="flex flex-col gap-3.5">
        <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2">
          <Field label="Template name" required hint="How it is listed under Common requests.">
            <Input value={f.template_name} onChange={(e) => set("template_name")(e.target.value)} maxLength={140} autoFocus />
          </Field>
          <Field label="Process" hint="Picking the template switches the form to this process.">
            <Select value={f.process} onChange={(e) => set("process")(e.target.value)}>
              {PROCESSES.map((p) => <option key={p.value} value={p.value}>{p.label}</option>)}
            </Select>
          </Field>
          <Field label="Department" hint="Groups the template on the form and routes the ticket.">
            <ComboBoxInput ariaLabel="Department" value={f.department_id} onChange={set("department_id")} options={deptOpts}
              placeholder={deptOpts.length ? "Any department" : "No departments yet"} allowCustom={false} displayLabelInsteadOfValue />
          </Field>
          <Field label="Subject" hint="Blank uses the template name.">
            <Input value={f.default_subject} onChange={(e) => set("default_subject")(e.target.value)} maxLength={255} placeholder={f.template_name} />
          </Field>
        </div>
        <AiSuggest form="request_template" text={{ template_name: f.template_name, default_description: f.default_description }} deps={[f.process]} obj={f} keys={["process", "department_id", "default_subject", "default_description", "default_category", "default_subcategory", "default_impact", "default_urgency", "default_team_id", "icon"]} patch={(p) => setF((x) => ({ ...x, ...p }))} />
        <Field label="Description" hint="Fills the ticket's description, formatting included.">
          <RichEditor value={f.default_description || ""} onChange={set("default_description")} minHeight={110}
            placeholder="The starting text, e.g. the details the requester should add." />
        </Field>
        <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2">
          <Field label="Category" hint="From the service catalogue; incidents, problems and changes match it by name.">
            <ComboBoxInput ariaLabel="Category" value={f.default_category}
              onChange={(v) => setF((p) => ({ ...p, default_category: v, default_subcategory: "" }))}
              options={Object.keys(catalog).map((c) => ({ value: c, label: c }))}
              placeholder={Object.keys(catalog).length ? "— None —" : "No catalogue configured"} allowCustom={false} />
          </Field>
          <Field label="Subcategory">
            <ComboBoxInput ariaLabel="Subcategory" value={f.default_subcategory} onChange={set("default_subcategory")}
              options={subs.map((s) => ({ value: s, label: s }))}
              placeholder={f.default_category ? "— None —" : "Pick a category first"} allowCustom={false} disabled={!subs.length} />
          </Field>
          <Field label="Impact">
            <ComboBoxInput ariaLabel="Impact" value={f.default_impact} onChange={set("default_impact")} options={LEVELS}
              placeholder="— None —" allowCustom={false} displayLabelInsteadOfValue />
          </Field>
          <Field label="Urgency">
            <ComboBoxInput ariaLabel="Urgency" value={f.default_urgency} onChange={set("default_urgency")} options={LEVELS}
              placeholder="— None —" allowCustom={false} displayLabelInsteadOfValue />
          </Field>
          <Field label="Team" hint="Overrides the department's default team.">
            <ComboBoxInput ariaLabel="Team" value={f.default_team_id} onChange={set("default_team_id")} options={teamOpts}
              placeholder={teamOpts.length ? "— Department default —" : "No teams configured"} allowCustom={false}
              disabled={!teamOpts.length} displayLabelInsteadOfValue />
          </Field>
          <Field label="Icon" hint="Optional icon name for the card, e.g. laptop, key, wifi, printer.">
            <Input value={f.icon} onChange={(e) => set("icon")(e.target.value.replace(/[^A-Za-z0-9-]/g, ""))} maxLength={40} />
          </Field>
        </div>
        <Field label="About" hint="A note for admins; it isn't shown on the ticket form.">
          <Textarea value={f.about} onChange={(e) => set("about")(e.target.value)} maxLength={5000} />
        </Field>
        <Toggle checked={f.enabled} onChange={set("enabled")} label="Offer this template on the New ticket form" />
      </div>
    </Modal>
  );
}
