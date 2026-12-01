// The guided flow of each ITIL process (owner, 30 Nov: "no idea what to do and how"): its steps, WHO acts at each
// step and WHAT they do, where a ticket is now and what happens next, and the list-page stages ("Needs action"
// first) whose counts drill into exactly those rows. Pure, so scripts/helpdesk-flows.selfcheck.mjs tests it.
// Private file: not a route.
import { isClosed, isFinished, nextStep, processOf, type ViewTicket } from "./tickets/[name]/_view";
import { rcaRules } from "./tickets/[name]/_rca_rules";

export type Proc = "incident" | "problem" | "change" | "service_request";
export const PROCS: Proc[] = ["incident", "service_request", "problem", "change"];

export type StepDef = { key: string; label: string; who: string; what: string };
export type FlowDef = {
  noun: string; plural: string; href: string; endpoint: string;
  /** One sentence: what this process is for (the list page header). */
  what: string;
  /** Shown on the wizard's review step: what happens right after Create. */
  afterCreate: string;
  steps: StepDef[];
};

const s = (key: string, label: string, who: string, what: string): StepDef => ({ key, label, who, what });

export const FLOWS: Record<Proc, FlowDef> = {
  incident: {
    noun: "incident", plural: "Incidents", href: "/helpdesk/incidents", endpoint: "/helpdesk/incidents",
    what: "Something that worked is broken or degraded. Restore the service fast; the cause is a problem's job.",
    afterCreate: "The priority comes from impact × urgency and starts the SLA clock. It is routed to the team (auto-assigned to an agent when the team has one), and the requester is told.",
    steps: [
      s("raise", "Raise", "Requester or agent", "Logged with impact and urgency: the priority and SLA follow from them."),
      s("assign", "Assign", "Service desk / team lead", "Pick the team and the person who will work it, or take it yourself."),
      s("work", "Work", "Assigned agent", "Reply to the requester or move it to In progress so everyone sees it is being worked."),
      s("resolve", "Resolve", "Assigned agent", "When the fix is done, click Resolve: add a resolution code and notes; the requester is told."),
      s("close", "Close", "Requester (or auto-close)", "Closes once the requester confirms the fix, or automatically after the wait."),
    ],
  },
  service_request: {
    noun: "service request", plural: "Service requests", href: "/helpdesk/service-requests", endpoint: "/helpdesk/service-requests",
    what: "A standard ask from the catalogue (access, hardware, onboarding): nothing is broken, someone needs something.",
    afterCreate: "If the catalogue item needs sign-off it waits for the approver first; otherwise it goes straight to the fulfilment team. The requester can follow it in My requests.",
    steps: [
      s("request", "Submitted", "Requester", "Picked from the service catalogue in the portal, or raised by an agent."),
      s("approve", "Approval", "Named approver", "Items that need sign-off wait here for the approver (My approvals); others skip this step."),
      s("fulfil", "Fulfilment", "Fulfilment team", "Work through the fulfilment tasks (Work tab), then Resolve."),
      s("confirm", "Confirm", "Requester", "The requester confirms it is done; otherwise it closes automatically after the wait."),
      s("close", "Closed", "Agent (or auto-close)", "Closed: the request is complete."),
    ],
  },
  problem: {
    noun: "problem", plural: "Problems", href: "/helpdesk/problems", endpoint: "/helpdesk/problems",
    what: "The cause behind one or more incidents. Find it, publish a workaround, and get it fixed for good.",
    afterCreate: "It is logged for the problem team. Link the incidents it explains, assign an owner, then run the root-cause analysis from the Root cause tab.",
    // r16 (owner): Investigate IS the root-cause analysis (Analyse -> Approve -> Problem record): one step, key "rca"
    steps: [
      s("log", "Log", "Problem manager", "Record the symptom, link the incidents it explains and assign an owner."),
      s("rca", "Investigate", "Problem owner with AI", "Root cause tab: run the analysis, then approve it. Any agent with edit rights can approve; the approver is recorded, and approving fills the problem record."),
      s("known_error", "Known error", "Problem owner", "Write the workaround so agents can use it on new incidents, then mark it a known error: it then shows in the portal AI and agent suggestions."),
      s("fix", "Fix", "Change manager", "Raise a change request for the permanent fix. Done when that change closes successful, or when the problem is resolved with the fix applied."),
      s("close", "Close", "Problem manager", "Once the change is done and no new incidents arrive: resolve it with the fix applied, then close it."),
    ],
  },
  change: {
    noun: "change", plural: "Changes", href: "/helpdesk/changes", endpoint: "/helpdesk/changes",
    what: "A planned modification to a service or system, approved before it is done and reviewed after.",
    afterCreate: "It starts as a draft. Add the implementation, test and backout plan, check the AI risk assessment, then Submit for approval: the approvers are told.",
    steps: [
      s("draft", "Draft", "Change owner", "Describe the change: the implementation, test and backout plan."),
      s("assess", "Assess risk", "Change owner with AI", "Check the AI risk assessment, then Submit for approval."),
      s("authorise", "Authorise", "Approvers (CAB)", "The named approvers approve or reject. Whoever raised it cannot approve it (segregation of duties)."),
      s("schedule", "Schedule", "Change owner", "Set the planned window: it appears on the change calendar and clashes or freezes are flagged."),
      s("implement", "Implement", "Implementer", "Do the work per the plan: Start implementation, then Move to review."),
      s("review", "Review", "Change manager", "Post-implementation review: successful, failed or rolled back. A failed review offers Find root cause."),
      s("close", "Close", "Change manager", "Sign off and close: the sign-off is recorded on the approval trail."),
    ],
  },
};

