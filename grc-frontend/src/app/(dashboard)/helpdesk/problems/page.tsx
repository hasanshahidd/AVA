"use client";

/** Help Desk — Problems: the guided flow page (Log → Investigate → Root cause → Known error → Fix → Close). */
import { Suspense } from "react";
import { Bug } from "lucide-react";
import { Loading } from "../_ui";
import { TicketList } from "../tickets/_list";

export default function HelpDeskProblems() {
  return (
    <Suspense fallback={<Loading what="problems" />}>
      <TicketList proc="problem" icon={Bug} />
    </Suspense>
  );
}
