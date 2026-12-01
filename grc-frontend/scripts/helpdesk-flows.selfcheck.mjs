// Self-check for the Help Desk guided flows (steps, who acts next, list stages) and the consolidated routes.
// Run: node scripts/helpdesk-flows.selfcheck.mjs   (Node 22.18+ strips TypeScript types natively)
import assert from "node:assert/strict";
import { register } from "node:module";

const SRC = new URL("../src/", import.meta.url).href;
register("data:text/javascript," + encodeURIComponent(`
export async function resolve(spec, ctx, next) {
  try { return await next(spec, ctx); } catch (e) {
    if (/^(\\.|file:)/.test(spec) && !/\\.[cm]?[jt]sx?$/.test(spec)) return next(spec + ".ts", ctx);
    throw e;
  }
}`));
const { FLOWS, PROCS, STAGES, flowPosition, needsAction, stageOf, nextSentence, splitFixSteps } = await import(SRC + "app/(dashboard)/helpdesk/_flows.ts");

const keys = (p) => FLOWS[p].steps.map((s) => s.key);
assert.deepEqual(keys("incident"), ["raise", "assign", "work", "resolve", "close"]);
assert.deepEqual(keys("problem"), ["log", "rca", "known_error", "fix", "close"]); // r16: Investigate = the RCA step
assert.deepEqual(keys("change"), ["draft", "assess", "authorise", "schedule", "implement", "review", "close"]);
assert.deepEqual(keys("service_request"), ["request", "approve", "fulfil", "confirm", "close"]);
for (const p of PROCS) for (const st of FLOWS[p].steps) assert.ok(st.who && st.what, `${p}.${st.key} says who and what`);

const pos = (t, ctx) => flowPosition(t, ctx);
const cur = (t, ctx) => { const x = pos(t, ctx); return x.current < 0 ? null : x.steps[x.current].key; };
const open = { status: "Open", status_category: "Open" };

// incident: assign -> work -> resolve -> close, with the button for each
assert.equal(cur({ ...open, process: "incident" }), "assign");
assert.equal(pos({ ...open, process: "incident", team: "Network" }).next.who, "Network team");
assert.equal(pos({ ...open, process: "incident" }).next.cta, "assign_me");
assert.equal(cur({ ...open, process: "incident", status: "Assigned", agent: "a@x" }), "work");
const working = pos({ process: "incident", status: "In Progress", status_category: "Open", agent: "a@x" }, { canResolve: true });
assert.equal(working.steps[working.current].key, "resolve");
assert.equal(working.next.cta, "resolve");
assert.equal(working.next.who, "a@x");
assert.deepEqual(working.steps.map((s) => s.state), ["done", "done", "done", "current", "todo"]);
const resolved = pos({ process: "incident", status: "Resolved", status_category: "Resolved", agent: "a@x", contact: "req@x" });
assert.equal(resolved.steps[resolved.current].key, "close");
assert.equal(resolved.next.who, "req@x", "the requester confirms");
assert.equal(pos({ process: "incident", status: "Closed", status_category: "Closed" }).current, -1);
const cancelled = pos({ process: "incident", status: "Cancelled", status_category: "Resolved" });
assert.equal(cancelled.current, -1);
assert.ok(cancelled.steps.some((s) => s.state === "ended"), "cancelled shows where it ended");

// service request: approval first when it needs one, skipped when it doesn't
const waiting = pos({ ...open, process: "service_request", approval_state: "pending_approval" });
assert.equal(waiting.steps[waiting.current].key, "approve");
assert.equal(waiting.next.cta, null, "only the approver acts");
const noAppr = pos({ ...open, process: "service_request", agent: "a@x", status: "In Progress" }, { canResolve: true });
assert.equal(noAppr.steps[noAppr.current].key, "fulfil");
assert.equal(noAppr.steps[1].state, "skipped");
assert.equal(cur({ process: "service_request", status: "Resolved", status_category: "Resolved" }), "confirm");
assert.equal(pos({ process: "service_request", status: "Rejected", status_category: "Resolved", approval_state: "rejected" }).steps[1].state, "ended");