export const procOf = (t: ViewTicket): Proc => {
  const p = processOf(t);
  return (p === "problem" || p === "change" || p === "service_request" ? p : "incident");
};

export type FlowTicket = ViewTicket & {
  approval_state?: string | null; root_cause?: string | null; workaround?: string | null; known_error?: boolean | null;
  problem_resolution?: string | null; implementation_plan?: string | null; approved_by?: string | null;
  contact?: string | null; raised_by?: string | null; sla_state?: string | null; planned_start?: string | null;
};
/** r14: a service request's fulfilment checklist (GET /tickets/{n}/tasks) and who an approval waits on. */
export type Fulfilment = { done: number; total: number; next?: string | null };
/** r16: a change raised from the ticket (related.changes): the problem's Fix step waits on it. */
export type ChangeRef = { name: string; approval_state?: string | null; outcome?: string | null };
export type FlowCtx = {
  canResolve?: boolean; autoCloseDays?: number | null; fromAlert?: boolean; hasChange?: boolean; rcaApproved?: boolean;
  /** r16: an RCA ran (draft or running) but is not approved yet */
  rcaDraft?: boolean; changes?: ChangeRef[];
  fulfilment?: Fulfilment | null; approvers?: string[];
};

export type Cta =
  | "assign_me" | "start" | "resolve" | "close" | "fulfil" // incident / request (the existing nextStep; fulfil: tasks left)
  | "rca" | "rca_review" | "problem_record" | "mark_known" | "raise_change" // problem
  | "edit_plan" | "submit" | "vote" | "schedule" | "start_impl" | "to_review" | "pir" | "complete"; // change
export type StepState = "done" | "current" | "todo" | "skipped" | "ended";
export type Position = {
  steps: (StepDef & { state: StepState })[];
  /** Index of the current step; -1 when the flow is complete or ended. */
  current: number;
  next: { title: string; who: string; text: string; cta: Cta | null; note?: string } | null;
};

const cancelled = (t: FlowTicket) => /cancel|reject/i.test(t.status || "") || /^(cancelled|rejected)$/i.test(t.approval_state || "");

