"use client";

/** Help Desk — All tickets: every process and department in one list (tickets/_list.tsx). The process pages
 *  (Incidents, Service requests, Problems, Changes) are the guided flows over the same list. */
import { Suspense } from "react";
import { Ticket } from "lucide-react";
import { Loading } from "../_ui";
import { TicketList } from "./_list";

export default function HelpDeskTicketsPage() {
  return (
    <Suspense fallback={<Loading what="tickets" />}>
      <TicketList icon={Ticket} />
    </Suspense>
  );
}
