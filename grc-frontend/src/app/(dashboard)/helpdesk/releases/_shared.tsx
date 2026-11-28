"use client";

// Release management (night-e) building blocks: status chip, readiness badge and
// the create/edit form. Backend: /helpdesk/releases (releases.py). Private file.
import { useState } from "react";
import { CheckCircle2, AlertCircle } from "lucide-react";
import { Chip, useHd, utcDate } from "../_ui";
import { Btn, Field, FormError, Input, Modal, Select, Textarea, hdCall } from "../_admin";
import { AiSuggest } from "../_ai_assist";
import { RichEditor } from "@/components/editor/RichEditor";

export const STATUSES: [string, string][] = [
  ["planned", "Planned"], ["in_progress", "In progress"], ["deployed", "Deployed"],
  ["rolled_back", "Rolled back"], ["cancelled", "Cancelled"],
];
const STATUS_CHIP: Record<string, string> = {
  Planned: "bg-slate-100 text-slate-700", "In progress": "bg-indigo-50 text-indigo-700",
  Deployed: "bg-emerald-50 text-emerald-700", "Rolled back": "bg-rose-50 text-rose-700",
  Cancelled: "bg-slate-100 text-slate-500",
};
export const statusLabel = (s?: string | null) => STATUSES.find((x) => x[0] === s)?.[1] || s || "—";

export function ReleaseStatus({ status }: { status?: string | null }) {
  return <Chip value={statusLabel(status)} map={STATUS_CHIP} />;
}

export function ReadyBadge({ readiness }: { readiness?: { ready: boolean; blocking: string[]; total: number } }) {
  if (!readiness) return null;
  if (readiness.ready) {
    return <span className="inline-flex items-center gap-1 text-[12px] font-semibold text-emerald-700"><CheckCircle2 size={13} /> Ready ({readiness.total})</span>;
  }
  const why = readiness.total === 0 ? "no changes" : `${readiness.blocking.length} of ${readiness.total} not approved`;
  return <span className="inline-flex items-center gap-1 text-[12px] font-semibold text-amber-700"><AlertCircle size={13} /> Not ready: {why}</span>;
}

export const fmtWhen = (iso?: string | null) =>
  iso ? utcDate(iso).toLocaleString(undefined, { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" }) : null;

/** ISO (naive UTC) → <input type="datetime-local"> value in local time. */
const toLocalInput = (iso?: string | null) => {
  if (!iso) return "";
  const d = utcDate(iso);
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
};

export function ReleaseForm({ row, onClose, onSaved }: { row: any | null; onClose: () => void; onSaved: (id: number) => void }) {
  const agents = useHd<{ agents: any[] }>("/helpdesk/agents");
  const [f, setF] = useState({
    name: row?.name || "", version: row?.version || "", status: row?.status || "planned",
    release_manager: row?.release_manager || "", notes: row?.notes || "",
    start: toLocalInput(row?.planned_start), end: toLocalInput(row?.planned_end),
  });
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const set = (p: Partial<typeof f>) => setF((x) => ({ ...x, ...p }));

  const save = async () => {
    if (!f.name.trim()) return setErr("Give the release a name.");
    if (f.start && f.end && new Date(f.end) < new Date(f.start)) return setErr("The planned window must end after it starts.");
    setBusy(true); setErr(null);
    const body = {
      name: f.name.trim(), version: f.version.trim() || null, status: f.status,
      release_manager: f.release_manager || null, notes: f.notes.trim() || null,
      planned_start: f.start ? new Date(f.start).toISOString() : null,
      planned_end: f.end ? new Date(f.end).toISOString() : null,
    };
    const r = row ? await hdCall("put", `/helpdesk/releases/${row.id}`, body) : await hdCall("post", "/helpdesk/releases", body);
    setBusy(false);
    if (r.ok) onSaved(r.data?.release?.id ?? row?.id); else setErr(r.error || "Save failed.");
  };

  const agentList = agents.data?.agents || [];
  return (
    <Modal open wide onClose={() => !busy && onClose()} title={row ? `Edit release: ${row.name}` : "New release"}
      subtitle="A release groups changes that are deployed together."
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" busy={busy} onClick={save}>{row ? "Save changes" : "Create release"}</Btn></>}>
      <FormError msg={err} />
      <div className="flex flex-col gap-3.5">
        <div className="grid gap-3.5 sm:grid-cols-[1fr_160px]">
          <Field label="Name" required><Input value={f.name} maxLength={160} autoFocus onChange={(e) => set({ name: e.target.value })} placeholder="e.g. Core banking December release" /></Field>
          <Field label="Version"><Input value={f.version} maxLength={40} onChange={(e) => set({ version: e.target.value })} placeholder="2026.12" /></Field>
        </div>
        <div className="grid gap-3.5 sm:grid-cols-2">
          <Field label="Planned start"><Input type="datetime-local" value={f.start} onChange={(e) => set({ start: e.target.value })} /></Field>
          <Field label="Planned end"><Input type="datetime-local" value={f.end} onChange={(e) => set({ end: e.target.value })} /></Field>
        </div>
        <div className="grid gap-3.5 sm:grid-cols-2">
          <Field label="Status" hint={row ? "In progress and Deployed need every change approved or scheduled." : "New releases start Planned."}>
            <Select value={f.status} disabled={!row} onChange={(e) => set({ status: e.target.value })}>
              {STATUSES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
            </Select>
          </Field>
          <Field label="Release manager">
            <Select value={f.release_manager} onChange={(e) => set({ release_manager: e.target.value })}>
              <option value="">— None —</option>
              {f.release_manager && !agentList.some((a) => (a.email || a.name) === f.release_manager) && <option value={f.release_manager}>{f.release_manager}</option>}
              {agentList.map((a) => <option key={a.name} value={a.email || a.name}>{a.agent_name || a.email || a.name}</option>)}
            </Select>
          </Field>
        </div>
        <Field label="Notes" hint="Scope, deployment steps, rollback contact…"><RichEditor value={f.notes || ""} onChange={(v) => set({ notes: v })} minHeight={110} placeholder="Scope, deployment steps, rollback contact…" /></Field>
        <AiSuggest form="release" text={{ name: f.name, notes: f.notes }} obj={f} keys={["notes", "release_manager"]} patch={set} />
      </div>
    </Modal>
  );
}