function build(proc: Proc, at: number, o: { ended?: boolean; skipped?: number[]; complete?: boolean }): Position["steps"] {
  return FLOWS[proc].steps.map((st, i) => ({
    ...st,
    state: o.complete ? (o.skipped?.includes(i) ? "skipped" : "done")
      : o.skipped?.includes(i) ? "skipped" : i < at ? "done" : i === at ? (o.ended ? "ended" : "current") : o.ended ? "skipped" : "todo",
  }));
}

const STEP_OF_CTA: Record<string, string> = { assign_me: "assign", start: "work", resolve: "resolve", close: "close" };

/** Where a ticket is in its process flow, and what happens next (who, what, which button). */
export function flowPosition(t: FlowTicket, ctx: FlowCtx = {}): Position {
  const proc = procOf(t);
  const steps = FLOWS[proc].steps;
  const idx = (k: string) => steps.findIndex((x) => x.key === k);
  const done = (complete = true, skipped: number[] = []): Position => ({ steps: build(proc, steps.length, { complete, skipped }), current: -1, next: null });
  const at = (k: string, next: Position["next"], skipped: number[] = []): Position => ({ steps: build(proc, idx(k), { skipped }), current: idx(k), next });
  const ended = (k: string): Position => ({ steps: build(proc, idx(k), { ended: true }), current: -1, next: null });
  const who = (k: string) => steps[idx(k)].who;

  if (proc === "change") return changePosition(t, at, ended, done, who);

  if (proc === "problem") return problemPosition(t, ctx, at, ended, done, who, idx);

  // incident and service request share the agent-side steps (the existing nextStep rules)
  const isReq = proc === "service_request";
  const approval = (t.approval_state || "").toLowerCase();
  const noApproval = isReq && !approval ? [idx("approve")] : [];
  if (cancelled(t)) return ended(isReq && approval === "rejected" ? "approve" : isReq ? "fulfil" : t.agent ? "work" : "assign");
  if (isClosed(t)) return done(true, noApproval);
  if (isReq && approval === "pending_approval") {
    return at("approve", { title: "Waiting for approval", who: who("approve"), text: "The named approvers decide in My approvals; work starts once it is approved. The requester can't approve their own request.", cta: null });
  }
  let raw = nextStep(t, ctx);
  if (!raw) return done(true, noApproval);
  const f = ctx.fulfilment;
  if (isReq && f && f.total > f.done && t.agent && raw.cta !== "close") { // r14: tasks left = fulfil first
    return at("fulfil", { title: "Next: Fulfil", who: t.agent, text: `${f.total - f.done} of ${f.total} fulfilment tasks left.`, cta: "fulfil" }, noApproval);
  }
  // qa5: every task done = Resolve, not Start work, from any open status (the server allows it: transition_allowed).
  // Only when Resolve is really offered, so the Next line and the header button come from this one answer.
  if (isReq && f && f.total > 0 && f.done >= f.total && t.agent && raw.cta === "start" && ctx.canResolve) {
    raw = { title: "Next: Resolve", text: "Every fulfilment task is done: resolve it so the requester can confirm.", cta: "resolve" };
  }
  const key = isReq ? (raw.cta === "close" ? "confirm" : "fulfil") : STEP_OF_CTA[raw.cta || "resolve"];
  // owner 30 Nov: the root cause is part of the incident flow, so Work says where it fits
  const ns = !isReq && (key === "work" || key === "resolve")
    ? { ...raw, text: `${raw.text} ${ctx.rcaApproved ? "The approved root cause fills the resolution notes." : "If you need to know why it happened, run Find root cause first."}` }
    : raw;
  const actor = ns.cta === "close" ? (t.contact || t.raised_by || who(key)) : ns.cta === "assign_me" ? (t.team ? `${t.team} team` : who(isReq ? "fulfil" : "assign")) : (t.agent || who(key));
  return at(key, { ...ns, who: actor }, noApproval);
}

/** r16 (prod #109): Known error is done only when marked; Fix only when a change closed successful or the problem was
 *  resolved with the fix applied (fix TEXT is only the plan); Close comes after Fix and resolves first. */