// problem (r16): log -> investigate (the RCA) -> known error -> fix -> close
const P = (extra = {}) => ({ ...open, process: "problem", ...extra });
assert.equal(FLOWS.problem.steps[1].label, "Investigate");
assert.equal(cur(P()), "log");
assert.equal(pos(P()).next.cta, "assign_me", "assigning is part of Log");
assert.equal(cur(P({ agent: "a@x" })), "rca");
assert.equal(pos(P({ agent: "a@x" })).next.cta, "rca");
// a draft RCA puts Investigate current (even before anyone is assigned) and asks for approval
const draft = pos(P(), { rcaDraft: true });
assert.equal(draft.steps[draft.current].key, "rca");
assert.equal(draft.next.cta, "rca_review");
assert.equal(nextSentence(P(), draft, { rcaDraft: true }), "Review and approve the root cause.");
// prod #109: an approved RCA with workaround + fix TEXT is not a known error and not a fix
const p109 = P({ agent: "a@x", root_cause: "x", workaround: "<p>gpupdate /force</p>", problem_resolution: "<ol><li>fix</li></ol>" });
assert.equal(cur(p109, { rcaApproved: true }), "known_error");
assert.equal(pos(p109, { rcaApproved: true }).next.cta, "mark_known");
assert.equal(pos(P({ agent: "a@x", root_cause: "x" })).next.cta, "problem_record", "no workaround yet: write it");
const ke = P({ agent: "a@x", root_cause: "x", known_error: true, problem_resolution: "plan" });
assert.equal(cur(ke), "fix", "fix text alone is only the plan");
assert.equal(pos(ke).next.cta, "raise_change");
const waitingCh = pos(ke, { changes: [{ name: "120", approval_state: "scheduled" }] });
assert.equal(waitingCh.steps[waitingCh.current].key, "fix");
assert.equal(waitingCh.next.cta, null);
assert.equal(nextSentence(ke, waitingCh, {}), "Waiting for change #120.");
assert.equal(cur(ke, { changes: [{ name: "120", approval_state: "closed", outcome: "failed" }] }), "fix", "a failed change is no fix");
const fixed = pos(ke, { changes: [{ name: "120", approval_state: "closed", outcome: "successful" }] });
assert.equal(fixed.steps[fixed.current].key, "close");
assert.equal(fixed.next.cta, "resolve", "Close resolves first (the Resolve dialog), then closes");
assert.equal(pos(P({ ...ke, status: "Resolved", status_category: "Resolved" })).next.cta, "close");
const closedP = pos({ process: "problem", status: "Closed", status_category: "Closed", agent: "a@x", root_cause: "x" });
assert.equal(closedP.current, -1);
assert.deepEqual(closedP.steps.map((s) => s.state), ["done", "done", "skipped", "done", "done"]);
// the approve dialog: temporary measures go to Workaround, the rest to Permanent fix
const split = splitFixSteps([{ action: "Workaround: run gpupdate /force to restore S:" }, { action: "Fix the GPO drive map" }, { action: "Restart the service until the patch lands" }]);
assert.deepEqual(split.workaround.map((x) => x.action[0]), ["W", "R"]);
assert.deepEqual(split.fix.map((x) => x.action), ["Fix the GPO drive map"]);

// change: draft -> assess -> authorise -> schedule -> implement -> review -> close
const ch = (approval_state, extra = {}) => ({ ...open, process: "change", approval_state, ...extra });
assert.equal(cur(ch("draft")), "draft");
assert.equal(pos(ch("draft")).next.cta, "edit_plan");
assert.equal(cur(ch("draft", { implementation_plan: "steps" })), "assess");
assert.equal(pos(ch("draft", { implementation_plan: "steps" })).next.cta, "submit");
assert.equal(cur(ch("pending_approval")), "authorise");
assert.equal(pos(ch("pending_approval")).next.cta, "vote");
assert.equal(cur(ch("approved")), "schedule");
assert.equal(pos(ch("scheduled")).next.cta, "start_impl");
assert.equal(pos(ch("in_progress")).next.cta, "to_review");
assert.equal(cur(ch("review")), "review");
assert.equal(pos(ch("closed")).current, -1);
const rej = pos(ch("rejected"));
assert.equal(rej.steps[2].state, "ended");
assert.equal(rej.steps[3].state, "skipped");

