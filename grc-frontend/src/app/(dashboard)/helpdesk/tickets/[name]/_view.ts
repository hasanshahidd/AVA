// Which tabs and header actions a ticket page shows, per process and state (pure, so it is self-checked in node:
// scripts/ticketView.selfcheck.mjs). Private file: not a route.
// rd-rca-kb: RCA per ITIL process (incident / failed change via a Problem) lives in _rca_rules.ts
import type { RcaRules } from "./_rca_rules"; // type-only: the node self-check runs this file without a bundler

export type TabId = "conversation" | "work" | "problem" | "rca" | "report" | "change" | "approvals" | "related" | "details" | "activity";

export const TAB_LABEL: Record<TabId, string> = {
  // r14: one tab set for every process; a change's numbered steps and a request's fulfilment are its "Work"
  conversation: "Conversation", work: "Work", problem: "Problem record", rca: "Root cause", report: "Incident report",
  change: "Work", approvals: "Approvals",
  related: "Related", details: "Details", activity: "Activity",
};

/** owner F5: one line under each tab saying what it holds (no tab repeats another's fields). */
export const TAB_SUB: Record<TabId, string> = {
  conversation: "Talk to the requester and keep working notes (Work step).",
  work: "The fulfilment tasks, who owns each and what is done; the approval when the item needs one.",
  problem: "The official problem record: root cause, workaround, permanent fix and known error.",
  rca: "Find why it happened; the approved cause fills the resolution and the knowledge article.",
  report: "Lives in Reports; this opens it for this ticket.",
  change: "Plan, risk, CAB approval, schedule, implementation, review and close, one numbered step at a time.",
  approvals: "Who has to approve, in which order, and how each one voted.",
  related: "Linked tickets, problem, change.",
  details: "Every field.",
  activity: "Who changed what and when: status, assignment and SLA events.",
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

/** Closed or cancelled / rejected: an RCA can be viewed, not started (same rule as _rca_rules.isEnded). */
const isEnded = (t: ViewTicket) => /^(closed|cancelled|canceled|rejected)$/i.test((t.status || "").trim());

/** qa5: a closed, cancelled or rejected ticket (a change also by its approval state) takes no new assignee. */
export const assignLocked = (t: { status?: string | null; approval_state?: string | null }) =>
  isEnded(t) || /^(closed|cancelled|rejected)$/i.test((t.approval_state || "").trim());

/** RCA runs on Problems and on every incident (owner 30 Nov); a failed change reaches it through a Problem.
 *  `isMajor` is kept for callers: a major incident is an incident. */
export const hasRca = (t: ViewTicket, isMajor: boolean) => processOf(t) === "problem" || processOf(t) === "incident";

export function ticketTabs(t: ViewTicket, o: { isMajor?: boolean; hasApproval?: boolean; rcaTab?: boolean } = {}): TabId[] {
  const p = processOf(t);
  // r14 (owner, #82): the SAME tabs for every process, Conversation first; a problem's record is in Root cause
  if (p === "problem") return ["conversation", "rca", "related", "details"];
  const tabs: TabId[] = ["conversation"];
  if (p === "service_request") tabs.push("work"); // r14: the fulfilment checklist (and its approval)
  // owner #26: the incident report lives in Reports (opened from the header More menu), not in a ticket tab
  if (hasRca(t, !!o.isMajor) || o.rcaTab) tabs.push("rca"); // rcaTab: the linked problem's RCA (rd-rca-kb)
  // owner 30 Nov: a change's plan, AI risk, CAB approval, schedule and release are numbered steps in the main
  // column (Change steps), not the rail
  if (p === "change") tabs.push("change");
  else if (o.hasApproval && p !== "service_request") tabs.push("approvals");
  tabs.push("related", "details"); // owner #32: system activity is a filter of the one timeline, not a tab
  return tabs;
}

/** A tab from the URL that this ticket does not have falls back to its first tab; the old ?tab=problem opens the
 *  Root cause tab that holds the problem record now. */
export const pickTab = (tab: string | null | undefined, tabs: TabId[]): TabId => {
  const want = tab === "problem" ? "rca" : tab === "approvals" && !tabs.includes("approvals") ? "work" : tab;
  return tabs.includes(want as TabId) ? (want as TabId) : tabs[0];
};

/** A tab's label on this ticket (an incident's root cause is its own RCA too). */
export const tabLabel = (k: TabId, _t: ViewTicket) => TAB_LABEL[k];

export type ActionId =
  | "reply" | "escalate" | "macro" | "convert_problem" | "raise_change" | "declare_major" | "run_rca" | "find_root_cause" | "incident_report";

/** Closed or cancelled: nothing more happens on it except Reopen (where the workflow allows) and reading. */
export const isClosed = (t: ViewTicket) =>
  (t.status_category || "").toLowerCase() === "closed" || /^(closed|cancelled|canceled)$/i.test(t.status || "");

/** The header actions that can actually be used on this process in this state (Resolve / Close / Reopen follow
 *  the server's next_statuses and can_resolve). Finished tickets keep only reading actions (and Reply while
 *  resolved, to talk to the requester); closed or cancelled ones keep none of these. */
export function headerActions(t: ViewTicket, o: { isMajor?: boolean; isChild?: boolean; canEdit?: boolean; canManage?: boolean; rcaApproved?: boolean; rca?: RcaRules }): ActionId[] {
  const out: ActionId[] = [];
  const p = processOf(t);
  const open = !isFinished(t);
  if (!isClosed(t)) out.push("reply");
  if (open) out.push("escalate", "macro");
  if (o.canManage && open && p === "incident") out.push("convert_problem");
  if (o.canManage && open && (p === "incident" || p === "problem")) out.push("raise_change");
  if (o.canManage && p === "incident" && open && !o.isMajor && !o.isChild) out.push("declare_major");
  if (o.canEdit && p === "problem" && !isEnded(t)) out.push("run_rca"); // closed / cancelled: view only
  // "Find root cause": on an incident it opens Root cause and runs the analysis on the incident itself;
  // on a failed change it raises the problem that analyses it (rd-rca-kb)
  if (p === "incident" ? o.canEdit && !isEnded(t) : o.canManage && !!o.rca?.find && p === "change") out.push("find_root_cause");
  // one link to Reports → Incident reports, per rd-rca-kb's rule
  if ((hasRca(t, !!o.isMajor) && o.rcaApproved) || (p === "incident" && o.rca?.tab)) out.push("incident_report");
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

export type AiItem = { id: "reply" | "summary" | "resolution" | "rca" | "fill_record" | "kb"; label: string; hint: string; disabled?: string };

/** The AI menu: every AI action on the ticket in one place; one that does not apply says why instead of hiding. */
export function aiMenu(t: ViewTicket, o: { isMajor?: boolean; canEdit?: boolean; canResolve?: boolean; canManage?: boolean; rca?: RcaRules }): AiItem[] {
  const done = isFinished(t);
  const via = o.rca?.mode === "problem"; // rd-rca-kb: found through a Problem
  const rcaOff = o.rca?.mode === "none" ? o.rca.why! : via ? (o.rca!.why ?? (!o.canManage ? "You need problem-management rights to raise or link a problem." : undefined))
    : !hasRca(t, !!o.isMajor) ? "Runs on problems and major incidents." : isEnded(t) ? "This ticket is closed or cancelled: you can view its RCA, not run a new one."
      : !o.canEdit ? "You need edit rights to run it." : undefined;
  if (processOf(t) === "problem") {
    // owner G2: a problem has no requester to reply to; its AI works on the investigation
    const off = isEnded(t) ? "This problem is closed or cancelled." : !o.canManage ? "You need problem-management rights." : undefined;
    return [
      isEnded(t) ? { id: "rca", label: "View root cause", hint: "Closed or cancelled: opens its analysis and record to read." }
        : { id: "rca", label: "Run root-cause analysis", hint: "Reads the linked incidents, alerts and changes and drafts the cause for you to approve.", disabled: rcaOff },
      { id: "fill_record", label: "Fill problem record from linked incidents", hint: "Suggests the symptom and workaround from the linked incidents, their notes and the approved RCA.", disabled: off },
      { id: "summary", label: "Summarise linked incidents", hint: "Who is affected, how often, and the latest updates across the linked incidents (knowledge base not used)." },
      { id: "kb", label: "Draft a knowledge article", hint: "Turns the symptom, workaround and fix into a draft KB article.",
        disabled: done ? undefined : "Available once the problem is resolved." },
    ];
  }
  const items: AiItem[] = [
    { id: "reply", label: "Draft a reply", hint: "Searches the knowledge base first and drafts from the best article (cited); with no match, an AI draft.",
      disabled: isClosed(t) ? "This ticket is closed: reopen it to reply." : undefined },
    { id: "summary", label: "Summarise the thread", hint: "From the description, replies and internal notes (knowledge base not used): what they need, what's been done, the next step." },
    { id: "resolution", label: "Suggest a resolution", hint: "Opens Resolve with the AI's resolution code and notes.",
      disabled: done ? "This ticket is already resolved." : !o.canResolve ? "This ticket can't be resolved from here yet." : undefined },
    via && !o.rca!.find && o.rca!.tab ? { id: "rca", label: "View root cause", hint: "Opens the root cause analysis of the problem that covers this ticket." }
      : via ? { id: "rca", label: "Find root cause", hint: "Raises a problem from this ticket (or links an open one) and runs the RCA on it.", disabled: rcaOff }
        : hasRca(t, !!o.isMajor) && isEnded(t) ? { id: "rca", label: "View root cause", hint: "Closed or cancelled: opens its analysis to read; a new one can't start." }
          : { id: "rca", label: "Run root-cause analysis", hint: "Runs the AI analysis on this ticket itself: evidence, likely cause and fix, for you to approve.", disabled: rcaOff },
    { id: "kb", label: "Draft a knowledge article", hint: "Turns the symptom and resolution into a draft KB article.",
      disabled: done ? undefined : "Available once the ticket is resolved." },
  ];
  return items;
}
