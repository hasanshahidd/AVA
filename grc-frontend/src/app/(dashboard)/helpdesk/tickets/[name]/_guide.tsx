"use client";

/** "How this works" note for the ticket page (kept out of page.tsx so that file's diff stays one line). */
import { HowThisWorks } from "../../_how";

export function TicketHowTo() {
  return (
    <div>
      <HowThisWorks id="ticket-detail">
        The header shows where the ticket stands (status, priority, SLA) and the actions that fit this kind of ticket:
        <b> Reply</b>, <b>Resolve</b> (a resolution code and notes are required, and the SLA clock stops), <b>Escalate</b>, and
        for incidents <b>Declare major incident</b>, <b>Convert to problem</b> and <b>Raise change</b>. Every AI action is in the
        <b> AI</b> menu: suggest a reply, summarise the thread, suggest a resolution, run the root-cause analysis and draft a
        knowledge article. The tabs below hold only what applies: the conversation, the problem record and its root cause
        (Run → review → Approve → Incident report), the change and its approvals, related records, details and the activity
        log. The right-hand column edits status, priority, type, department, team and assignee (each change saves the
        moment you pick it) and shows the SLA deadlines, the affected CI, knowledge and contract cover.
      </HowThisWorks>
    </div>
  );
}
