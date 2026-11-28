"use client";

/**
 * ITSM process SLA targets (grc_hd_sla_target, /helpdesk/admin/governance/sla-targets).
 * These drive the clock for any ticket that no SLA policy above matches (per process +
 * priority, 24x7 minutes). Moved here from Governance so every SLA lives on one screen;
 * Governance now shows a read-only summary that links back.
 */
import { useMemo, useState } from "react";
import { Pencil, Timer, Trash2 } from "lucide-react";
import { Empty, ErrorBanner, Loading, Table, useHd } from "../_ui";
import { AiSuggest } from "../_ai_assist";
import {
  Btn, Field, FormError, Input, Modal, NewBtn, Section, Select, Textarea, hdCall, useConfirmDelete,
} from "../_admin";

const G = "/helpdesk/admin/governance/sla-targets";
export const SLA_PROCESSES: [string, string][] = [
  ["incident", "Incident"], ["problem", "Problem"], ["change", "Change"], ["service_request", "Service request"],
];
export const procLabel = (p?: string | null) => SLA_PROCESSES.find((x) => x[0] === p)?.[1] || p || "—";
export function fmtMin(m?: number | null): string {
  if (m === null || m === undefined) return "—";
  if (m < 60) return `${m}m`;
  if (m < 1440) { const h = Math.floor(m / 60); const r = m % 60; return r ? `${h}h ${r}m` : `${h}h`; }
  const d = Math.floor(m / 1440); const h = Math.floor((m % 1440) / 60);
  return h ? `${d}d ${h}h` : `${d}d`;
}
const numOrNull = (s: string) => (s.trim() && Number.isFinite(Number(s)) ? Number(s) : null);

export function SlaTargetsSection() {
  const { data, loading, error, reload } = useHd<{ targets: any[] }>(G);
  const [edit, setEdit] = useState<{ target: any | null } | null>(null);
  const del = useConfirmDelete();
  const groups = useMemo(() => {
    const m = new Map<string, any[]>();
    (data?.targets || []).forEach((t) => m.set(t.process, [...(m.get(t.process) || []), t]));
    return Array.from(m.entries());
  }, [data]);

  return (
    <Section title="Process targets (ITSM)" description="Used when no SLA policy above matches a ticket: response and resolution minutes per process and priority, around the clock."
      action={<NewBtn label="New target" onClick={() => setEdit({ target: null })} />}>
      {error && <ErrorBanner msg={error} />}
      {loading ? <Loading what="process targets" />
        : groups.length === 0 ? <Empty icon={Timer} title="No process targets" hint="Add one to give tickets without a policy a deadline." />
        : (
          <div className="space-y-4">
            {groups.map(([p, list]) => (
              <div key={p}>
                <h3 className="mb-2 text-[12.5px] font-semibold text-[#334155]">{procLabel(p)}</h3>
                <Table head={["Priority", "Code", "Service window", "Response", "Resolution", "Notes", ""]}>
                  {list.map((t) => (
                    <tr key={t.id} className="hover:bg-[#F9FAFC]">
                      <td className="px-4 py-2.5 font-medium text-[#0F172A]">{t.priority_label}</td>
                      <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{t.priority_code || "—"}</td>
                      <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{t.service_window || "—"}</td>
                      <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{fmtMin(t.response_minutes)}</td>
                      <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{fmtMin(t.resolution_minutes)}</td>
                      <td className="max-w-[240px] truncate px-4 py-2.5 text-[12.5px] text-[#64748B]" title={t.notes || ""}>{t.notes || "—"}</td>
                      <td className="px-4 py-2.5">
                        <div className="flex justify-end gap-1">
                          <button aria-label="Edit target" onClick={() => setEdit({ target: t })} className="grid h-7 w-7 place-items-center rounded-lg text-[#64748B] hover:bg-[#F6F7FB]"><Pencil size={14} /></button>
                          <button aria-label="Delete target" disabled={del.pending === String(t.id)}
                            onClick={() => del.run(String(t.id), `${procLabel(t.process)} ${t.priority_label}`, () => hdCall("delete", `${G}/${t.id}`), reload)}
                            className="grid h-7 w-7 place-items-center rounded-lg text-rose-500 hover:bg-rose-50 disabled:opacity-40"><Trash2 size={14} /></button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </Table>
              </div>
            ))}
          </div>
        )}
      {edit && <TargetModal target={edit.target} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); reload(); }} />}
    </Section>
  );
}

function TargetModal({ target, onClose, onSaved }: { target: any | null; onClose: () => void; onSaved: () => void }) {
  const [f, setF] = useState({
    process: target?.process || "incident",
    priority_label: target?.priority_label || "",
    priority_code: target?.priority_code || "",
    service_window: target?.service_window || "",
    response_minutes: target?.response_minutes != null ? String(target.response_minutes) : "",
    resolution_minutes: target?.resolution_minutes != null ? String(target.resolution_minutes) : "",
    notes: target?.notes || "",
  });
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const set = (k: keyof typeof f, v: string) => setF((x) => ({ ...x, [k]: v }));

  const save = async () => {
    if (!f.priority_label.trim()) return setErr("Priority label is required.");
    setBusy(true); setErr(null);
    const body = {
      process: f.process, priority_label: f.priority_label.trim(),
      priority_code: f.priority_code.trim() || null, service_window: f.service_window.trim() || null,
      response_minutes: numOrNull(f.response_minutes), resolution_minutes: numOrNull(f.resolution_minutes),
      notes: f.notes.trim() || null,
    };
    const r = target ? await hdCall("patch", `${G}/${target.id}`, body) : await hdCall("post", G, body);
    setBusy(false);
    r.ok ? onSaved() : setErr(r.error || "Save failed.");
  };

  return (
    <Modal open onClose={() => !busy && onClose()} title={target ? "Edit process target" : "New process target"}
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" busy={busy} onClick={save}>{target ? "Save changes" : "Create target"}</Btn></>}>
      <FormError msg={err} />
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Process" required>
          <Select value={f.process} onChange={(e) => set("process", e.target.value)}>
            {SLA_PROCESSES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </Select>
        </Field>
        <Field label="Priority label" required><Input value={f.priority_label} onChange={(e) => set("priority_label", e.target.value)} placeholder="e.g. P1 - Critical" /></Field>
        <Field label="Priority code"><Input value={f.priority_code} onChange={(e) => set("priority_code", e.target.value)} placeholder="e.g. P1" /></Field>
        <Field label="Service window"><Input value={f.service_window} onChange={(e) => set("service_window", e.target.value)} placeholder="e.g. 24x7" /></Field>
        <Field label="Response (minutes)"><Input type="number" min={0} value={f.response_minutes} onChange={(e) => set("response_minutes", e.target.value)} /></Field>
        <Field label="Resolution (minutes)"><Input type="number" min={0} value={f.resolution_minutes} onChange={(e) => set("resolution_minutes", e.target.value)} /></Field>
      </div>
      <div className="mt-3"><Field label="Notes"><Textarea value={f.notes} onChange={(e) => set("notes", e.target.value)} /></Field></div>
      <div className="mt-3"><AiSuggest form="sla_target" text={{ priority_label: f.priority_label, notes: f.notes }} obj={f} keys={["process", "priority_code", "service_window", "response_minutes", "resolution_minutes"]} patch={(p) => setF((x) => ({ ...x, ...p }))} /></div>
    </Modal>
  );
}
