"use client";

/**
 * Priority targets (grc_hd_sla_target, /helpdesk/admin/governance/sla-targets): THE place
 * response/resolution times live. Each process has exactly one row per priority
 * (P1 – Critical … P5 – Planning); the per-process SLA policies above mirror these rows, so
 * the ticket, the portal and this screen always show the same times. Change / request /
 * problem TYPE rows (Emergency, Normal, Standard) are listed separately: they are not
 * priorities. Support tiers L1/L2/L3 are explained at the bottom (escalation only).
 */
import { useMemo, useState } from "react";
import Link from "next/link";
import { ArrowRight, Pencil, Timer, Trash2 } from "lucide-react";
import { Empty, ErrorBanner, Loading, Table, useHd } from "../_ui";
import { AiSuggest } from "../_ai_assist";
import {
  Btn, Field, FormError, Input, Modal, NewBtn, Section, Select, Textarea, hdCall, useConfirmDelete,
} from "../_admin";
import { HowThisWorks } from "../_how";
import { businessHoursOf } from "./_sla_calendar";

const G = "/helpdesk/admin/governance/sla-targets";
export const SLA_PROCESSES: [string, string][] = [
  ["incident", "Incident"], ["problem", "Problem"], ["change", "Change"], ["service_request", "Service request"],
];
const TYPE_ROWS: Record<string, string> = {
  incident: "Incident types", problem: "Problem types", change: "Change types", service_request: "Request types",
};
const WINDOWS: [string, string][] = [["24x7", "24×7 (round the clock)"], ["business hours", "Business hours (the policy's working days)"]];
export const procLabel = (p?: string | null) => SLA_PROCESSES.find((x) => x[0] === p)?.[1] || p || "Not set";
export function fmtMin(m?: number | null): string {
  if (m === null || m === undefined) return "Not tracked";
  if (m < 60) return `${m}m`;
  if (m < 1440) { const h = Math.floor(m / 60); const r = m % 60; return r ? `${h}h ${r}m` : `${h}h`; }
  const d = Math.floor(m / 1440); const h = Math.floor((m % 1440) / 60);
  return h ? `${d}d ${h}h` : `${d}d`;
}
/** A higher priority (P1 first) should never get a LONGER target than a lower one. Returns one
 *  plain sentence per inversion, so the admin sees what to fix (times are never changed here). */
export function orderWarnings(prio: any[]): string[] {
  const out: string[] = [];
  for (const [key, what] of [["response_minutes", "response"], ["resolution_minutes", "resolution"]] as const) {
    prio.forEach((hi, i) => {
      const lower = prio.slice(i + 1).find((lo) => hi[key] != null && lo[key] != null && hi[key] > lo[key]);
      if (lower) out.push(`${hi.priority_label} has a longer ${what} time (${fmtMin(hi[key])}) than ${lower.priority_label} (${fmtMin(lower[key])}).`);
    });
  }
  return out;
}
const numOrNull = (s: string) => (s.trim() && Number.isFinite(Number(s)) ? Number(s) : null);
const isAlways = (w?: string | null) => ["24x7", "24/7"].includes((w || "").trim().toLowerCase());

