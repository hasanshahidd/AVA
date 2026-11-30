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
      <TicketList proc="change" icon={GitPullRequest} nav={<ChangesNav />} />
    </Suspense>
  );
}
