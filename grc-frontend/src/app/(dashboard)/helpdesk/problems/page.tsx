"use client";

/** Help Desk — Problems: the guided flow page (Log → Investigate → Root cause → Known error → Fix → Close). */
import { Suspense } from "react";
import { Bug } from "lucide-react";
import { Loading } from "../_ui";
import { TicketList } from "../tickets/_list";

export default function HelpDeskProblems() {
  return (
    <Suspense fallback={<Loading what="problems" />}>
      <TicketList proc="problem" icon={Bug} how={<>
        A problem is the cause behind one or more incidents. Raise one with <b>New problem</b> (or Track as a problem from
        an incident&apos;s Root cause tab), link the incidents it explains, then open its <b>Root cause</b> tab: ① the AI
        analyses the evidence, ② you approve it, ③ the approved cause fills the problem record, where you add the
        workaround (a known error) and raise the change that fixes it. <b>Edit</b> on a row changes impact, urgency and
        linked incidents without leaving the list.
      </>} />
    </Suspense>
  );
}