// needs action + list stages
assert.equal(needsAction({ ...open, process: "incident" }), true, "unassigned");
assert.equal(needsAction({ ...open, process: "incident", agent: "a@x" }), false);
assert.equal(needsAction({ ...open, process: "incident", agent: "a@x", sla_state: "at_risk" }), true);
assert.equal(needsAction({ process: "incident", status: "Resolved", status_category: "Resolved" }), false);
assert.equal(needsAction({ ...open, process: "service_request", approval_state: "pending_approval" }), false, "the approver's move");
assert.equal(needsAction(ch("pending_approval")), true);
assert.equal(needsAction(ch("draft")), false);
for (const p of PROCS) assert.equal(STAGES[p][0].key, "needs_action", `${p}: Needs action first`);
assert.equal(stageOf("change", "drafts").test(ch(null)), true);
assert.equal(stageOf("incident", "nope"), null);

// consolidation: every removed route redirects (query kept); everything else is left alone
const { MOVED, movedTarget } = await import(SRC + "app/(dashboard)/helpdesk/_subpages.ts");
assert.equal(movedTarget("/helpdesk/admin/approvals", "?chain=3"), "/helpdesk/settings/approvals?chain=3");
assert.equal(movedTarget("/helpdesk/admin/escalations/", ""), "/helpdesk/settings/approvals?tab=escalations");
assert.equal(movedTarget("/helpdesk/admin/channels", "?x=1"), "/helpdesk/settings/channels?tab=whatsapp&x=1", "r15: a target with a tab keeps the query");
assert.equal(movedTarget("/helpdesk/change-calendar", "?month=2026-12"), "/helpdesk/changes/calendar?month=2026-12");
assert.equal(movedTarget("/helpdesk/tickets", ""), null);
// r13 (prod #16): every old route has a redirect page and every target is a real page (settings/<x> = settings/[section])
import { existsSync, readFileSync } from "node:fs";
const APP = new URL("../src/app/(dashboard)", import.meta.url);
const pageOf = (route) => new URL(`.${route}/page.tsx`, APP.href + "/");
for (const [from, to] of Object.entries(MOVED)) {
  assert.ok(existsSync(pageOf(from)) && /MovedPage/.test(readFileSync(pageOf(from), "utf8")), `${from} redirects`);
  const path = to.split("?")[0];
  const real = existsSync(pageOf(path)) || (/^\/helpdesk\/settings\/[\w-]+$/.test(path) && existsSync(pageOf("/helpdesk/settings/[section]")));
  assert.ok(real, `${to} is a page`);
}
for (const to of Object.values(MOVED)) assert.ok(to.startsWith("/helpdesk/") && !Object.keys(MOVED).includes(to), `${to} is a final page`);

// r13 (prod #21): a one-paragraph numbered plan shows as a list
const { planSteps, stepsAsHtml } = await import(SRC + "app/(dashboard)/helpdesk/changes/_steps.ts");
assert.deepEqual(planSteps("1. Back up the DB 2. Stop the service 3) Patch it"), ["Back up the DB", "Stop the service", "Patch it"]);
assert.equal(stepsAsHtml("1. Back up <db> 2. Patch"), "<ol><li>Back up &lt;db&gt;</li><li>Patch</li></ol>");
assert.deepEqual(planSteps("Upgrade to version 2. Then reboot."), []);
// deploy 4: numbered paragraphs (the editor's save) show as a list; other HTML is left alone
const { planHtml } = await import(SRC + "app/(dashboard)/helpdesk/changes/_steps.ts");
assert.equal(planHtml("<p>1. Back up</p><p>2. Patch <b>it</b></p>"), "<ol><li>Back up</li><li>Patch <b>it</b></li></ol>");
assert.equal(planHtml("<p>Restore the config.</p><p>Reboot.</p>"), "<p>Restore the config.</p><p>Reboot.</p>");
assert.equal(planHtml("1. Back up 2. Patch"), "<ol><li>Back up</li><li>Patch</li></ol>");
console.log("helpdesk-flows self-check: ok");

