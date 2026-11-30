// Which tabs and header actions a ticket page shows, per process and state (pure, so it is self-checked in node:
// scripts/ticketView.selfcheck.mjs). Private file: not a route.
// rd-rca-kb: RCA per ITIL process (incident / failed change via a Problem) lives in _rca_rules.ts
import type { RcaRules } from "./_rca_rules"; // type-only: the node self-check runs this file without a bundler

export type TabId = "conversation" | "problem" | "rca" | "report" | "change" | "approvals" | "related" | "details" | "activity";

export const TAB_LABEL: Record<TabId, string> = {
  conversation: "Conversation", problem: "Problem record", rca: "Root cause (RCA)", report: "Incident report",
  change: "Change", approvals: "Approvals", related: "Related", details: "Details", activity: "Activity",
};
export const ALL_TABS = Object.keys(TAB_LABEL) as TabId[];

export type ViewTicket = { process?: string | null; status_category?: string | null; status?: string | null };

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

/** RCA runs on Problems and declared major incidents; any other incident gets the incident report alone. */
export const hasRca = (t: ViewTicket, isMajor: boolean) => processOf(t) === "problem" || isMajor;

export function ticketTabs(t: ViewTicket, o: { isMajor?: boolean; hasApproval?: boolean; rcaTab?: boolean } = {}): TabId[] {
  const p = processOf(t);
  const tabs: TabId[] = ["conversation"];
  if (p === "problem") tabs.push("problem");
  if (hasRca(t, !!o.isMajor) || o.rcaTab) tabs.push("rca"); // rcaTab: the linked problem's RCA (rd-rca-kb)
  else if (p === "incident") tabs.push("report");
  if (p === "change") tabs.push("change");
  if (p === "change" || o.hasApproval) tabs.push("approvals");
  tabs.push("related", "details", "activity");
  return tabs;
}

/** A tab from the URL that this ticket does not have falls back to the conversation. */
export const pickTab = (tab: string | null | undefined, tabs: TabId[]): TabId =>
  tabs.includes(tab as TabId) ? (tab as TabId) : "conversation";

export type ActionId = "declare_major" | "run_rca" | "find_root_cause" | "incident_report";

/** The process-specific header actions (Reply / Resolve / Escalate / Convert have their own rules in their components). */
export function headerActions(t: ViewTicket, o: { isMajor?: boolean; isChild?: boolean; canEdit?: boolean; canManage?: boolean; rcaApproved?: boolean; rca?: RcaRules }): ActionId[] {
  const out: ActionId[] = [];
  const open = !isFinished(t);
  if (o.canManage && processOf(t) === "incident" && open && !o.isMajor && !o.isChild) out.push("declare_major");
  if (o.canEdit && hasRca(t, !!o.isMajor) && !isEnded(t)) out.push("run_rca"); // closed / cancelled: view only
  if (o.canManage && o.rca?.find && (processOf(t) === "change" || o.rca.tab)) out.push("find_root_cause"); // rd-rca-kb
  if ((hasRca(t, !!o.isMajor) && o.rcaApproved) || (processOf(t) === "incident" && o.rca?.tab)) out.push("incident_report");
  return out;
}

export type AiItem = { id: "reply" | "summary" | "resolution" | "rca" | "kb"; label: string; hint: string; disabled?: string };

/** The AI menu: every AI action on the ticket in one place; one that does not apply says why instead of hiding. */
export function aiMenu(t: ViewTicket, o: { isMajor?: boolean; canEdit?: boolean; canResolve?: boolean; canManage?: boolean; rca?: RcaRules }): AiItem[] {
  const done = isFinished(t);
  const via = o.rca?.mode === "problem"; // rd-rca-kb: found through a Problem
  const rcaOff = o.rca?.mode === "none" ? o.rca.why! : via ? (o.rca!.why ?? (!o.canManage ? "You need problem-management rights to raise or link a problem." : undefined))
    : !hasRca(t, !!o.isMajor) ? "Runs on problems and major incidents." : isEnded(t) ? "This ticket is closed or cancelled: you can view its RCA, not run a new one."
      : !o.canEdit ? "You need edit rights to run it." : undefined;
  const items: AiItem[] = [
    { id: "reply", label: "Suggest a reply", hint: "Drafts a reply from your knowledge base into the reply box." },
    { id: "summary", label: "Summarise the thread", hint: "A short summary: what is needed, done so far, next step." },
    { id: "resolution", label: "Suggest a resolution", hint: "Opens Resolve with the AI's resolution code and notes.",
      disabled: done ? "This ticket is already resolved." : !o.canResolve ? "This ticket can't be resolved from here yet." : undefined },
    via && !o.rca!.find && o.rca!.tab ? { id: "rca", label: "View root cause", hint: "Opens the root cause analysis of the problem that covers this ticket." }
      : via ? { id: "rca", label: "Find root cause", hint: "Raises a problem from this ticket (or links an open one) and runs the RCA on it.", disabled: rcaOff }
        : { id: "rca", label: "Run root-cause analysis", hint: "Collects the evidence and writes a draft RCA for review.", disabled: rcaOff },
    { id: "kb", label: "Draft a knowledge article", hint: "Turns the symptom and resolution into a draft KB article.",
      disabled: done ? undefined : "Available once the ticket is resolved." },
  ];
  return items;
}
