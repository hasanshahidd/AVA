"use client";

/** The SLA card on the ticket rail and the SLA verdict chip in the header. Deadlines read in the house format
 *  ("30 Nov 2026, 17:00"); the pencil re-times them by changing the priority (the server recomputes the deadlines
 *  from the SLA policy's target for the new priority). Private file: not a route. */
import { useState } from "react";
import { Clock, Pencil, X } from "lucide-react";
import { ComboBoxInput } from "@/components/ui/ComboBoxInput";
import { SlaBadge, changeSlaWaiting, slaPaused, slaWord } from "../../_ui";
import { fmtDateTime } from "../../_dates";
import { NoResponseBadge } from "./_lifecycle";

const doneRe = /replied|resolved|closed/i;

export function SlaVerdict({ t }: { t: any }) {
  const sla = t?.sla || {};
  if (!sla.agreement_status || changeSlaWaiting(t)) return null;
  const tone = sla.breached || sla.agreement_status === "Failed" ? "bg-red-100 text-red-700"
    : sla.cancelled || slaPaused(t) ? "bg-slate-100 text-slate-500"
    : /fulfilled|met/i.test(sla.agreement_status) ? "bg-emerald-50 text-emerald-700" : "bg-sky-50 text-sky-700";
  return (
    <span title="Service level agreement" className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium ${tone}`}>
      <Clock size={11} /> SLA {slaWord(sla.agreement_status, t.process)}
    </span>
  );
}

function Due({ label, when, badge, title }: { label: string; when?: string | null; badge: React.ReactNode; title?: string }) {
  return (
    <div className="flex items-start justify-between gap-2 py-1.5" title={title}>
      <div className="min-w-0">
        <div className="truncate text-[11.5px] text-[#64748B]">{label}</div>
        <div className="text-[13px] font-semibold tabular-nums text-[#0F172A]">{when ? fmtDateTime(when) : "No deadline"}</div>
      </div>
      <div className="shrink-0 pt-4">{badge}</div>
    </div>
  );
}

type Leg = { id: number; kind: "ola" | "uc"; kind_label: string; party: string; state: string; paused: boolean;
  due: string | null; due_label: string; stopped_at: string | null; stop_reason: string | null };

/** r18: the team (OLA) and supplier (underpinning contract) clocks under the SLA: the running legs, else the last. */
function Legs({ legs }: { legs?: Leg[] }) {
  if (!legs?.length) return null;
  return (
    <div className="mt-1 border-t border-[#EEF0F4] pt-0.5">
      {legs.map((l) => {
        const breached = l.state === "breached";
        return (
          <Due key={l.id} label={`${l.kind === "uc" ? "Supplier" : "Team"} ${l.party} · ${l.due_label.toLowerCase()}`} when={l.due}
            title={`${l.kind_label}${l.stop_reason ? ` · stopped: ${l.stop_reason}` : ""}`}
            badge={<SlaBadge due={l.due} done={!!l.stopped_at || breached} failed={breached} doneAt={l.stopped_at} paused={l.paused} />} />
        );
      })}
    </div>
  );
}

export function SlaCard({ t, priorities, canEdit, onPriority }: {
  t: any; priorities: string[]; canEdit: boolean; onPriority: (p: string) => void;
}) {
  const [edit, setEdit] = useState(false);
  const sla = t.sla || {};
  const waiting = changeSlaWaiting(t);
  const paused = !waiting && slaPaused(t);
  return (
    <div className="rounded-xl border border-[#E2E5EC] bg-white p-3">
      <div className="mb-1 flex items-center gap-2">
        <span className="text-[10.5px] font-semibold uppercase tracking-[.07em] text-[#64748B]">SLA</span>
        {sla.policy && <span className="min-w-0 flex-1 truncate text-[11.5px] text-[#64748B]" title={sla.policy}>{sla.policy}</span>}
        {canEdit && priorities.length > 0 && (
          <button onClick={() => setEdit((v) => !v)} aria-label={edit ? "Close" : "Change the SLA deadlines"} title={edit ? "Close" : "Change the deadlines"}
            className="ml-auto grid h-6 w-6 place-items-center rounded text-slate-400 hover:bg-slate-100 hover:text-[var(--color-base)]">
            {edit ? <X size={13} /> : <Pencil size={12} />}
          </button>
        )}
      </div>
      <Due label="First response by" when={t.response_by}
        badge={t.status_category === "Resolved" && !sla.first_responded_on ? <NoResponseBadge t={t} sla={sla} />
          : <SlaBadge due={t.response_by} done={!!sla.first_responded_on || doneRe.test(t.status || "")} doneAt={sla.first_responded_on} waiting={waiting} paused={paused} />} />
      <Due label="Resolution by" when={t.resolution_by}
        badge={sla.cancelled ? <span className="text-xs font-medium text-slate-400">Not applicable</span>
          : <SlaBadge due={t.resolution_by} done={!!sla.resolution_date || /resolved|closed/i.test(t.status || "")} failed={sla.agreement_status === "Failed"} doneAt={sla.resolution_date} waiting={waiting} paused={paused} />} />
      <Legs legs={sla.legs} />
      {waiting && <p className="m-0 mt-1 text-[11.5px] text-[#64748B]">The clock starts once the change is approved.</p>}
      {paused && <p className="m-0 mt-1 text-[11.5px] text-[#64748B]">The SLA clock is paused while this ticket waits (an approval or a waiting status). The deadlines move on by the paused time when work resumes.</p>}
      {edit && (
        <div className="mt-2 space-y-1.5 rounded-lg bg-[#F9FAFC] p-2.5">
          <p className="m-0 text-[11.5px] text-[#64748B]">
            The deadlines come from {sla.policy ? <b>{sla.policy}</b> : "the SLA policy"} and the priority. Pick another priority to re-time them.
          </p>
          <ComboBoxInput ariaLabel="Priority" value={t.priority || ""} allowCustom={false} placeholder="Select a priority"
            options={priorities.map((p) => ({ value: p, label: p }))}
            onChange={(v) => { if (v && v !== t.priority) { onPriority(v); setEdit(false); } }} />
        </div>
      )}
    </div>
  );
}
