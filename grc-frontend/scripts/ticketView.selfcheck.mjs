// Self-check for the ticket page's per-process tabs and actions. Run: node scripts/ticketView.selfcheck.mjs (Node 22.18+).
import assert from "node:assert/strict";
import { aiMenu, headerActions, isFinished, pickTab, processLabel, ticketTabs } from "../src/app/(dashboard)/helpdesk/tickets/[name]/_view.ts";
import { WHY_CHANGE, WHY_ENDED, WHY_REQUEST, rcaRules } from "../src/app/(dashboard)/helpdesk/tickets/[name]/_rca_rules.ts";

const open = (process) => ({ process, status: "Open", status_category: "Open" });
const done = (process) => ({ process, status: "Resolved", status_category: "Resolved" });

// tabs adapt to the process
assert.deepEqual(ticketTabs(open("incident")), ["conversation", "report", "related", "details", "activity"]);
assert.deepEqual(ticketTabs(open("incident"), { isMajor: true }), ["conversation", "rca", "related", "details", "activity"],
  "a major incident gets the RCA tab (with its incident report inside) instead of the report alone");
assert.deepEqual(ticketTabs(open("problem")), ["conversation", "problem", "rca", "related", "details", "activity"]);
assert.deepEqual(ticketTabs(open("change")), ["conversation", "change", "approvals", "related", "details", "activity"]);
assert.deepEqual(ticketTabs(open("service_request")), ["conversation", "related", "details", "activity"]);
assert.deepEqual(ticketTabs(open("service_request"), { hasApproval: true }), ["conversation", "approvals", "related", "details", "activity"]);
assert.deepEqual(ticketTabs({ process: null }), ["conversation", "report", "related", "details", "activity"], "no process reads as an incident");

// a URL tab the ticket doesn't have falls back
const pt = ticketTabs(open("problem"));
assert.equal(pickTab("rca", pt), "rca");
assert.equal(pickTab("change", pt), "conversation");
assert.equal(pickTab(null, pt), "conversation");
assert.equal(pickTab("nonsense", pt), "conversation");

// finished = resolved, closed or cancelled
assert.equal(isFinished(done("incident")), true);
assert.equal(isFinished({ status: "Closed" }), true);
assert.equal(isFinished({ status: "Cancelled", status_category: "Resolved" }), true);
assert.equal(isFinished(open("incident")), false);

// header actions: declare only on an open, ordinary incident for a manager
const mgr = { canEdit: true, canManage: true };
assert.deepEqual(headerActions(open("incident"), mgr), ["declare_major"]);
assert.deepEqual(headerActions(done("incident"), mgr), [], "no declare once resolved");
assert.deepEqual(headerActions(open("incident"), { canEdit: true }), [], "declare needs processes:manage");
assert.deepEqual(headerActions(open("incident"), { ...mgr, isChild: true }), [], "a child of a major is not declared again");
assert.deepEqual(headerActions(open("incident"), { ...mgr, isMajor: true }), ["run_rca"]);
assert.deepEqual(headerActions(open("problem"), mgr), ["run_rca"], "the Problem #272 case: Run RCA is in the header");
assert.deepEqual(headerActions(open("problem"), { ...mgr, rcaApproved: true }), ["run_rca", "incident_report"]);
assert.deepEqual(headerActions(open("problem"), { rcaApproved: true }), ["incident_report"], "a viewer still reaches the report");
assert.deepEqual(headerActions(open("change"), mgr), []);

