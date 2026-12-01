"use client";

/**
 * Help Desk — Change calendar (wave-e). A CSS-grid month of changes by planned
 * window (a list at phone width), coloured by approval state (fill) and risk (left
 * edge). Clashes — overlapping live changes on the same CI or business service —
 * are flagged by the server; freeze periods shade their days. Admins edit freezes
 * at the bottom. Backend: GET /helpdesk/change-calendar, /helpdesk/change-freezes.
 */
import Link from "next/link";
import { useState } from "react";
import { AlertTriangle, CalendarDays, ChevronLeft, ChevronRight, Pencil, Rocket, Snowflake, Trash2 } from "lucide-react";
import { usePermissions } from "@/hooks/usePermissions";
import { Empty, ErrorBanner, Loading, PageHeader, Table, useHd, utcDate } from "../../_ui";
import { ChangesNav } from "../_nav";
import { fromLocalInput, toLocalInput, windowError } from "../../_datetime";
import { HowThisWorks } from "../../_how";
import { Btn, Field, FormError, Input, Modal, NewBtn, Section, Textarea, hdCall, useConfirmDelete } from "../../_admin";
import { ApprovalBadge } from "../_actions";
import { useQueryParam } from "@/lib/useQueryParam";
import { fmtDateTime } from "../../_dates";
import { humanize } from "@/lib/hdFormat";

type Chg = {
  name: string; subject: string; approval_state: string; change_type: string | null; change_risk: string | null;
  planned_start: string; planned_end: string | null; clashes_with: string[]; impact_clashes_with?: string[];
};
type Freeze = { id: number; name: string; start_at: string; end_at: string; reason: string | null };
// night-e: releases (groups of changes) shown alongside the changes
type Rel = { id: number; name: string; version: string | null; status: string; planned_start: string; planned_end: string | null; readiness?: { ready: boolean } };

const STATE_FILL: Record<string, string> = {
  draft: "bg-slate-100 text-slate-700", pending_approval: "bg-amber-50 text-amber-800",
  approved: "bg-emerald-50 text-emerald-800", scheduled: "bg-sky-50 text-sky-800",
  in_progress: "bg-indigo-50 text-indigo-800", review: "bg-violet-50 text-violet-800",
  closed: "bg-slate-100 text-slate-500", rejected: "bg-rose-50 text-rose-700", cancelled: "bg-rose-50 text-rose-700 line-through",
};
const RISK_EDGE: Record<string, string> = { low: "border-l-emerald-500", medium: "border-l-amber-500", high: "border-l-red-600" };
const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

const dayStart = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate());
const addDays = (d: Date, n: number) => new Date(d.getFullYear(), d.getMonth(), d.getDate() + n);
const fmt = (iso?: string | null) => fmtDateTime(iso, "?");
/** Does [s, e] (ISO, UTC) touch local day `d`? */
const onDay = (s: string, e: string | null, d: Date) =>
  utcDate(s).getTime() < addDays(d, 1).getTime() && utcDate(e || s).getTime() >= d.getTime();

const MONTH_RE = /^(19|20)\d\d-(0[1-9]|1[0-2])$/;

