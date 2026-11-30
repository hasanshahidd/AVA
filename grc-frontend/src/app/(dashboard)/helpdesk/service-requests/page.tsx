"use client";

/** Help Desk — Service requests: the guided flow page (Request → Approve → Fulfil → Confirm → Close). */
import { Suspense } from "react";
import { ClipboardList } from "lucide-react";
import { Loading } from "../_ui";
import { TicketList } from "../tickets/_list";

export default function HelpDeskServiceRequests() {
  return (
    <Suspense fallback={<Loading what="service requests" />}>
      <TicketList proc="service_request" icon={ClipboardList} />
    </Suspense>
  );
}
