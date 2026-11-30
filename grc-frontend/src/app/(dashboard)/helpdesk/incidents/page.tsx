"use client";

/** Help Desk — Incidents: the guided flow page (Raise → Assign → Work → Resolve → Close) over the shared list. */
import { Suspense } from "react";
import { AlertCircle } from "lucide-react";
import { Loading } from "../_ui";
import { TicketList } from "../tickets/_list";

export default function HelpDeskIncidents() {
  return (
    <Suspense fallback={<Loading what="incidents" />}>
      <TicketList proc="incident" icon={AlertCircle} />
    </Suspense>
  );
}
