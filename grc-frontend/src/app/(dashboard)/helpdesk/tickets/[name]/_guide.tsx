"use client";

/** "How this works" note for the ticket page (kept out of page.tsx so that file's diff stays one line). */
import { HowThisWorks } from "../../_how";

export function TicketHowTo() {
  return (
    <div className="mt-2">
      <HowThisWorks id="ticket-detail">
        Work the ticket from top to bottom. The grey toolbar edits status, priority, type, department, team and assignee, and
        each change saves the moment you pick it. <b>Reply</b> sends a message to the requester (by email when that is switched
        on); <b>Internal note</b> is seen by agents only. When the work is done, use <b>Resolve</b>: a resolution code and notes
        are required, and the SLA clock stops. <b>Escalate</b>, macros and the Convert buttons are in the same header row. The right-hand
        column shows the SLA due times, related tickets, watchers and time spent; the Activity tab lists every change made.
      </HowThisWorks>
    </div>
  );
}