function problemPosition(t: FlowTicket, ctx: FlowCtx, at: (k: string, n: Position["next"], sk?: number[]) => Position,
  ended: (k: string) => Position, done: (complete?: boolean, sk?: number[]) => Position, who: (k: string) => string,
  idx: (k: string) => number): Position {
  if (cancelled(t)) return ended(t.agent ? "rca" : "log");
  const changes = ctx.changes || [];
  const changeDone = changes.some((c) => (c.approval_state || "").toLowerCase() === "closed" && !/failed|rolled/i.test(c.outcome || ""));
  const openChange = changes.find((c) => !/^(closed|cancelled|rejected)$/i.test(c.approval_state || ""));
  const have = { rca: !!t.root_cause || !!ctx.rcaApproved, known_error: !!t.known_error, fix: changeDone || isFinished(t) };
  const skipped = (Object.keys(have) as (keyof typeof have)[]).filter((k) => !have[k]).map(idx);
  const later = (k: keyof typeof have) => skipped.filter((i) => i < idx(k));
  if (isClosed(t)) return done(true, skipped);
  if (isFinished(t)) return at("close", { title: "Next: Close", who: who("close"), text: "The fix is applied: close the problem once no new incidents arrive.", cta: "close" }, skipped);
  if (!have.rca && ctx.rcaDraft) return at("rca", { title: "Next: Review and approve the root cause", who: "Any agent with edit rights", text: "The AI's analysis is a draft: review it on the Root cause tab and approve it. The approver is recorded, and approving fills the problem record.", cta: "rca_review" });
  if (!t.agent) return at("log", { title: "Next: Assign an owner", who: t.team ? `${t.team} team` : who("log"), text: "Pick the person who owns this problem, or take it yourself.", cta: "assign_me" });
  if (!have.rca) return at("rca", { title: "Next: Find the root cause", who: t.agent, text: "Run the root-cause analysis: the AI collects the evidence from the linked incidents and drafts the cause. Approving it fills the problem record.", cta: "rca" });
  if (!have.known_error) return at("known_error", (t.workaround || "").replace(/<[^>]+>/g, "").trim()
    ? { title: "Next: Mark as known error", who: t.agent, text: "The workaround is written: mark it a known error so agents and the portal AI offer it on new incidents.", cta: "mark_known" }
    : { title: "Next: Record the workaround", who: t.agent, text: "Write the workaround in the problem record so agents can use it on new incidents, then mark it a known error.", cta: "problem_record" }, later("known_error"));
  if (!have.fix) return openChange
    ? at("fix", { title: `Waiting for change #${openChange.name}`, who: who("fix"), text: `The permanent fix is change #${openChange.name}: this step is done when it closes successful.`, cta: null }, later("fix"))
    : at("fix", { title: "Next: Raise the fix", who: who("fix"), text: "Raise a change request for the permanent fix; it is linked to this problem. Fixed without a change? Resolve the problem with the fix applied.", cta: "raise_change" }, later("fix"));
  return at("close", { title: "Next: Resolve and close", who: who("close"), text: "The change is done: once no new incidents arrive, resolve the problem with the fix applied, then close it.", cta: "resolve" }, skipped);
}

