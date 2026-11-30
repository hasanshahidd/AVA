// Self-check for the ticket page's per-process tabs and actions. Run: node scripts/ticketView.selfcheck.mjs (Node 22.18+).
import assert from "node:assert/strict";
import { aiMenu, headerActions, incidentReportHref, isClosed, isFinished, nextStep, pickTab, processLabel, ticketTabs } from "../src/app/(dashboard)/helpdesk/tickets/[name]/_view.ts";
import { WHY_CHANGE, WHY_ENDED, WHY_REQUEST, rcaRules } from "../src/app/(dashboard)/helpdesk/tickets/[name]/_rca_rules.ts";

const open = (process) => ({ process, status: "Open", status_category: "Open" });
const done = (process) => ({ process, status: "Resolved", status_category: "Resolved" });

// tabs adapt to the process
assert.deepEqual(ticketTabs(open("incident")), ["conversation", "related", "details"], "the incident report is in Reports (owner #26)");
assert.deepEqual(ticketTabs(open("incident"), { isMajor: true }), ["conversation", "rca", "related", "details"]);
assert.deepEqual(ticketTabs(open("problem")), ["conversation", "problem", "rca", "related", "details"]);
assert.deepEqual(ticketTabs(open("change")), ["conversation", "change", "approvals", "related", "details"]);
assert.deepEqual(ticketTabs(open("service_request")), ["conversation", "related", "details"]);
assert.deepEqual(ticketTabs(open("service_request"), { hasApproval: true }), ["conversation", "approvals", "related", "details"]);
assert.deepEqual(ticketTabs({ process: null }), ["conversation", "related", "details"], "no process reads as an incident");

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

// header actions: only what can be used on this process in this state (qa7 #9)
const mgr = { canEdit: true, canManage: true };
const base = ["reply", "escalate", "macro"];
assert.deepEqual(headerActions(open("incident"), mgr), [...base, "convert_problem", "raise_change", "declare_major"]);
assert.deepEqual(headerActions(done("incident"), mgr), ["reply"], "resolved: reply to the requester, nothing else");
assert.deepEqual(headerActions(open("incident"), { canEdit: true }), base, "convert / change / declare need processes:manage");
assert.deepEqual(headerActions(open("incident"), { ...mgr, isChild: true }), [...base, "convert_problem", "raise_change"], "a child of a major is not declared again");
assert.deepEqual(headerActions(open("incident"), { ...mgr, isMajor: true }), [...base, "convert_problem", "raise_change", "run_rca"]);
assert.deepEqual(headerActions(open("problem"), mgr), [...base, "raise_change", "run_rca"], "the Problem #272 case: Run RCA is in the header");
assert.deepEqual(headerActions(open("problem"), { ...mgr, rcaApproved: true }), [...base, "raise_change", "run_rca", "incident_report"], "an approved RCA links to the report (rd-rca-kb rule)");
assert.deepEqual(headerActions(open("incident"), { isMajor: true, rcaApproved: true }), [...base, "incident_report"], "a viewer still reaches the report");
const p2 = { ...open("incident"), priority: "P2 – High" };
assert.ok(headerActions(p2, { rca: rcaRules(p2, false) }).includes("incident_report"), "every incident reaches its report");
assert.ok(!headerActions({ ...open("incident"), priority: "P1 – Critical" }, {}).includes("incident_report"), "without the RCA rules: no report");
assert.deepEqual(headerActions(open("change"), mgr), base);
assert.ok(!headerActions(open("service_request"), mgr).includes("convert_problem"), "no Convert to problem on a service request");
const cancelled = { process: "problem", status: "Cancelled", status_category: "Closed" };
assert.deepEqual(headerActions(cancelled, { ...mgr, rcaApproved: true }), ["incident_report"], "cancelled problem #309: no Run RCA / Raise change / Reply, only the report");
assert.deepEqual(headerActions({ process: "incident", status: "Closed", status_category: "Closed" }, mgr), []);
assert.equal(isClosed(cancelled), true);
assert.equal(isClosed(done("incident")), false);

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
assert.equal(off(aiMenu(done("problem"), { canEdit: true })).rca, null, "a resolved problem may still run its RCA (rd-rca-kb)");
assert.match(off(aiMenu(cancelled, { canEdit: true })).reply, /closed/);

assert.equal(processLabel("service_request"), "Service request");
assert.equal(processLabel(null), "Incident");
assert.equal(processLabel("change"), "Change");

// owner #24: the stepper's next step, per stage
const ns = (t, o = {}) => nextStep(t, o);
assert.equal(ns({ process: "change", status: "Open" }), null, "a change has its own lifecycle");
assert.equal(ns(cancelled), null);
assert.equal(ns({ ...open("incident"), status: "New", team: "IT Helpdesk" }).cta, "assign_me");
assert.match(ns({ ...open("incident"), status: "New", team: "IT Helpdesk" }).text, /IT Helpdesk team has it, but no person/);
assert.equal(ns({ ...open("incident"), status: "Assigned", agent: "a@x" }).cta, "start");
const prog = ns({ ...open("incident"), status: "In Progress", agent: "a@x" }, { canResolve: true });
assert.equal(prog.cta, "resolve");
assert.match(prog.note, /only tickets opened by a monitoring alert auto-resolve/);
assert.match(ns({ ...open("incident"), status: "In Progress", agent: "a@x" }, { fromAlert: true }).note, /opened by a monitoring alert/);
assert.equal(ns({ ...open("incident"), status: "In Progress", agent: "a@x" }, { canResolve: false }).cta, null);
assert.equal(ns({ ...open("incident"), status: "New", agent: "a@x", first_responded_on: "2026-11-30" }, { canResolve: true }).cta, "resolve", "replied = started");
const res = ns(done("incident"), { autoCloseDays: 7 });
assert.equal(res.cta, "close");
assert.match(res.text, /closes automatically after 7 days/);
assert.match(ns(done("incident")).text, /Close it once the requester confirms/);
assert.equal(incidentReportHref("12"), "/helpdesk/reports/incident-reports?ticket=12");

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
assert.deepEqual(ticketTabs(open("incident"), { rcaTab: true }), ["conversation", "rca", "related", "details"]);
assert.deepEqual(ticketTabs(open("change"), { rcaTab: true }), ["conversation", "rca", "change", "approvals", "related", "details"]);
// header: find root cause for a manager on P1/P2 incidents and failed changes; none on closed / cancelled; none on requests
const p1 = { ...open("incident"), priority: "P1" };
assert.ok(headerActions(p1, { ...mgr, rca: rcaRules(p1, false) }).includes("find_root_cause"));
assert.ok(!headerActions(p1, { canEdit: true, rca: rcaRules(p1, false) }).includes("find_root_cause"), "needs processes:manage");
const failed = { ...open("change"), pir: { outcome: "failed" } };
assert.deepEqual(headerActions(failed, { ...mgr, rca: rcaRules(failed, false) }), [...base, "find_root_cause"]);
const closedP1 = { process: "incident", status: "Closed", priority: "P1" };
assert.deepEqual(headerActions(closedP1, { ...mgr, rca: rcaRules(closedP1, false) }), ["incident_report"], "closed: only the report link");
assert.deepEqual(headerActions(open("service_request"), { ...mgr, rca: rcaRules(open("service_request"), false) }), base);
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
