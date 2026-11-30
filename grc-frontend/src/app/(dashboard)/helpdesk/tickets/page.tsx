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
      <TicketList icon={Ticket} how={<>
        Every ticket from every process and department, most recently updated first. The tabs split it by process; Status,
        Priority, Assignee and SLA narrow it, and <b>More filters</b> adds team, source, location, tag and major incidents
        (each active one shows as a chip you can remove). Every filter is kept in the page address, so Back, bookmarks and
        shared links show the same list; <b>Save view</b> stores the current filters for one-click reuse. Tick rows (or the
        box in the table header for the whole page) to change status, priority, team or assignee, or reply, in one go.
        Opened from a dashboard number, the list applies that card&apos;s exact rule (shown as chips), its total equals the
        number you clicked, and the back button returns to the same dashboard view.
      </>} />
    </Suspense>
  );
}
