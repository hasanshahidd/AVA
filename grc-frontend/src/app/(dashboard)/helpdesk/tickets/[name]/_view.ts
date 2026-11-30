// Which tabs and header actions a ticket page shows, per process and state (pure, so it is self-checked in node:
// scripts/ticketView.selfcheck.mjs). Private file: not a route.

export type TabId = "conversation" | "problem" | "rca" | "report" | "change" | "approvals" | "related" | "details" | "activity";

export const TAB_LABEL: Record<TabId, string> = {
  conversation: "Conversation", problem: "Problem record", rca: "Root cause (RCA)", report: "Incident report",
  change: "Change", approvals: "Approvals", related: "Related", details: "Details", activity: "Activity",
};
export const ALL_TABS = Object.keys(TAB_LABEL) as TabId[];

export type ViewTicket = {
  process?: string | null; status_category?: string | null; status?: string | null; priority?: string | null;
  agent?: string | null; team?: string | null; first_responded_on?: string | null;
};

export const processOf = (t: ViewTicket) => (t.process || "incident").toLowerCase();

export function processLabel(p?: string | null): string {
  const v = (p || "incident").toLowerCase();
  return v === "service_request" ? "Service request" : v.charAt(0).toUpperCase() + v.slice(1).replace(/_/g, " ");
}

/** Resolved, closed or cancelled: the work is over. */
export const isFinished = (t: ViewTicket) =>
  (t.status_category || "").toLowerCase() === "resolved" || /^(resolved|closed|cancelled)$/i.test(t.status || "");

/** RCA runs on Problems and declared major incidents; any other incident gets the incident report alone. */
export const hasRca = (t: ViewTicket, isMajor: boolean) => processOf(t) === "problem" || isMajor;

export function ticketTabs(t: ViewTicket, o: { isMajor?: boolean; hasApproval?: boolean } = {}): TabId[] {
  const p = processOf(t);
  const tabs: TabId[] = ["conversation"];
  if (p === "problem") tabs.push("problem");
  // owner #26: the incident report lives in Reports (opened from the header More menu), not in a ticket tab
  if (hasRca(t, !!o.isMajor)) tabs.push("rca");
  if (p === "change") tabs.push("change");
  if (p === "change" || o.hasApproval) tabs.push("approvals");
  tabs.push("related", "details"); // owner #32: system activity is a filter of the one timeline, not a tab
  return tabs;
}

/** A tab from the URL that this ticket does not have falls back to the conversation. */
export const pickTab = (tab: string | null | undefined, tabs: TabId[]): TabId =>
  tabs.includes(tab as TabId) ? (tab as TabId) : "conversation";

export type ActionId =
  | "reply" | "escalate" | "macro" | "convert_problem" | "raise_change" | "declare_major" | "run_rca" | "incident_report";

/** Closed or cancelled: nothing more happens on it except Reopen (where the workflow allows) and reading. */
export const isClosed = (t: ViewTicket) =>
  (t.status_category || "").toLowerCase() === "closed" || /^(closed|cancelled|canceled)$/i.test(t.status || "");

/** The header actions that can actually be used on this process in this state (Resolve / Close / Reopen follow
 *  the server's next_statuses and can_resolve). Finished tickets keep only reading actions (and Reply while
 *  resolved, to talk to the requester); closed or cancelled ones keep none of these. */
export function headerActions(t: ViewTicket, o: { isMajor?: boolean; isChild?: boolean; canEdit?: boolean; canManage?: boolean; rcaApproved?: boolean }): ActionId[] {
  const out: ActionId[] = [];
  const p = processOf(t);
  const open = !isFinished(t);
  if (!isClosed(t)) out.push("reply");
  if (open) out.push("escalate", "macro");
  if (o.canManage && open && p === "incident") out.push("convert_problem");
  if (o.canManage && open && (p === "incident" || p === "problem")) out.push("raise_change");
  if (o.canManage && p === "incident" && open && !o.isMajor && !o.isChild) out.push("declare_major");
  if (o.canEdit && open && hasRca(t, !!o.isMajor)) out.push("run_rca");
  // owner #26: Reports → Incident reports, for a major or P1/P2 incident whose RCA is approved
  if (p === "incident" && (o.isMajor || isP1P2(t)) && o.rcaApproved) out.push("incident_report");
  return out;
}