function changePosition(t: FlowTicket, at: (k: string, n: Position["next"]) => Position, ended: (k: string) => Position,
  done: () => Position, who: (k: string) => string): Position {
  const a = (t.approval_state || "draft").toLowerCase();
  if (a === "rejected") return ended("authorise");
  if (a === "cancelled" || /cancel/i.test(t.status || "")) return ended(t.approved_by ? "schedule" : "authorise");
  switch (a) {
    case "closed": return done();
    case "pending_approval":
      return at("authorise", { title: "Waiting for approval", who: who("authorise"), text: "The approvers named below approve or reject it here or in My approvals. Whoever raised the change cannot approve it.", cta: "vote" });
    case "approved":
      return at("schedule", { title: "Next: Schedule", who: t.agent || who("schedule"), text: "Set the planned window. It appears on the change calendar, where clashes with other changes and freeze periods are flagged.", cta: "schedule" });
    case "scheduled":
      return at("implement", { title: "Next: Implement", who: t.agent || who("implement"), text: "When the window opens, Start implementation and do the work per the plan.", cta: "start_impl" });
    case "in_progress":
      return at("implement", { title: "Implementing", who: t.agent || who("implement"), text: "Do the work per the plan, then Move to review to record the outcome.", cta: "to_review" });
    case "review":
      return at("review", { title: "Next: Review", who: who("review"), text: "Record the post-implementation review (successful, failed or rolled back), then Complete & close. A failed or rolled-back change can Find root cause.", cta: "pir" });
    default:
      return (t.implementation_plan || "").trim()
        ? at("assess", { title: "Next: Assess and submit", who: t.agent || t.raised_by || who("assess"), text: "Check the AI risk assessment, then Submit for approval: the approvers are told.", cta: "submit" })
        : at("draft", { title: "Next: Write the plan", who: t.agent || t.raised_by || who("draft"), text: "Add the implementation, test and backout plan in the Implementation tab, then submit it for approval.", cta: "edit_plan" });
  }
}

// ── list stages: the KPI tiles of a process page (each count = the rows its click shows) ────────────────
const open = (t: FlowTicket) => !isFinished(t);
const slaBad = (t: FlowTicket) => t.sla_state === "breached" || t.sla_state === "at_risk";

/** A ticket someone on the service desk has to act on now. */
export function needsAction(t: FlowTicket): boolean {
  const proc = procOf(t);
  if (proc === "change") return ["pending_approval", "approved", "review"].includes((t.approval_state || "draft").toLowerCase());
  if (!open(t)) return false;
  if (proc === "service_request" && (t.approval_state || "") === "pending_approval") return false; // the approver's move
  return !t.agent || slaBad(t);
}

export type Stage = { key: string; label: string; hint: string; test: (t: FlowTicket) => boolean; tone?: "warn" | "bad" | "good" };
const NEEDS: Stage = { key: "needs_action", label: "Needs action", hint: "Unassigned, or its SLA is at risk or breached", test: needsAction, tone: "warn" };

export const STAGES: Record<Proc, Stage[]> = {
  incident: [
    NEEDS,
    { key: "unassigned", label: "Unassigned", hint: "Open with nobody working it", test: (t) => open(t) && !t.agent },
    { key: "breached", label: "SLA breached", hint: "Open and past an SLA deadline", test: (t) => open(t) && t.sla_state === "breached", tone: "bad" },
    { key: "to_close", label: "Resolved, to close", hint: "Fixed and waiting for the requester to confirm", test: (t) => isFinished(t) && !isClosed(t) },
  ],
  service_request: [
    { ...NEEDS, hint: "Ready to fulfil but unassigned, or its SLA is at risk or breached" },
    { key: "awaiting_approval", label: "Awaiting approval", hint: "Waiting for the named approver", test: (t) => open(t) && t.approval_state === "pending_approval" },
    { key: "to_fulfil", label: "To fulfil", hint: "Approved (or no approval needed) and not done yet", test: (t) => open(t) && t.approval_state !== "pending_approval" },
    { key: "to_close", label: "Done, to confirm", hint: "Fulfilled and waiting for the requester to confirm", test: (t) => isFinished(t) && !isClosed(t) },
  ],
  problem: [
    { ...NEEDS, hint: "No analyst yet, or its SLA is at risk or breached" },
    { key: "investigating", label: "No root cause yet", hint: "Open problems without a recorded root cause", test: (t) => open(t) && !t.root_cause },
    { key: "known_error", label: "Known errors", hint: "A workaround is published for agents", test: (t) => !!t.known_error, tone: "good" },
    { key: "awaiting_fix", label: "Awaiting the fix", hint: "Root cause known, permanent fix not recorded yet", test: (t) => open(t) && !!t.root_cause && !t.problem_resolution },
  ],
  change: [
    { ...NEEDS, hint: "Waiting for approval, to be scheduled, or for its review" },
    { key: "awaiting_approval", label: "Awaiting approval", hint: "Submitted and waiting for the approvers", test: (t) => t.approval_state === "pending_approval" },
    { key: "scheduled", label: "Scheduled / in progress", hint: "Approved with a window, or being implemented", test: (t) => ["scheduled", "in_progress"].includes(t.approval_state || "") },
    { key: "drafts", label: "Drafts", hint: "Not submitted for approval yet", test: (t) => !t.approval_state || t.approval_state === "draft" },
  ],
};

