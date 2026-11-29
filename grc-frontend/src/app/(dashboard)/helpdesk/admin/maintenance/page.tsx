"use client";

// Preventive maintenance (rfp-b): recurring tickets an admin schedules — a ticket template plus
// a recurrence. The beat creates each occurrence's ticket once (Source "Preventive maintenance")
// and bells the team. Backend: /helpdesk/maintenance (helpdesk_native/maintenance.py). Times are UTC.
import { useState } from "react";
import Link from "next/link";
import { CalendarClock, Pencil, Play, Trash2 } from "lucide-react";
import { Empty, ErrorBanner, Loading, PageHeader, Table, useHd, utcDate } from "../../_ui";
import { Btn, Field, FormError, Input, Modal, NewBtn, Note, Section, Select, Textarea, Toggle, hdCall, useConfirmDelete } from "../../_admin";
import { HowThisWorks } from "../../_how";
import { AiSuggest } from "../../_ai_assist";
import { RichEditor } from "@/components/editor/RichEditor";

type Opt = { id: number; name: string };
type Options = { processes: string[]; teams: Opt[]; priorities: Opt[]; cis: Opt[] };
type Sched = {
  id: number; name: string; enabled: boolean; process: string; subject: string; description?: string | null;
  checklist?: string | null; team_id?: number | null; ci_id?: number | null; priority_id?: number | null;
  category_id?: number | null; recurrence: string; weekdays: number[]; day_of_month?: number | null;
  interval_days?: number | null; cron?: string | null; time_of_day: string; start_date: string;
  end_date?: string | null; next_run_at?: string | null; last_run_at?: string | null; upcoming: string[];
  last_ticket_id?: number | null;
};

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const REC: Record<string, string> = { daily: "Daily", weekly: "Weekly on…", monthly: "Monthly on day N", interval: "Every N days", cron: "Cron expression" };
const PROC: Record<string, string> = { incident: "Incident", problem: "Problem", change: "Change", service_request: "Service request", question: "Question" };
const fmt = (iso?: string | null) => (iso ? utcDate(iso).toLocaleString(undefined, { day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" }) : "—");

function describe(s: Sched): string {
  const at = ` at ${s.time_of_day} UTC`;
  switch (s.recurrence) {
    case "daily": return `Daily${at}`;
    case "weekly": return `Weekly on ${s.weekdays.map((d) => DAYS[d]).join(", ")}${at}`;
    case "monthly": return `Monthly on day ${s.day_of_month}${at}`;
    case "interval": return `Every ${s.interval_days} days${at}`;
    default: return `Cron ${s.cron} (UTC)`;
  }
}

export default function MaintenancePage() {
  const { data, loading, error, reload } = useHd<{ schedules: Sched[] }>("/helpdesk/maintenance");
  const opts = useHd<Options>("/helpdesk/maintenance/options");
  const del = useConfirmDelete();
  const [edit, setEdit] = useState<{ key: number; row?: Sched } | null>(null);
  const [running, setRunning] = useState<number | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const rows = data?.schedules || [];
  const teamName = (id?: number | null) => opts.data?.teams.find((t) => t.id === id)?.name;

  const runNow = async (s: Sched) => {
    setRunning(s.id); setMsg(null);
    const r = await hdCall("post", `/helpdesk/maintenance/${s.id}/run`);
    setRunning(null);
    setMsg(r.ok ? `Created ticket #${r.data?.ticket} from “${s.name}”.` : r.error || "Run failed.");
    reload();
  };

  return (
    <div className="flex flex-col gap-4 p-6 text-[#0F172A]">
      <PageHeader icon={CalendarClock} title="Preventive maintenance"
        subtitle="Recurring tickets for routine work: UPS tests, patch windows, backup restores. Each occurrence creates one ticket." />
      <HowThisWorks>
        A schedule is a ticket template plus a repeat rule (daily, weekly, monthly, every N days, or cron). When a run is
        due, one ticket is created with Source &quot;Preventive maintenance&quot; and the schedule&apos;s team gets a bell.
        If the scheduler was down, the missed runs become a single ticket, never a pile. <b>Run now</b> creates the ticket
        immediately without changing the schedule. Start with <b>New schedule</b>; switch Enabled off to pause one.
      </HowThisWorks>
      <Section title="Schedules" description="Times are UTC. The scheduler checks every 5 minutes."
        action={<NewBtn label="New schedule" onClick={() => setEdit({ key: Date.now() })} />}>
        {error && <ErrorBanner msg={error} />}
        {msg && <Note>{msg}</Note>}
        {loading ? <Loading what="schedules" /> : rows.length === 0 ? (
          <Empty icon={CalendarClock} title="No maintenance schedules yet" hint="Add your first with “New schedule”, for example a monthly UPS test." />
        ) : (
          <Table head={["Schedule", "Recurrence", "Team", "Next run", "Last ticket", ""]}>
            {rows.map((s) => (
              <tr key={s.id} className="hover:bg-slate-50">
                <td className="px-4 py-2.5">
                  <div className="font-medium">{s.name}{!s.enabled && <span className="ml-2 rounded-full bg-slate-100 px-2 py-0.5 text-[11px] text-slate-500">Paused</span>}</div>
                  <div className="text-[12px] text-slate-500">{PROC[s.process] || s.process} · {s.subject}</div>
                </td>
                <td className="px-4 py-2.5 text-slate-600">{describe(s)}</td>
                <td className="px-4 py-2.5 text-slate-600">{teamName(s.team_id) || "—"}</td>
                <td className="px-4 py-2.5 text-slate-600">
                  {s.enabled ? fmt(s.next_run_at) : "Paused"}
                  {s.upcoming.length > 1 && <div className="text-[12px] text-slate-400">then {s.upcoming.slice(1).map(fmt).join(", ")}</div>}
                </td>
                <td className="px-4 py-2.5">
                  {s.last_ticket_id ? <Link href={`/helpdesk/tickets/${s.last_ticket_id}`} className="text-[#005B96] hover:underline">#{s.last_ticket_id}</Link> : "—"}
                  {s.last_run_at && <div className="text-[12px] text-slate-400">{fmt(s.last_run_at)}</div>}
                </td>
                <td className="px-4 py-2.5 text-right">
                  <div className="flex justify-end gap-1">
                    <Btn variant="subtle" icon={<Play size={14} />} busy={running === s.id} aria-label={`Run ${s.name} now`} onClick={() => runNow(s)}>Run now</Btn>
                    <Btn variant="subtle" icon={<Pencil size={14} />} aria-label={`Edit ${s.name}`} onClick={() => setEdit({ key: Date.now(), row: s })}>Edit</Btn>
                    <Btn variant="danger" icon={<Trash2 size={14} />} aria-label={`Delete ${s.name}`} busy={del.pending === String(s.id)}
                      onClick={() => del.run(String(s.id), s.name, () => hdCall("delete", `/helpdesk/maintenance/${s.id}`), reload)}>Delete</Btn>
                  </div>
                </td>
              </tr>
            ))}
          </Table>
        )}
      </Section>
      {edit && <ScheduleForm key={edit.key} row={edit.row} options={opts.data} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); reload(); }} />}
    </div>
  );
}

const day = (iso?: string | null) => (iso ? iso.slice(0, 10) : "");

function ScheduleForm({ row, options, onClose, onSaved }: { row?: Sched; options: Options | null; onClose: () => void; onSaved: () => void }) {
  const [f, setF] = useState({
    name: row?.name || "", enabled: row?.enabled ?? true, process: row?.process || "service_request",
    subject: row?.subject || "", description: row?.description || "", checklist: row?.checklist || "",
    team_id: String(row?.team_id ?? ""), ci_id: String(row?.ci_id ?? ""), priority_id: String(row?.priority_id ?? ""),
    category_id: String(row?.category_id ?? ""), recurrence: row?.recurrence || "weekly", weekdays: row?.weekdays || [0],
    day_of_month: String(row?.day_of_month ?? "1"), interval_days: String(row?.interval_days ?? "7"), cron: row?.cron || "0 2 * * 6",
    time_of_day: row?.time_of_day || "09:00", start_date: day(row?.start_date) || new Date().toISOString().slice(0, 10), end_date: day(row?.end_date),
  });
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const set = (k: keyof typeof f, v: any) => setF((p) => ({ ...p, [k]: v }));
  const cats = useHd<{ categories: { id: number; name: string; level: string }[] }>(`/helpdesk/process-categories?process=${encodeURIComponent(f.process)}`);
  const hasCats = ["incident", "problem", "change"].includes(f.process);
  const num = (v: string) => (v === "" ? null : Number(v));

  const save = async () => {
    setBusy(true); setErr(null);
    const body = {
      ...f, team_id: num(f.team_id), ci_id: num(f.ci_id), priority_id: num(f.priority_id),
      category_id: hasCats ? num(f.category_id) : null, day_of_month: num(f.day_of_month), interval_days: num(f.interval_days),
      start_date: `${f.start_date}T00:00:00`, end_date: f.end_date ? `${f.end_date}T00:00:00` : null,
      cron: f.recurrence === "cron" ? f.cron : null,
    };
    const r = row ? await hdCall("put", `/helpdesk/maintenance/${row.id}`, body) : await hdCall("post", "/helpdesk/maintenance", body);
    setBusy(false);
    r.ok ? onSaved() : setErr(r.error || "Save failed.");
  };

  const pick = (k: "team_id" | "ci_id" | "priority_id", label: string, list: Opt[] = []) => (
    <Field label={label}>
      <Select value={f[k]} onChange={(e) => set(k, e.target.value)}>
        <option value="">None</option>
        {list.map((o) => <option key={o.id} value={o.id}>{o.name}</option>)}
      </Select>
    </Field>
  );

  return (
    <Modal open onClose={() => !busy && onClose()} wide fullscreen title={row ? `Edit ${row.name}` : "New maintenance schedule"}
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" className="!bg-[#005B96] !text-white" busy={busy} onClick={save}>{row ? "Save changes" : "Create schedule"}</Btn></>}>
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Schedule name" required><Input value={f.name} maxLength={140} onChange={(e) => set("name", e.target.value)} placeholder="e.g. Data centre UPS test" /></Field>
        <div className="flex items-end pb-2"><Toggle checked={f.enabled} onChange={(v) => set("enabled", v)} label="Enabled" /></div>
        <Field label="Ticket subject" required><Input value={f.subject} maxLength={300} onChange={(e) => set("subject", e.target.value)} /></Field>
        <Field label="Process">
          <Select value={f.process} onChange={(e) => setF((p) => ({ ...p, process: e.target.value, category_id: "" }))}>
            {(options?.processes || Object.keys(PROC)).map((p) => <option key={p} value={p}>{PROC[p] || p}</option>)}
          </Select>
        </Field>
        {pick("team_id", "Team", options?.teams)}
        {pick("priority_id", "Priority", options?.priorities)}
        {pick("ci_id", "CI / asset", options?.cis)}
        {hasCats ? (
          <Field label="Category">
            <Select value={f.category_id} onChange={(e) => set("category_id", e.target.value)}>
              <option value="">None</option>
              {(cats.data?.categories || []).map((c) => <option key={c.id} value={c.id}>{c.level === "category" ? c.name : `  ${c.name}`}</option>)}
            </Select>
          </Field>
        ) : <div className="hidden sm:block" />}
        <div className="sm:col-span-2"><Field label="Description" hint="Shown at the top of every ticket this schedule opens."><RichEditor value={f.description} onChange={(v) => set("description", v)} minHeight={110} placeholder="What the technician should know before starting…" /></Field></div>
        <Field label="Checklist" hint="One step per line; it is added to the ticket as a list."><Textarea rows={3} maxLength={10000} value={f.checklist} onChange={(e) => set("checklist", e.target.value)} /></Field>
        <div className="sm:col-span-2"><AiSuggest form="maintenance" text={{ name: f.name, description: f.description }} deps={[f.process]} obj={f} keys={["subject", "process", "category_id", "team_id", "priority_id", "checklist"]} patch={(p) => setF((x) => ({ ...x, ...p }))} /></div>
      </div>

      <div className="mt-5 grid gap-4 sm:grid-cols-2">
        <Field label="Repeats" required>
          <Select value={f.recurrence} onChange={(e) => set("recurrence", e.target.value)}>
            {Object.entries(REC).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </Select>
        </Field>
        {f.recurrence === "cron"
          ? <Field label="Cron (UTC)" hint="minute hour day-of-month month weekday, e.g. 0 2 * * 6 = Saturdays 02:00."><Input value={f.cron} maxLength={120} onChange={(e) => set("cron", e.target.value)} /></Field>
          : <Field label="Time of day (UTC)"><Input type="time" value={f.time_of_day} onChange={(e) => set("time_of_day", e.target.value)} /></Field>}
        {f.recurrence === "weekly" && (
          <Field label="On days">
            <div className="flex flex-wrap gap-1.5">
              {DAYS.map((d, i) => {
                const on = f.weekdays.includes(i);
                return <button key={d} type="button" aria-pressed={on} onClick={() => set("weekdays", on ? f.weekdays.filter((x) => x !== i) : [...f.weekdays, i])}
                  className={`h-8 rounded-lg border px-2.5 text-[12.5px] font-medium ${on ? "border-[#005B96] bg-[#005B96]/10 text-[#005B96]" : "border-[#E2E5EC] text-slate-600"}`}>{d}</button>;
              })}
            </div>
          </Field>
        )}
        {f.recurrence === "monthly" && <Field label="Day of month" hint="Short months use their last day."><Input type="number" min={1} max={31} value={f.day_of_month} onChange={(e) => set("day_of_month", e.target.value)} /></Field>}
        {f.recurrence === "interval" && <Field label="Every N days" hint="Counted from the start date."><Input type="number" min={1} max={365} value={f.interval_days} onChange={(e) => set("interval_days", e.target.value)} /></Field>}
        <Field label="Start date" required><Input type="date" value={f.start_date} onChange={(e) => set("start_date", e.target.value)} /></Field>
        <Field label="End date" hint="Blank = no end. The end day is included."><Input type="date" value={f.end_date} onChange={(e) => set("end_date", e.target.value)} /></Field>
      </div>
      <div className="mt-3"><FormError msg={err} /></div>
    </Modal>
  );
}
