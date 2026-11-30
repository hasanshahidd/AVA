"use client";

// The ticket's stepper moved to _flow.tsx (the guided process flow, ../../_flows.ts); this file keeps the SLA card's
// "no response" badge. Private file: not a route.
import { utcDate } from "../../_ui";

/** Response SLA of a finished ticket nobody replied to (cancelled / closed unanswered): not met
 *  when the reply deadline passed before it finished (sla.py: response_by < resolution time),
 *  otherwise not applicable. Never "Met" — no response was given. */
export function NoResponseBadge({ t, sla }: { t: { response_by?: string | null }; sla: { resolution_date?: string | null; cancelled_on?: string | null } }) {
  const ended = sla.resolution_date || sla.cancelled_on;  // r10: a cancelled ticket ended without a resolution date
  const missed = !!t.response_by && !!ended && utcDate(ended) > utcDate(t.response_by);
  return missed
    ? <span className="text-xs font-medium text-red-600">Not met</span>
    : <span className="text-xs font-medium text-slate-400">Not applicable</span>;
}