export const stageOf = (proc: Proc, key?: string | null): Stage | null => STAGES[proc].find((x) => x.key === key) ?? null;

// ── root cause on the stepper (owner 30 Nov: "how is RCA included in these steps?") ─────────────────────
export type RcaLite = {
  status?: string | null; approved_by?: string | null; approved_root_cause?: string | null;
  report?: { probable_cause?: { statement?: string | null } | null; fix_steps?: { action?: string | null }[] | null } | null;
} | null | undefined;
export type RcaSub = { step: string; text: string; action: string };

const oneLine = (v?: string | null, max = 90, html = true) => { // html: an approved cause is editor HTML; fix steps are text
  const x = (html ? (v || "").replace(/<[^>]+>/g, " ").replace(/&nbsp;/g, " ") : v || "").replace(/\s+/g, " ").trim();
  return x.length > max ? `${x.slice(0, max - 1).trimEnd()}…` : x;
};
const causeOf = (a: NonNullable<RcaLite>) => oneLine(a.approved_root_cause) || oneLine(a.report?.probable_cause?.statement);

/** The root-cause sub-line under one step (incident: Work, problem: Root cause, failed change: Review), or null. */
export function rcaSub(t: FlowTicket & { pir?: unknown }, a: RcaLite): RcaSub | null {
  const proc = procOf(t);
  const step = proc === "incident" ? "work" : proc === "problem" ? "rca" : proc === "change" ? "review" : null;
  if (!step) return null;
  if (proc === "change") return rcaRules(t as any, false).tab ? { step, text: "Root cause: not found yet", action: "Find root cause" } : null;
  if (!a || (!a.status && !a.approved_by)) return { step, text: "Root cause: not analysed", action: "Find root cause" };
  if (a.approved_by) return { step, text: `Approved${causeOf(a) ? ` · ${causeOf(a)}` : ""}`, action: "View" };
  if (a.status === "running") return { step, text: "Root cause: analysing", action: "View" };
  if (a.status === "failed") return { step, text: "Root cause: the analysis failed", action: "Try again" };
  return { step, text: "Draft, waiting for approval", action: "Review" };
}

const esc = (v: string) => v.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
export const FROM_RCA_CODE = "Solved (permanently)";

/** Resolve dialog pre-fill from the APPROVED RCA: notes (cause + fix steps) only while the notes are empty, a code
 *  only while none is picked and only one the tenant offers. Nothing from a draft. */
export function resolvePrefill(a: RcaLite, cur: { code: string; notes: string }, codes: string[]): { code?: string; notes?: string } {
  if (!a?.approved_by) return {};
  const out: { code?: string; notes?: string } = {};
  const cause = oneLine(a.approved_root_cause, 2000) || oneLine(a.report?.probable_cause?.statement, 2000);
  const steps = (a.report?.fix_steps || []).map((x) => oneLine(x?.action, 500, false)).filter(Boolean);
  if (!oneLine(cur.notes) && (cause || steps.length)) {
    out.notes = (cause ? `<p><strong>Root cause:</strong> ${esc(cause)}</p>` : "")
      + (steps.length ? `<p><strong>Fix:</strong></p><ol>${steps.map((x) => `<li>${esc(x)}</li>`).join("")}</ol>` : "");
  }
  if (!cur.code && steps.length && codes.includes(FROM_RCA_CODE)) out.code = FROM_RCA_CODE;
  return out;
}