// AI menu always lists every AI action, and says why one is unavailable
const ids = (items) => items.map((i) => i.id);
const off = (items) => Object.fromEntries(items.map((i) => [i.id, i.disabled || null]));
assert.deepEqual(ids(aiMenu(open("incident"), {})), ["reply", "summary", "resolution", "rca", "kb"]);
const inc = off(aiMenu(open("incident"), { canEdit: true, canResolve: true }));
assert.equal(inc.resolution, null);
assert.match(inc.rca, /problems and major incidents/);
assert.match(inc.kb, /once the ticket is resolved/);
const prob = off(aiMenu(open("problem"), { canEdit: true, canResolve: false }));
assert.equal(prob.rca, null);
assert.match(prob.resolution, /can't be resolved/);
const fin = off(aiMenu(done("problem"), { canEdit: false }));
assert.equal(fin.kb, null);
assert.match(fin.resolution, /already resolved/);
assert.match(fin.rca, /edit rights/);

assert.equal(processLabel("service_request"), "Service request");
assert.equal(processLabel(null), "Incident");
assert.equal(processLabel("change"), "Change");

// rd-rca-kb: RCA per ITIL process (mirrors backend root_cause.rules; tests/test_helpdesk_root_cause.py)
const r = (t, linked = false) => { const x = rcaRules(t, linked); return [x.mode, x.tab, x.find]; };
assert.deepEqual(r(open("problem")), ["own", true, false]);
assert.deepEqual(r({ ...open("incident"), is_major: true }), ["own", true, false]);
assert.deepEqual(r(open("incident")), ["problem", true, true], "every incident has the RCA tab and Find root cause");
assert.deepEqual(r({ ...open("incident"), priority: "P1 – Critical" }), ["problem", true, true]);
assert.deepEqual(r({ ...open("incident"), priority: "P5 – Planning" }), ["problem", true, true], "whatever its priority");
assert.deepEqual(r(open("incident"), true), ["problem", true, false], "linked: the problem's RCA covers it");
assert.deepEqual(r({ process: "incident", status: "Closed", priority: "P2" }), ["problem", true, false], "closed: view only");
assert.deepEqual(r({ process: "incident", status: "Cancelled" }, true), ["problem", true, false]);
assert.deepEqual(r(done("incident")), ["problem", true, true], "a resolved incident may still look for its cause");
assert.deepEqual(r({ process: "incident", status: "Closed" }), ["problem", true, false], "closed, unlinked: the tab explains, no find");
assert.deepEqual(r({ ...open("change"), pir: { outcome: "failed" } }), ["problem", true, true]);
assert.deepEqual(r({ ...open("change"), pir: JSON.stringify({ outcome: "rolled_back" }) }), ["problem", true, true]);
assert.deepEqual(r({ ...open("change"), pir: { outcome: "successful" } }), ["problem", false, false]);
assert.deepEqual(r(open("change")), ["problem", false, false]);
assert.deepEqual(r({ process: "change", status: "Closed", pir: { outcome: "failed" } }), ["problem", true, false]);
assert.deepEqual(r(open("service_request")), ["none", false, false]);
assert.deepEqual(r(open("service_request"), true), ["none", false, false], "never, even when linked");
assert.equal(rcaRules(open("change"), false).why, WHY_CHANGE);
assert.equal(rcaRules({ process: "incident", status: "Closed" }, false).why, WHY_ENDED);

// tabs: the linked problem's RCA tab
assert.deepEqual(ticketTabs(open("incident"), { rcaTab: true }), ["conversation", "rca", "related", "details", "activity"]);
assert.deepEqual(ticketTabs(open("change"), { rcaTab: true }), ["conversation", "rca", "change", "approvals", "related", "details", "activity"]);
// header: find root cause for a manager on P1/P2 incidents and failed changes; none on closed / cancelled; none on requests
const p1 = { ...open("incident"), priority: "P1" };
assert.ok(headerActions(p1, { ...mgr, rca: rcaRules(p1, false) }).includes("find_root_cause"));
assert.ok(!headerActions(p1, { canEdit: true, rca: rcaRules(p1, false) }).includes("find_root_cause"), "needs processes:manage");
const failed = { ...open("change"), pir: { outcome: "failed" } };
assert.deepEqual(headerActions(failed, { ...mgr, rca: rcaRules(failed, false) }), ["find_root_cause"]);
const closedP1 = { process: "incident", status: "Closed", priority: "P1" };
assert.deepEqual(headerActions(closedP1, { ...mgr, rca: rcaRules(closedP1, false) }), ["incident_report"], "closed: only the report link");
assert.deepEqual(headerActions(open("service_request"), { ...mgr, rca: rcaRules(open("service_request"), false) }), []);
assert.deepEqual(headerActions({ process: "problem", status: "Closed" }, mgr), [], "no Run RCA on a closed problem");
// AI menu: Find root cause / View root cause / why not
const ai = (t, linked, o = {}) => aiMenu(t, { canEdit: true, canManage: true, ...o, rca: rcaRules(t, linked) }).find((i) => i.id === "rca");
assert.deepEqual([ai(open("incident"), false).label, ai(open("incident"), false).disabled], ["Find root cause", undefined]);
assert.match(ai(open("incident"), false, { canManage: false }).disabled, /problem-management/);
assert.deepEqual([ai(open("incident"), true).label, ai(open("incident"), true).disabled], ["View root cause", undefined]);
assert.equal(ai(open("service_request"), false).disabled, WHY_REQUEST);
assert.deepEqual([ai({ process: "incident", status: "Cancelled" }, false).label, ai({ process: "incident", status: "Cancelled" }, false).disabled],
  ["View root cause", undefined], "cancelled: view only, never a new find");
assert.equal(ai(open("change"), false).disabled, WHY_CHANGE);
assert.match(ai({ process: "problem", status: "Closed" }, false).disabled, /closed or cancelled/);
assert.equal(ai(open("problem"), false).label, "Run root-cause analysis");

console.log("ticketView self-check: ok");
