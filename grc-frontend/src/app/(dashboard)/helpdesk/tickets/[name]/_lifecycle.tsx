"use client";

// Where this ticket is in its life — derived only from real ticket data. Done-ness comes from
// the status CATEGORY (Open / Paused / Resolved; status labels are tenant-configurable), the
// assignment, recorded timestamps and, for Changes, the approval state. SLA due times show on
// the step they gate. Private file: not a route.
import { Check, X } from "lucide-react";
import { changeSlaWaiting, utcDate } from "../../_ui";
import { fmtDateTime, toDate } from "../../_dates";

export type LifecycleTicket = {
  process?: string | null;
  status?: string | null;
  status_category?: string | null;
  agent?: string | null;
  team?: string | null;
  contact?: string | null;
  raised_by?: string | null;
  created?: string | null;
  first_responded_on?: string | null;
  resolution_date?: string | null;
  response_by?: string | null;
  resolution_by?: string | null;
  approval_state?: string | null;
  approved_by?: string | null;
  approved_at?: string | null;
  sla?: { cancelled?: boolean } | null;  // r9: ended as Cancelled / Rejected (sla_state.is_cancelled)
};

type Stage = {
  key: string;
  label: string;
  done: boolean;
  warn?: boolean;            // on hold / rejected — amber instead of blue
  ended?: boolean;           // r9: Cancelled / Rejected — the ticket ended here without being resolved
  active?: boolean;          // the step the ticket is in right now (its status says so)
  detail?: string | null;    // who / when
  dueLabel?: string | null;  // SLA target still pending on this step
  dueIso?: string | null;
};

const when = (iso?: string | null): string | null => {
  return toDate(iso) ? fmtDateTime(iso) : null;
};

export function ticketStages(t: LifecycleTicket): Stage[] {
  const category = (t.status_category || "").toLowerCase();
  const label = (t.status || "").toLowerCase();
  const resolved = category === "resolved";
  const closed = resolved && label === "closed";
  const cancelled = resolved && !!t.sla?.cancelled;
  const paused = category === "paused";
  const isChange = t.process === "change";
  const approval = (t.approval_state || "").toLowerCase();
  // Work has started once a reply is recorded or the status moved past a not-yet-worked state;
  // a Change only starts once it is approved. "Assigned" only says who owns it.
  const NOT_STARTED = ["", "new", "open", "draft", "submitted", "assigned", "pending approval"];
  const started = resolved || paused
    || ((!!t.first_responded_on || !NOT_STARTED.includes(label)) && (!isChange || approval === "approved"));

  // Same rule as the SLA panel: a Change's SLA clock hasn't started before implementation.
  const slaRunning = !changeSlaWaiting(t);

  const APPROVAL_TEXT: Record<string, string> = {
    pending_approval: "Waiting for approval",
    rejected: "Rejected by the approver",
  };
  const second: Stage = isChange
    ? {
        key: "approval",
        label: approval === "rejected" ? "Rejected" : "Approved",
        done: approval === "approved",
        warn: approval === "rejected",
        detail: approval === "approved"
          ? [t.approved_by, when(t.approved_at)].filter(Boolean).join(" · ") || "Approved"
          : APPROVAL_TEXT[approval] || (approval ? approval.replace(/_/g, " ") : "Not yet submitted for approval"),
      }
    : {
        key: "assigned",
        label: "Assigned",
        done: !!(t.agent || t.team),
        detail: t.agent || t.team || (started ? "Not assigned" : "Not yet assigned — routes by department"),
      };

  const progress: Stage = {
    key: "progress",
    label: paused ? "On hold" : "In progress",
    // a working / on-hold ticket IS in this step (current), not past it; a cancelled one only if it was worked
    done: cancelled ? !!t.first_responded_on : resolved,
    active: started && !resolved,
    warn: paused,
    detail: t.first_responded_on ? `First reply ${when(t.first_responded_on)}` : null,
    ...(slaRunning && !t.first_responded_on && !resolved && t.response_by
      ? { dueLabel: `Reply due ${when(t.response_by)}`, dueIso: t.response_by } : {}),
  };
  const raised: Stage = { key: "raised", label: "Raised", done: true, detail: [t.contact || t.raised_by, when(t.created)].filter(Boolean).join(" · ") || null };
  // r9: Cancelled / Rejected is its own end state, never "Resolved ✓" (no resolution, no Closed step)
  if (cancelled) {
    return [raised, second, progress,
      { key: "ended", label: t.status || "Cancelled", done: true, warn: true, ended: true, detail: when(t.resolution_date) }];
  }

  return [
    raised,
    second,
    progress,
    {
      key: "resolved",
      label: "Resolved",
      done: resolved,
      detail: resolved ? when(t.resolution_date) : null,
      ...(slaRunning && !resolved && t.resolution_by
        ? { dueLabel: `Resolve by ${when(t.resolution_by)}`, dueIso: t.resolution_by } : {}),
    },
    { key: "closed", label: "Closed", done: closed },
  ];
}