// r14: ONE short Next sentence (<= 15 words) for every state; a service request shows its fulfilment tasks
{
  const { nextSentence } = await import(SRC + "app/(dashboard)/helpdesk/_flows.ts");
  const words = (x) => x.split(/\s+/).length;
  const sr = { ...open, process: "service_request", agent: "a@x", status: "In Progress", first_responded_on: "2026-11-30" };
  const f = { done: 2, total: 3, next: "Hand over laptop" };
  const p1 = pos(sr, { fulfilment: f, canResolve: true });
  assert.equal(p1.next.cta, "fulfil");
  assert.equal(p1.steps.find((s) => s.state === "current").label, "Fulfilment");
  assert.equal(nextSentence(sr, p1, { fulfilment: f }), "Fulfil: 1 task left: Hand over laptop.");
  const p2 = pos(sr, { fulfilment: { done: 3, total: 3 }, canResolve: true });
  assert.equal(p2.next.cta, "resolve");
  // qa5 #314: assigned, never answered, still "Submitted", every task ticked -> Resolve (header button), not Start work
  const fresh = { ...open, process: "service_request", agent: "a@x", status: "Submitted" };
  const p3 = pos(fresh, { fulfilment: { done: 3, total: 3 }, canResolve: true });
  assert.equal(p3.next.cta, "resolve");
  assert.equal(nextSentence(fresh, p3, { fulfilment: { done: 3, total: 3 } }), "All tasks done: resolve it so the requester can confirm.");
  assert.equal(pos(fresh, { fulfilment: { done: 1, total: 3 }, canResolve: true }).next.cta, "fulfil", "tasks left: Fulfil");
  for (const status of ["Submitted", "Open", "In Progress", "In Fulfilment", "Replied"]) { // every open SR status
    const x = { ...open, process: "service_request", agent: "a@x", status };
    const p = pos(x, { fulfilment: { done: 3, total: 3 }, canResolve: true });
    assert.equal(p.next.cta, "resolve", `${status}: all done = Resolve button`);
    assert.match(nextSentence(x, p, { fulfilment: { done: 3, total: 3 } }), /resolve/i);
  }
  // Resolve not offered (server says no): the line never promises a button the header lacks
  const blocked = pos(fresh, { fulfilment: { done: 3, total: 3 }, canResolve: false });
  assert.notEqual(nextSentence(fresh, blocked, { fulfilment: { done: 3, total: 3 } }), "Resolve.");
  assert.equal(pos(fresh, { fulfilment: { done: 0, total: 0 }, canResolve: true }).next.cta, "start", "no tasks: Start work");
  // the other processes keep their buttons
  assert.equal(pos({ ...open, process: "incident", agent: "a@x", status: "Open" }, { canResolve: true }).next.cta, "start");
  assert.equal(pos({ ...open, process: "incident", agent: "a@x", status: "In Progress", first_responded_on: "x" }, { canResolve: true }).next.cta, "resolve");
  assert.equal(pos({ ...open, process: "problem" }).next.cta, "assign_me");
  assert.ok(pos({ process: "change", approval_state: "approved" }).next.cta);
  const pend = { ...open, process: "service_request", approval_state: "pending_approval" };
  assert.equal(nextSentence(pend, pos(pend), { approvers: ["Sara Khan"] }), "Waiting for approval from Sara Khan.");
  const doneReq = { process: "service_request", status: "Resolved", status_category: "Resolved", agent: "a@x" };
  assert.equal(nextSentence(doneReq, pos(doneReq, { autoCloseDays: 3 })), "Ask the requester to confirm.");
  for (const t of [{ ...open, process: "incident" }, { ...open, process: "incident", team: "IT Helpdesk" }, { ...open, process: "incident", agent: "a@x" },
    { ...open, process: "problem" }, { process: "change", approval_state: "approved" }, { process: "change", approval_state: "review" }, sr]) {
    const x = nextSentence(t, pos(t, { fulfilment: f, canResolve: true }));
    assert.ok(x && words(x) <= 15, `${t.process} next line is short: ${x}`);
  }
  console.log("r14 next-line self-check: ok");
}

// qa5: a closed / cancelled / rejected ticket offers no assignment
{
  const { assignLocked } = await import(SRC + "app/(dashboard)/helpdesk/tickets/[name]/_view.ts");
  assert.equal(assignLocked({ status: "Cancelled" }), true);
  assert.equal(assignLocked({ status: "Closed" }), true);
  assert.equal(assignLocked({ status: "Draft", approval_state: "cancelled" }), true, "#318: a cancelled change");
  assert.equal(assignLocked({ status: "Open" }), false);
  assert.equal(assignLocked({ status: "Resolved" }), false, "resolved can still be handed over");
  console.log("qa5 assign-lock self-check: ok");
}