export const isP1P2 = (t: ViewTicket) => /^P[12]\b/i.test((t.priority || "").trim());

/** Reports → Incident reports pre-filled with this ticket (the Reports builder owns that page). */
export const incidentReportHref = (name: string) => `/helpdesk/reports/incident-reports?ticket=${encodeURIComponent(name)}`;

const NOT_STARTED = ["", "new", "open", "draft", "submitted", "assigned", "pending approval"];

export type NextStep = { title: string; text: string; cta: "assign_me" | "start" | "resolve" | "close" | null; note?: string };

/** owner #24: the stepper's call to action: what happens next on this ticket and who does it. */
export function nextStep(t: ViewTicket, o: { canResolve?: boolean; autoCloseDays?: number | null; fromAlert?: boolean }): NextStep | null {
  if (processOf(t) === "change") return null; // a change moves through its own approval lifecycle (Change tab)
  if (isClosed(t)) return null;
  const alert = o.fromAlert
    ? "This ticket was opened by a monitoring alert: it resolves itself when the alert's recovery arrives (if the integration allows it)."
    : "Nothing resolves this ticket on its own: only tickets opened by a monitoring alert auto-resolve, when the alert recovers.";
  if (isFinished(t)) {
    return {
      title: "Next: Close",
      text: o.autoCloseDays
        ? `It closes automatically after ${o.autoCloseDays} day${o.autoCloseDays === 1 ? "" : "s"} unless the requester replies or reopens it. Close it now once they confirm the fix.`
        : "Close it once the requester confirms the fix. Until then they can reopen it.",
      cta: "close",
    };
  }
  if (!t.agent) {
    return {
      title: "Next: Assign",
      text: t.team
        ? `The ${t.team} team has it, but no person yet. Pick someone in Assignee (right), or take it yourself.`
        : "Pick a team and a person in the Properties panel (right), or take it yourself.",
      cta: "assign_me",
    };
  }
  const label = (t.status || "").toLowerCase();
  if (!t.first_responded_on && NOT_STARTED.includes(label) && (t.status_category || "").toLowerCase() !== "paused") {
    return { title: "Next: Start work", text: "Reply to the requester, or move it to In progress so everyone sees it is being worked.", cta: "start", note: alert };
  }
  return {
    title: "Next: Resolve",
    text: "When the fix is done, click Resolve: you add a resolution code and notes, and the requester is told.",
    cta: o.canResolve ? "resolve" : null, note: alert,
  };
}

export type AiItem = { id: "reply" | "summary" | "resolution" | "rca" | "kb"; label: string; hint: string; disabled?: string };

/** The AI menu: every AI action on the ticket in one place; one that does not apply says why instead of hiding. */
export function aiMenu(t: ViewTicket, o: { isMajor?: boolean; canEdit?: boolean; canResolve?: boolean }): AiItem[] {
  const done = isFinished(t);
  const items: AiItem[] = [
    { id: "reply", label: "Draft a reply", hint: "Searches the knowledge base first and drafts from the best article (cited); with no match, an AI draft.",
      disabled: isClosed(t) ? "This ticket is closed: reopen it to reply." : undefined },
    { id: "summary", label: "Summarise the thread", hint: "A short summary: what is needed, what was done, the next step." },
    { id: "resolution", label: "Suggest a resolution", hint: "Opens Resolve with the AI's resolution code and notes.",
      disabled: done ? "This ticket is already resolved." : !o.canResolve ? "This ticket can't be resolved from here yet." : undefined },
    { id: "rca", label: "Run root-cause analysis", hint: "Collects the evidence and writes a draft RCA for review.",
      disabled: !hasRca(t, !!o.isMajor) ? "Runs on problems and major incidents." : !o.canEdit ? "You need edit rights to run it."
        : done ? "This ticket is finished: reopen it to run a new analysis." : undefined },
    { id: "kb", label: "Draft a knowledge article", hint: "Turns the symptom and resolution into a draft KB article.",
      disabled: done ? undefined : "Available once the ticket is resolved." },
  ];
  return items;
}