/** Response SLA of a finished ticket nobody replied to (cancelled / closed unanswered): not met
 *  when the reply deadline passed before it finished (sla.py: response_by < resolution time),
 *  otherwise not applicable. Never "Met" — no response was given. */
export function NoResponseBadge({ t, sla }: { t: { response_by?: string | null }; sla: { resolution_date?: string | null } }) {
  const missed = !!t.response_by && !!sla.resolution_date && utcDate(sla.resolution_date) > utcDate(t.response_by);
  return missed
    ? <span className="text-xs font-medium text-red-600">Not met</span>
    : <span className="text-xs font-medium text-slate-400">Not applicable</span>;
}

export function TicketLifecycle({ t }: { t: LifecycleTicket }) {
  const stages = ticketStages(t);
  // Current = the step the status puts the ticket in, else the step after the furthest one
  // reached; earlier undone steps were skipped (e.g. worked without an assignee), not "current".
  const lastDone = stages.reduce((m, s, i) => (s.done ? i : m), -1);
  const active = stages.findIndex((s) => s.active);
  const current = active >= 0 ? active : lastDone + 1 < stages.length ? lastDone + 1 : -1;
  const reach = Math.max(lastDone, current);
  const now = Date.now();
  return (
    <ol aria-label="Ticket lifecycle" className="m-0 grid list-none rounded-xl border border-slate-200 bg-white px-2 py-3"
      style={{ gridTemplateColumns: `repeat(${stages.length}, minmax(0, 1fr))` }}>
      {stages.map((s, i) => {
        const isCurrent = i === current;
        const skipped = !s.done && i < reach && !isCurrent;
        const reached = s.done || isCurrent;
        const circle = s.warn && reached
          ? "bg-amber-500 text-white"
          : s.done ? "bg-[#005B96] text-white"
            : isCurrent ? "border-2 border-[#005B96] bg-white text-[#005B96]"
              : skipped ? "border border-dashed border-slate-300 bg-slate-50 text-slate-400"
                : "border border-slate-300 bg-white text-slate-400";
        const overdue = !!s.dueIso && utcDate(s.dueIso).getTime() < now;
        return (
          <li key={s.key} aria-current={isCurrent ? "step" : undefined} className="relative flex min-w-0 flex-col items-center px-1.5 text-center">
            {i > 0 && (
              <span aria-hidden className={`absolute -left-1/2 top-3 h-0.5 w-full -translate-y-1/2 ${i <= reach ? "bg-[#005B96]" : "bg-slate-200"}`} />
            )}
            <span className={`relative z-10 grid h-6 w-6 place-items-center rounded-full text-[11px] font-semibold ${circle}`}>
              {s.ended ? <X size={13} strokeWidth={3} /> : s.done ? <Check size={13} strokeWidth={3} /> : skipped ? "–" : i + 1}
            </span>
            <span className={`mt-1.5 text-[12px] font-semibold ${reached ? "text-[#0F172A]" : "text-slate-400"}`}>{s.label}</span>
            {s.detail && <span className="mt-0.5 break-words text-[11px] leading-snug text-slate-500">{s.detail}</span>}
            {s.dueLabel && (
              <span className={`mt-0.5 break-words text-[11px] font-medium leading-snug ${overdue ? "text-rose-600" : "text-amber-700"}`}>
                {overdue ? `Overdue · ${s.dueLabel.replace(/^Reply due |^Resolve by /, "was due ")}` : s.dueLabel}
              </span>
            )}
          </li>
        );
      })}
    </ol>
  );
}