export function SlaTargetsSection() {
  const { data, loading, error, reload } = useHd<{ targets: any[] }>(G);
  const slas = useHd<{ slas: any[] }>("/helpdesk/sla");  // the same policy calendar Settings → SLA policies shows
  const [edit, setEdit] = useState<{ target: any | null } | null>(null);
  const del = useConfirmDelete();
  const groups = useMemo(() => {
    const m = new Map<string, any[]>();
    (data?.targets || []).forEach((t) => m.set(t.process, [...(m.get(t.process) || []), t]));
    return SLA_PROCESSES.filter(([p]) => m.has(p)).map(([p]) => [p, m.get(p) || []] as [string, any[]]);
  }, [data]);

  const rowActions = (t: any) => (
    <div className="flex justify-end gap-1">
      <button aria-label="Edit target" onClick={() => setEdit({ target: t })} className="grid h-7 w-7 place-items-center rounded-lg text-[#64748B] hover:bg-[#F6F7FB]"><Pencil size={14} /></button>
      {!t.priority_code && (
        <button aria-label="Delete target" disabled={del.pending === String(t.id)}
          onClick={() => del.run(String(t.id), `${procLabel(t.process)} ${t.priority_label}`, () => hdCall("delete", `${G}/${t.id}`), reload)}
          className="grid h-7 w-7 place-items-center rounded-lg text-rose-500 hover:bg-rose-50 disabled:opacity-40"><Trash2 size={14} /></button>
      )}
    </div>
  );
  // Business hours = the process policy's working days, read from the policy itself so this page and
  // SLA policies always say the same thing (sla.recompute: 24x7 → round the clock, else the policy calendar).
  const windowCell = (t: any) => {
    if (isAlways(t.service_window)) return <span className="font-medium text-[#005B96]">24×7 (round the clock)</span>;
    const hours = slas.data ? businessHoursOf(slas.data.slas || [], t.process) : null;
    return (
      <span title="Counts only the working days and hours of this process's SLA policy, skipping its holiday list">
        Business hours{hours ? <span className="text-[#64748B]">: {hours}</span> : slas.data ? <span className="text-amber-700">: no enabled {procLabel(t.process).toLowerCase()} policy</span> : null}
      </span>
    );
  };
  const cells = (t: any) => (
    <>
      <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{windowCell(t)}</td>
      <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{fmtMin(t.response_minutes)}</td>
      <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{fmtMin(t.resolution_minutes)}</td>
      <td className="max-w-[240px] truncate px-4 py-2.5 text-[12.5px] text-[#64748B]" title={t.notes || ""}>{t.notes || ""}</td>
      <td className="px-4 py-2.5">{rowActions(t)}</td>
    </>
  );

  return (
    <Section title="Priority targets" description="Response and resolution time for each priority, per process. Tickets, the portal and the policies above all use these numbers."
      action={<NewBtn label="New type target" onClick={() => setEdit({ target: null })} />}>
      <HowThisWorks id="settings-sla-targets">
        Every ticket has one of five priorities, <b>P1 – Critical</b> to <b>P5 – Planning</b>, the same names the portal,
        the ticket and reports show. <b>The priority sets the clock</b>: its row here gives the response and resolution
        time for that process. A 24×7 row counts round the clock; a business-hours row counts only the working days and
        holidays of the process&apos;s policy in SLA policies (its hours are shown in the row). Edit a row and new tickets get the new time straight away
        (existing tickets pick it up the next time they change). Change, request and problem <b>types</b> (Emergency,
        Normal, Standard) are listed under their own heading: they describe the kind of work, not its priority.
      </HowThisWorks>
      {error && <ErrorBanner msg={error} />}
      {loading ? <Loading what="priority targets" />
        : groups.length === 0 ? <Empty icon={Timer} title="No priority targets yet" hint="They are created for every process when the Help Desk starts; reload in a moment, or add a type target." />
        : (
          <div className="space-y-5">
            {groups.map(([p, list]) => {
              const prio = list.filter((t) => t.priority_code).sort((a, b) => String(a.priority_code).localeCompare(String(b.priority_code)));
              const types = list.filter((t) => !t.priority_code);
              return (
                <div key={p}>
                  <h3 className="mb-2 text-[12.5px] font-semibold text-[#334155]">{procLabel(p)}</h3>
                  {orderWarnings(prio).length > 0 && (
                    <div role="alert" className="mb-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-[12.5px] text-amber-800">
                      <b>Check these {procLabel(p).toLowerCase()} targets:</b> a more urgent priority should not have more time than a less urgent one.
                      <ul className="m-0 mt-1 list-disc pl-5">{orderWarnings(prio).map((w) => <li key={w}>{w}</li>)}</ul>
                      Edit the row to fix it; tickets keep using the times shown until you do.
                    </div>
                  )}
                  {prio.length > 0 && (
                    <Table head={["Priority", "Service window", "Response", "Resolution", "Notes", ""]}>
                      {prio.map((t) => (
                        <tr key={t.id} className="hover:bg-[#F9FAFC]">
                          <td className="px-4 py-2.5 font-medium text-[#0F172A]">{t.priority_label}</td>
                          {cells(t)}
                        </tr>
                      ))}
                    </Table>
                  )}
                  {p === "change" && (
                    <p className="m-0 mt-2 text-[12px] text-[#64748B]">
                      Every change type (Standard, Normal, Major, Emergency) is timed by the change&apos;s priority in the table
                      above; a type has no clock of its own.{types.length > 0 && " The type rows below are reference times kept from your ITSM workbook."}
                    </p>
                  )}
                  {types.length > 0 && (
                    <div className="mt-2">
                      <Table head={[`${TYPE_ROWS[p] || "Types"} (not priorities)`, "Service window", "Response", "Resolution", "Notes", ""]}>
                        {types.map((t) => (
                          <tr key={t.id} className="hover:bg-[#F9FAFC]">
                            <td className="px-4 py-2.5 font-medium text-[#0F172A]">{t.priority_label}</td>
                            {cells(t)}
                          </tr>
                        ))}
                      </Table>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      {edit && <TargetModal target={edit.target} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); reload(); }} />}
      <SupportTiers />
    </Section>
  );
}

/** The escalation part: L1/L2/L3 are support tiers, never priorities. */
function SupportTiers() {
  return (
    <div className="mt-5 rounded-xl border border-[#E2E5EC] bg-[#FAFBFD] p-4">
      <h3 className="text-[12.5px] font-semibold text-[#334155]">Escalation: support tiers L1, L2, L3</h3>
      <p className="mt-1 text-[12.5px] leading-relaxed text-[#475569]">
        Support tier L1/L2/L3 (escalation) is <b>who gets the ticket when the clock runs out</b>, not how important it is.
        A ticket starts with its team&apos;s L1 support group; when its response or resolution deadline is missed it moves to
        the L2 group, then L3. Tiers are support groups whose codes end in L1/L2/L3 (for example GRP-NET-L1), each mapped to
        a team in Governance → Support groups. Extra rules (notify, reassign, raise priority) live on the Escalations page.
      </p>
      <div className="mt-2 flex flex-wrap gap-3 text-[12.5px] font-medium">
        <Link href="/helpdesk/admin/governance/support-groups" className="inline-flex items-center gap-1 text-[#005B96] hover:underline">Support groups <ArrowRight size={13} /></Link>
        <Link href="/helpdesk/admin/escalations" className="inline-flex items-center gap-1 text-[#005B96] hover:underline">Escalation rules <ArrowRight size={13} /></Link>
      </div>
    </div>
  );
}

function TargetModal({ target, onClose, onSaved }: { target: any | null; onClose: () => void; onSaved: () => void }) {
  const isPriority = !!target?.priority_code;   // priority rows: times only; the name is fixed
  const [f, setF] = useState({
    process: target?.process || "change",
    priority_label: target?.priority_label || "",
    service_window: (target?.service_window || "business hours").toLowerCase(),
    response_minutes: target?.response_minutes != null ? String(target.response_minutes) : "",
    resolution_minutes: target?.resolution_minutes != null ? String(target.resolution_minutes) : "",
    notes: target?.notes || "",
  });
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const set = (k: keyof typeof f, v: string) => setF((x) => ({ ...x, [k]: v }));

  const save = async () => {
    if (!isPriority && !f.priority_label.trim()) return setErr("Give the type a name, for example Emergency.");
    setBusy(true); setErr(null);
    const times = {
      service_window: f.service_window || null,
      response_minutes: numOrNull(f.response_minutes), resolution_minutes: numOrNull(f.resolution_minutes),
      notes: f.notes.trim() || null,
    };
    const r = target
      ? await hdCall("patch", `${G}/${target.id}`, isPriority ? times : { ...times, priority_label: f.priority_label.trim() })
      : await hdCall("post", G, { ...times, process: f.process, priority_label: f.priority_label.trim() });
    setBusy(false);
    r.ok ? onSaved() : setErr(r.error || "Save failed.");
  };

  return (
    <Modal open onClose={() => !busy && onClose()}
      title={isPriority ? `${procLabel(target.process)}: ${target.priority_label}` : target ? "Edit type target" : "New type target"}
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" busy={busy} onClick={save}>{target ? "Save changes" : "Create target"}</Btn></>}>
      <FormError msg={err} />
      <div className="grid gap-3 sm:grid-cols-2">
        {!isPriority && (
          <>
            <Field label="Process" required>
              <Select value={f.process} disabled={!!target} onChange={(e) => set("process", e.target.value)}>
                {SLA_PROCESSES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
              </Select>
            </Field>
            <Field label="Type name" required hint="A kind of work, e.g. Emergency or Standard. Priorities P1–P5 already have their rows.">
              <Input value={f.priority_label} maxLength={60} onChange={(e) => set("priority_label", e.target.value)} placeholder="e.g. Emergency" />
            </Field>
          </>
        )}
        <Field label="Service window">
          <Select value={f.service_window} onChange={(e) => set("service_window", e.target.value)}>
            {WINDOWS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
            {!WINDOWS.some(([v]) => v === f.service_window) && <option value={f.service_window}>{f.service_window}</option>}
          </Select>
        </Field>
        <div />
        <Field label="Response (minutes)"><Input type="number" min={0} value={f.response_minutes} onChange={(e) => set("response_minutes", e.target.value)} /></Field>
        <Field label="Resolution (minutes)"><Input type="number" min={0} value={f.resolution_minutes} onChange={(e) => set("resolution_minutes", e.target.value)} /></Field>
      </div>
      <div className="mt-3"><Field label="Notes"><Textarea value={f.notes} onChange={(e) => set("notes", e.target.value)} /></Field></div>
      <div className="mt-3"><AiSuggest form="sla_target" text={{ priority_label: f.priority_label, notes: f.notes }} obj={f} keys={["process", "priority_code", "service_window", "response_minutes", "resolution_minutes"]} patch={(p) => setF((x) => ({ ...x, ...p }))} /></div>
    </Modal>
  );
}
