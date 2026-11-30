"use client";

// Governance → KPI targets: the service-desk KPIs (name, definition, target,
// review cadence) per ITSM process. GET/PUT/DELETE /helpdesk/admin/governance/kpis.
// PUT upserts on (process, KPI name), so editing a row never duplicates it.
import { useState } from "react";
import Link from "next/link";
import { Gauge, Pencil, Plus, Trash2 } from "lucide-react";
import { ErrorBanner, Loading, RefreshBtn, Table, useHd } from "../../_ui";
import { Btn, Field, FormError, Input, Modal, Section, Select, hdCall, useConfirmDelete } from "../../_admin";
import { HowThisWorks } from "../../_how";
import { AiSuggest } from "../../_ai_assist";
import { RichEditor } from "@/components/editor/RichEditor";
import { RichView } from "@/components/editor/RichView";

const G = "/helpdesk/admin/governance/kpis";
const PROCESSES: [string, string][] = [
  ["incident", "Incident"], ["service_request", "Service request"], ["problem", "Problem"],
  ["change", "Change"], ["general", "General"],
];
const procLabel = (p: string) => PROCESSES.find(([k]) => k === p)?.[1] || p;

type Kpi = { id: number; process: string; kpi: string; definition?: string | null; target?: string | null; frequency?: string | null; sort_order?: number | null };

function KpiModal({ row, onClose, onSaved }: { row: Kpi | null; onClose: () => void; onSaved: () => void }) {
  const [process, setProcess] = useState(row?.process || "incident");
  const [kpi, setKpi] = useState(row?.kpi || "");
  const [definition, setDefinition] = useState(row?.definition || "");
  const [target, setTarget] = useState(row?.target || "");
  const [frequency, setFrequency] = useState(row?.frequency || "");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const save = async () => {
    setBusy(true); setErr(null);
    const r = await hdCall("put", G, {
      process, kpi: kpi.trim(), definition: definition.trim() || null,
      target: target.trim() || null, frequency: frequency.trim() || null, sort_order: row?.sort_order ?? null,
    });
    setBusy(false);
    if (r.ok) onSaved(); else setErr(r.error || "Save failed.");
  };
  return (
    <Modal open onClose={() => !busy && onClose()} title={row ? "Edit KPI target" : "New KPI target"}
      subtitle={row ? "Process and KPI name identify the row, so they are fixed once created." : undefined}
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn>
        <Btn variant="primary" busy={busy} disabled={!kpi.trim()} onClick={save}>{row ? "Save changes" : "Add KPI"}</Btn></>}>
      <FormError msg={err} />
      <div className="flex flex-col gap-3.5">
        <div className="grid grid-cols-2 gap-3.5">
          <Field label="Process" required>
            <Select value={process} onChange={(e) => setProcess(e.target.value)} disabled={!!row}>
              {PROCESSES.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
            </Select>
          </Field>
          <Field label="KPI" required>
            <Input value={kpi} maxLength={200} onChange={(e) => setKpi(e.target.value)} disabled={!!row} placeholder="e.g. Mean time to resolve" autoFocus={!row} />
          </Field>
        </div>
        <Field label="Target" hint="The goal as your team states it, e.g. “P1 < 4h” or “≥ 95% within SLA”.">
          <Input value={target} maxLength={120} onChange={(e) => setTarget(e.target.value)} placeholder="e.g. P1 < 4h" />
        </Field>
        <Field label="Review frequency"><Input value={frequency} maxLength={60} onChange={(e) => setFrequency(e.target.value)} placeholder="e.g. Monthly" /></Field>
        <Field label="Definition" hint="How it is measured, so everyone reads the number the same way.">
          <RichEditor value={definition} onChange={setDefinition} minHeight={110} />
        </Field>
        <AiSuggest form="kpi" text={{ kpi }} context={{ process }} fields={{ definition: [definition, setDefinition], target: [target, setTarget], frequency: [frequency, setFrequency] }} />
      </div>
    </Modal>
  );
}

export function KpisTab() {
  const hd = useHd<{ kpis: Kpi[] }>(G);
  const [edit, setEdit] = useState<{ row: Kpi | null } | null>(null);
  const del = useConfirmDelete();
  const rows = hd.data?.kpis || [];
  const add = <Btn variant="primary" icon={<Plus size={14} />} onClick={() => setEdit({ row: null })}>New KPI</Btn>;
  return (
    <Section title="KPI targets" description="The service-desk KPIs you report on, with the target and review cadence for each process."
      action={<div className="flex items-center gap-2"><RefreshBtn onClick={hd.reload} loading={hd.loading} />{add}</div>}>
      <HowThisWorks id="governance-kpis">
        List each KPI you review (for example “Mean time to resolve” for incidents) with its target and how often it
        is reviewed. This is your reference list: compare it with the live numbers on the{" "}
        <Link href="/helpdesk/dashboard" className="font-medium text-[#005B96] hover:underline">Help Desk dashboard</Link>{" "}
        (first response, resolution time, SLA compliance). Targets are free text and are not checked automatically.
        A workbook import fills this list too; edits here win until the next import.
      </HowThisWorks>
      {hd.error && <ErrorBanner msg={hd.error} />}
      {hd.loading && !hd.data ? <Loading what="KPI targets" /> : rows.length === 0 ? (
        <div className="rounded-xl border border-dashed border-slate-300 bg-white py-12 text-center">
          <Gauge size={24} className="mx-auto mb-2 text-[#005B96]" />
          <p className="font-medium text-slate-700">No KPI targets yet. Add your first.</p>
          <p className="mx-auto mb-4 mt-1 max-w-sm text-sm text-slate-400">Start with the ones you already report, such as first response time or resolution within SLA.</p>
          <div className="flex justify-center">{add}</div>
        </div>
      ) : (
        <Table head={["Process", "KPI", "Target", "Frequency", "Definition", ""]}>
          {rows.map((k) => (
            <tr key={k.id} className="hover:bg-slate-50/60">
              <td className="px-4 py-2.5 text-slate-600">{procLabel(k.process)}</td>
              <td className="px-4 py-2.5 font-medium text-[var(--color-text)]">{k.kpi}</td>
              <td className="px-4 py-2.5 text-slate-700">{k.target || <span className="text-slate-300">—</span>}</td>
              <td className="px-4 py-2.5 text-slate-500">{k.frequency || <span className="text-slate-300">—</span>}</td>
              <td className="max-w-md whitespace-pre-wrap px-4 py-2.5 text-[12.5px] text-slate-500">{k.definition ? <RichView value={k.definition} /> : <span className="text-slate-300">—</span>}</td>
              <td className="px-4 py-2.5">
                <div className="flex justify-end gap-1">
                  <button type="button" title="Edit" aria-label={`Edit ${k.kpi}`} onClick={() => setEdit({ row: k })}
                    className="grid h-7 w-7 place-items-center rounded-lg text-slate-400 hover:bg-slate-100 hover:text-slate-700"><Pencil size={14} /></button>
                  <button type="button" title="Delete" aria-label={`Delete ${k.kpi}`} disabled={del.pending === String(k.id)}
                    onClick={() => del.run(String(k.id), k.kpi, () => hdCall("delete", `${G}/${k.id}`), hd.reload)}
                    className="grid h-7 w-7 place-items-center rounded-lg text-rose-500 hover:bg-rose-50 disabled:opacity-50"><Trash2 size={14} /></button>
                </div>
              </td>
            </tr>
          ))}
        </Table>
      )}
      {edit && <KpiModal row={edit.row} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); hd.reload(); }} />}
    </Section>
  );
}