/** r16 (prod #109): split an RCA's fix steps into the workaround (temporary measures: "Workaround:", "temporary",
 *  "until", "for now", "interim") and the permanent fix (the rest), for the Approve dialog's two record fields. */
export function splitFixSteps<T extends { action?: string | null }>(steps: T[]): { workaround: T[]; fix: T[] } {
  const temp = (x: T) => /\b(workaround|temporar(y|ily)|until|for now|interim|stop-?gap|in the meantime)\b/i.test(x.action || "");
  return { workaround: steps.filter(temp), fix: steps.filter((x) => !temp(x)) };
}

/** r17 (prod #112): when the AI's fix steps hold no workaround, the sentences in the ticket's own text (its
 *  description, notes and replies, HTML) that name one. Stricter words than splitFixSteps: "until" alone is too common. */
export function workaroundFromNotes(texts: (string | null | undefined)[]): string[] {
  const named = /\b(workaround|temporar(y|ily)|interim|stop-?gap|for now)\b/i;
  const out: string[] = [];
  for (const raw of texts) {
    const text = (raw || "").replace(/<[^>]*>/g, " ").replace(/&nbsp;/g, " ").replace(/&amp;/g, "&").replace(/\s+/g, " ");
    for (const s of text.split(/(?<=[.!?])\s+/).map((x) => x.trim()))
      if (s && named.test(s) && !out.includes(s)) out.push(s);
  }
  return out;
}

// ── r14: the ONE short "Next:" sentence under the progress bar (owner: at most ~15 words) ──────────────
const plural = (n: number, w: string) => `${n} ${w}${n === 1 ? "" : "s"}`;
const names = (xs?: string[]) => (xs && xs.length ? xs.slice(0, 2).join(", ") + (xs.length > 2 ? ` +${xs.length - 2}` : "") : "the approvers");

/** What happens next, in one short sentence; null when nothing is left to do. */
export function nextSentence(t: FlowTicket, pos: Position, ctx: FlowCtx = {}): string | null {
  const n = pos.next;
  if (!n) return null;
  const isReq = procOf(t) === "service_request";
  const f = ctx.fulfilment;
  switch (n.cta) {
    case "assign_me": return t.team ? `Assign it: ${t.team} has no person on it yet.` : "Assign it to a person, or take it yourself.";
    case "start": return "Start work: reply to the requester or set it in progress.";
    case "fulfil": return `Fulfil: ${plural((f?.total || 0) - (f?.done || 0), "task")} left${f?.next ? `: ${f.next}` : ""}.`;
    case "resolve": return procOf(t) === "problem" ? "Once no new incidents arrive, resolve it with the fix applied." : isReq ? (f?.total ? "All tasks done: resolve it so the requester can confirm." : "Deliver what was asked, then resolve it.")
      : ctx.rcaApproved ? "Resolve it: the approved root cause fills the notes." : "Resolve it once the fix is done.";
    case "close": return isReq ? "Ask the requester to confirm." : procOf(t) === "problem" ? "Close it once no new incidents arrive." : "Close it once the requester confirms the fix.";
    case "rca": return "Find the root cause with the AI analysis.";
    case "rca_review": return "Review and approve the root cause.";
    case "problem_record": return "Write the workaround, then mark it a known error.";
    case "mark_known": return "Mark it a known error so agents can use the workaround.";
    case "raise_change": return "Raise a change for the permanent fix.";
    case "edit_plan": return "Write the implementation, test and backout plan.";
    case "submit": return "Check the AI risk, then submit for approval.";
    case "vote": return `Waiting for approval from ${names(ctx.approvers)}.`;
    case "schedule": return "Schedule the change window.";
    case "start_impl": return "Start implementation when the window opens.";
    case "to_review": return "Finish the work, then move it to review.";
    case "pir": return "Record the review, then complete and close.";
    default: return n.title === "Waiting for approval" ? `Waiting for approval from ${names(ctx.approvers)}.` : n.title.replace(/^Next: /, "") + ".";
  }
}