export default function ChangeCalendar() {
  // ?month=YYYY-MM keeps the month across Back from a change and reload; the current month has no param
  const [monthParam, setMonthParam] = useQueryParam<string>("month", "", (v) => MONTH_RE.test(v));
  const month = monthParam
    ? new Date(Number(monthParam.slice(0, 4)), Number(monthParam.slice(5, 7)) - 1, 1)
    : (() => { const n = new Date(); return new Date(n.getFullYear(), n.getMonth(), 1); })();
  const setMonth = (d: Date) => {
    const n = new Date();
    const cur = d.getFullYear() === n.getFullYear() && d.getMonth() === n.getMonth();
    setMonthParam(cur ? null : `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`, { replace: true });
  };
  // Monday-first grid covering the whole month
  const gridStart = addDays(month, -((month.getDay() + 6) % 7));
  const nextMonth = new Date(month.getFullYear(), month.getMonth() + 1, 1);
  const weeks = Math.ceil(((nextMonth.getTime() - gridStart.getTime()) / 86400000) / 7);
  const gridEnd = addDays(gridStart, weeks * 7);
  const { data, loading, error, reload } = useHd<{ changes: Chg[]; freezes: Freeze[]; releases?: Rel[] }>(
    `/helpdesk/change-calendar?start=${encodeURIComponent(gridStart.toISOString())}&end=${encodeURIComponent(gridEnd.toISOString())}`);
  const { hasPermission } = usePermissions();
  const canAdmin = hasPermission("helpdesk:settings:manage");

  // ?clash=1 shows only the clashing changes (the clash chip's count is exactly what it then shows)
  const [clashOnly, setClashOnly] = useQueryParam<string>("clash", "", ["1"]);
  const allChanges = data?.changes || [];
  const changes = clashOnly ? allChanges.filter((c) => c.clashes_with.length) : allChanges;
  const freezes = data?.freezes || [];
  const rels = data?.releases || [];
  const relPill = (r: Rel) => (
    <Link key={`r${r.id}`} href={`/helpdesk/releases/${r.id}`} title={`Release ${r.name}${r.version ? ` ${r.version}` : ""}
${fmt(r.planned_start)} → ${fmt(r.planned_end)}
${r.readiness?.ready ? "Ready" : "Not ready"}`}
      className="flex items-center gap-1 truncate rounded border border-dashed border-violet-400 bg-violet-50 px-1.5 py-0.5 text-[11px] font-semibold text-violet-800">
      <Rocket size={11} className="shrink-0" /><span className="truncate">{r.name}{r.version ? ` ${r.version}` : ""}</span>
    </Link>
  );
  const days = Array.from({ length: weeks * 7 }, (_, i) => addDays(gridStart, i));
  const today = dayStart(new Date()).getTime();
  const inRange = (s: string, e: string | null) => utcDate(s).getTime() < nextMonth.getTime() && utcDate(e || s).getTime() >= month.getTime();
  const inMonth = changes.filter((c) => inRange(c.planned_start, c.planned_end));
  const clashCount = allChanges.filter((c) => c.clashes_with.length && inRange(c.planned_start, c.planned_end)).length;
  const shift = (n: number) => setMonth(new Date(month.getFullYear(), month.getMonth() + n, 1));

  const pill = (c: Chg) => (
    <Link key={c.name} href={`/helpdesk/tickets/${encodeURIComponent(c.name)}`}
      title={`#${c.name} ${c.subject}\n${fmt(c.planned_start)} → ${fmt(c.planned_end)}${c.clashes_with.length ? `\nClashes with #${c.clashes_with.join(", #")}` : ""}`}
      className={`flex items-center gap-1 truncate rounded border-l-4 px-1.5 py-0.5 text-[11px] font-medium ${STATE_FILL[c.approval_state] || STATE_FILL.draft} ${RISK_EDGE[c.change_risk || ""] || "border-l-slate-300"} ${c.clashes_with.length ? "ring-1 ring-red-500" : ""}`}>
      {c.clashes_with.length > 0 && <AlertTriangle size={11} className="shrink-0 text-red-600" aria-label="Clash" />}
      <span className="truncate">#{c.name} {c.subject}</span>
    </Link>
  );

  return (
    <div className="flex flex-col gap-4 text-[#0F172A]">
      <PageHeader icon={CalendarDays} title="Changes" subtitle="Planned change windows, releases, clashes and freeze periods" />
      <ChangesNav />
      <HowThisWorks>
        Each change appears on the days of its planned window, coloured by approval state with a left edge for risk. A red ring
        means it clashes: another live change overlaps in time and touches the same configuration item or business service, or
        something downstream of both in the CMDB (a service or CI that depends on what each one changes), so reschedule one of them. Shaded days are freeze periods; normal and standard changes can&apos;t be submitted or scheduled
        inside them, emergency changes can. Changes show here once they have a planned window, set with <b>Schedule</b> on the
        Changes list. Click a change to open it.
      </HowThisWorks>
      {error && <ErrorBanner msg={error} />}

      <div className="flex flex-wrap items-center gap-2">
        <Btn onClick={() => shift(-1)} aria-label="Previous month" icon={<ChevronLeft size={14} />}>{""}</Btn>
        <Btn onClick={() => { const n = new Date(); setMonth(new Date(n.getFullYear(), n.getMonth(), 1)); }}>Today</Btn>
        <Btn onClick={() => shift(1)} aria-label="Next month" icon={<ChevronRight size={14} />}>{""}</Btn>
        <h2 className="m-0 ml-1 text-[15px] font-semibold">{month.toLocaleString(undefined, { month: "long", year: "numeric" })}</h2>
        {(clashCount > 0 || clashOnly) && (
          <button type="button" onClick={() => setClashOnly(clashOnly ? null : "1", { replace: true })} aria-pressed={!!clashOnly}
            title={clashOnly ? "Show every change again" : "Show only the clashing changes"}
            className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11.5px] font-semibold ${clashOnly ? "bg-red-600 text-white" : "bg-red-50 text-red-700 hover:bg-red-100"}`}>
            <AlertTriangle size={12} /> {clashCount} change{clashCount === 1 ? "" : "s"} clash this month{clashOnly ? " · showing only these" : ""}
          </button>
        )}
        <div className="ml-auto hidden flex-wrap items-center gap-3 text-[11px] text-[#64748B] md:flex">
          <span>Edge = risk:</span>
          {Object.entries(RISK_EDGE).map(([k, v]) => <span key={k} className={`border-l-4 pl-1 capitalize ${v}`}>{k}</span>)}
          <span className="inline-flex items-center gap-1"><Snowflake size={12} className="text-sky-600" /> freeze</span>
          <span className="inline-flex items-center gap-1"><Rocket size={12} className="text-violet-600" /> release</span>
        </div>
      </div>

      {loading && !data ? <Loading what="the change calendar" /> : (
        <>
          {/* month grid (tablet and up) */}
          <div className="hidden overflow-hidden rounded-xl border border-slate-200 bg-white md:block">
            <div className="grid grid-cols-7 border-b border-slate-200 bg-[#005B96] text-[11px] font-semibold uppercase text-white">
              {WEEKDAYS.map((w) => <div key={w} className="px-2 py-1.5">{w}</div>)}
            </div>
            <div className="grid grid-cols-7">
              {days.map((d) => {
                const fz = freezes.filter((f) => onDay(f.start_at, f.end_at, d));
                const list = changes.filter((c) => onDay(c.planned_start, c.planned_end, d));
                const other = d.getMonth() !== month.getMonth();
                return (
                  <div key={d.getTime()} className={`min-h-[104px] border-b border-r border-slate-100 p-1 ${fz.length ? "bg-sky-50/70" : other ? "bg-slate-50/60" : ""}`}>
                    <div className="mb-1 flex items-center gap-1">
                      <span className={`grid h-5 min-w-[20px] place-items-center rounded-full px-1 text-[11px] ${d.getTime() === today ? "bg-[#005B96] font-bold text-white" : other ? "text-slate-300" : "text-slate-500"}`}>{d.getDate()}</span>
                      {fz.length > 0 && <span title={fz.map((f) => `${f.name}${f.reason ? ` — ${f.reason}` : ""}`).join("\n")} className="inline-flex min-w-0 items-center gap-0.5 truncate text-[10px] font-semibold text-sky-700"><Snowflake size={10} className="shrink-0" />{fz[0].name}</span>}
                    </div>
                    <div className="flex flex-col gap-0.5">
                      {rels.filter((r) => onDay(r.planned_start, r.planned_end, d)).map(relPill)}
                      {list.slice(0, 4).map(pill)}
                      {list.length > 4 && <span className="px-1 text-[10.5px] text-slate-400">+{list.length - 4} more</span>}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>

          {/* list view (phone) */}
          <div className="flex flex-col gap-2 md:hidden">
            {freezes.filter((f) => inRange(f.start_at, f.end_at)).map((f) => (
              <div key={`f${f.id}`} className="flex items-start gap-2 rounded-lg border border-sky-200 bg-sky-50 px-3 py-2 text-[12.5px] text-sky-800">
                <Snowflake size={14} className="mt-0.5 shrink-0" />
                <div><div className="font-semibold">Freeze: {f.name}</div><div>{fmt(f.start_at)} → {fmt(f.end_at)}</div></div>
              </div>
            ))}
            {rels.filter((r) => inRange(r.planned_start, r.planned_end)).map(relPill)}
            {inMonth.length === 0 ? <Empty icon={CalendarDays} title="No changes planned this month" hint="Schedule an approved change from the Changes list, or move to another month." /> : inMonth.map((c) => (
              <Link key={c.name} href={`/helpdesk/tickets/${encodeURIComponent(c.name)}`}
                className={`rounded-lg border border-slate-200 border-l-4 bg-white px-3 py-2 ${RISK_EDGE[c.change_risk || ""] || "border-l-slate-300"}`}>
                <div className="flex items-center gap-2">
                  <span className="min-w-0 flex-1 truncate text-[13px] font-medium">#{c.name} {c.subject}</span>
                  <ApprovalBadge state={c.approval_state} />
                </div>
                <div className="mt-0.5 text-[12px] text-slate-500">{fmt(c.planned_start)} → {fmt(c.planned_end)}{c.change_risk ? ` · ${humanize(c.change_risk)} risk` : ""}</div>
                {c.clashes_with.length > 0 && (
                  <div className="mt-1 inline-flex items-center gap-1 text-[11.5px] font-semibold text-red-700"><AlertTriangle size={12} /> Clashes with #{c.clashes_with.join(", #")}
                    {(c.impact_clashes_with || []).length > 0 && <span className="font-normal text-red-600">(#{(c.impact_clashes_with || []).join(", #")} through shared downstream impact)</span>}</div>
                )}
              </Link>
            ))}
          </div>
        </>
      )}

      {canAdmin && <FreezeAdmin onChanged={reload} />}
    </div>
  );
}

// ─── freeze periods (admins) ──────────────────────────────────────────────────

function FreezeAdmin({ onChanged }: { onChanged: () => void }) {
  const { data, loading, error, reload } = useHd<{ freezes: Freeze[] }>("/helpdesk/change-freezes");
  const [edit, setEdit] = useState<Partial<Freeze> | null>(null);
  const del = useConfirmDelete();
  const rows = data?.freezes || [];
  const done = () => { setEdit(null); reload(); onChanged(); };
  return (
    <Section title="Freeze periods" description="Normal and standard changes can't be submitted or scheduled inside a freeze; emergency changes can."
      action={<NewBtn label="New freeze" onClick={() => setEdit({})} />}>
      {error && <ErrorBanner msg={error} />}
      {loading ? <Loading what="freeze periods" />
        : rows.length === 0 ? <Empty icon={Snowflake} title="No freeze periods" hint="Use New freeze to block a period, e.g. a year-end or audit freeze." />
        : (
          <div className="overflow-x-auto">
            <Table head={["Name", "From", "To", "Reason", ""]}>
              {rows.map((f) => (
                <tr key={f.id} className="hover:bg-[#F9FAFC]">
                  <td className="px-4 py-2.5 font-medium">{f.name}</td>
                  <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{fmt(f.start_at)}</td>
                  <td className="px-4 py-2.5 text-[12.5px] text-[#475569]">{fmt(f.end_at)}</td>
                  <td className="max-w-[280px] px-4 py-2.5 text-[12.5px] text-[#475569]">{f.reason || "—"}</td>
                  <td className="px-4 py-2.5">
                    <div className="flex justify-end gap-1">
                      <button aria-label={`Edit ${f.name}`} onClick={() => setEdit(f)} className="grid h-7 w-7 place-items-center rounded-lg text-[#64748B] hover:bg-[#F6F7FB]"><Pencil size={14} /></button>
                      <button aria-label={`Delete ${f.name}`} disabled={del.pending === String(f.id)}
                        onClick={() => del.run(String(f.id), f.name, () => hdCall("delete", `/helpdesk/change-freezes/${f.id}`), done)}
                        className="grid h-7 w-7 place-items-center rounded-lg text-rose-500 hover:bg-rose-50 disabled:opacity-40"><Trash2 size={14} /></button>
                    </div>
                  </td>
                </tr>
              ))}
            </Table>
          </div>
        )}
      {edit && <FreezeEditor row={edit} onClose={() => setEdit(null)} onSaved={done} />}
    </Section>
  );
}

function FreezeEditor({ row, onClose, onSaved }: { row: Partial<Freeze>; onClose: () => void; onSaved: () => void }) {
  const [name, setName] = useState(row.name || "");
  const [start, setStart] = useState(row.start_at ? toLocalInput(row.start_at) : "");
  const [end, setEnd] = useState(row.end_at ? toLocalInput(row.end_at) : "");
  const [reason, setReason] = useState(row.reason || "");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const save = async () => {
    if (!name.trim() || !start || !end) { setErr("Name, start and end are required."); return; }
    const bad = windowError(start, end, "freeze end");
    if (bad) { setErr(bad); return; }
    setBusy(true); setErr(null);
    const body = { name: name.trim(), start_at: fromLocalInput(start), end_at: fromLocalInput(end), reason: reason.trim() || null };
    const r = row.id ? await hdCall("put", `/helpdesk/change-freezes/${row.id}`, body) : await hdCall("post", "/helpdesk/change-freezes", body);
    setBusy(false);
    if (r.ok) onSaved(); else setErr(r.error || "Save failed.");
  };

  return (
    <Modal open onClose={() => !busy && onClose()} title={row.id ? "Edit freeze period" : "New freeze period"}
      footer={<><Btn onClick={onClose} disabled={busy}>Cancel</Btn><Btn variant="primary" className="!bg-[#005B96] !text-white" onClick={save} busy={busy}>Save</Btn></>}>
      <FormError msg={err} />
      <div className="flex flex-col gap-3.5">
        <Field label="Name" required><Input value={name} maxLength={120} autoFocus onChange={(e) => setName(e.target.value)} placeholder="Year-end freeze" /></Field>
        <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2">
          <Field label="Starts" required><Input type="datetime-local" value={start} onChange={(e) => setStart(e.target.value)} /></Field>
          <Field label="Ends" required><Input type="datetime-local" value={end} onChange={(e) => setEnd(e.target.value)} /></Field>
        </div>
        <Field label="Reason"><Textarea maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} /></Field>
      </div>
    </Modal>
  );
}
