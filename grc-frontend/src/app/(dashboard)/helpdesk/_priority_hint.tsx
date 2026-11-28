"use client";

/**
 * The priority (P1 – Critical … P5 – Planning) and SLA targets a new ticket with
 * this impact × urgency will get — the same matrix and SLA engine the backend uses
 * on create (GET /helpdesk/priority-preview), so the portal and Settings → SLA
 * always show the same words and times. Renders nothing until there is an answer.
 */
import { useHd } from "./_ui";

type Preview = { priority: string | null; hint: string | null; response: string | null; resolution: string | null; window: string | null };

export function PriorityHint({ impact, urgency, process }: { impact: string; urgency: string; process: string }) {
  const { data } = useHd<Preview>(
    `/helpdesk/priority-preview?impact=${encodeURIComponent(impact)}&urgency=${encodeURIComponent(urgency)}&process=${encodeURIComponent(process)}`,
  );
  if (!data?.priority) return null;
  const times = [data.response && `respond within ${data.response}`, data.resolution && `resolve within ${data.resolution}`]
    .filter(Boolean).join(" and ");
  return (
    <p className="mt-1.5 text-[12px] text-[#64748B]" aria-live="polite">
      Logged as <b className="font-semibold text-[#334155]">{data.priority}</b>{data.hint ? `: ${data.hint}` : ""}.
      {times ? ` We aim to ${times} (${data.window}).` : ""}
    </p>
  );
}
