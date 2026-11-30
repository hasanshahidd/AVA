"use client";

/** Help Desk — Incidents: the guided flow page (Raise → Assign → Work → Resolve → Close) over the shared list. */
import { Suspense } from "react";
import { AlertCircle } from "lucide-react";
import { Loading } from "../_ui";
import { TicketList } from "../tickets/_list";

export default function HelpDeskIncidents() {
  return (
    <Suspense fallback={<Loading what="incidents" />}>
      <TicketList proc="incident" icon={AlertCircle} how={<>
        An incident is something that used to work and now doesn&apos;t. <b>New incident</b> asks what happened (the AI
        fills the form from your words, knowledge base first), shows a review, then says what happens next. Impact ×
        urgency sets the priority and the SLA clock; it is routed to the team and auto-assigned when the team has
        agents. The tiles count what needs you: <b>Needs action</b> (unassigned or SLA at risk) comes first, and a click
        shows exactly those rows. Each row says its next step and who does it; the ticket page has the button.
      </>} />
    </Suspense>
  );
}
