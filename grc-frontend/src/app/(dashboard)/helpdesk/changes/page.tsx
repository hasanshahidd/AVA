"use client";

/** Help Desk — Changes: the guided flow page (Draft → Assess risk → Authorise → Schedule → Implement → Review →
 *  Close) over the shared list, with Calendar and Releases as tabs. Each row's menu offers the allowed next steps. */
import { Suspense } from "react";
import { GitPullRequest } from "lucide-react";
import { Loading } from "../_ui";
import { TicketList } from "../tickets/_list";
import { ChangesNav } from "./_nav";

export default function HelpDeskChanges() {
  return (
    <Suspense fallback={<Loading what="changes" />}>
      <TicketList proc="change" icon={GitPullRequest} nav={<ChangesNav />} how={<>
        A change is a planned modification, approved before it is done and reviewed after. <b>New change</b> starts a
        draft: write the plan, check the AI risk assessment, then Submit for approval. The approvers (CAB) are named on the
        change and in their My Approvals; whoever raised it cannot approve it. Once approved, schedule the window (it shows
        on the <b>Calendar</b> tab with clashes flagged), implement, record the post-implementation review and close.
        <b> Releases</b> groups changes that ship together. Each row&apos;s menu offers only the next allowed steps.
      </>} />
    </Suspense>
  );
}
