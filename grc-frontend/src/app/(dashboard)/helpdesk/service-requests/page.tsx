"use client";

/** Help Desk — Service requests: the guided flow page (Request → Approve → Fulfil → Confirm → Close). */
import { Suspense } from "react";
import { ClipboardList } from "lucide-react";
import { Loading } from "../_ui";
import { TicketList } from "../tickets/_list";

export default function HelpDeskServiceRequests() {
  return (
    <Suspense fallback={<Loading what="service requests" />}>
      <TicketList proc="service_request" icon={ClipboardList} how={<>
        A service request is a standard ask from the catalogue: access, hardware, onboarding. Requesters pick an item in
        the portal, or an agent uses <b>New service request</b>. Items that need sign-off wait for the named approver
        (they decide in My Approvals); the rest go straight to the fulfilment team. <b>Awaiting approval</b> is the
        approver&apos;s move; <b>Needs action</b> is yours (ready but unassigned, or the SLA is at risk).
      </>} />
    </Suspense>
  );
}
