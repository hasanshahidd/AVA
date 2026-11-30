// Self-check for the ticket page's per-process tabs and actions. Run: node scripts/ticketView.selfcheck.mjs (Node 22.18+).
import assert from "node:assert/strict";
import { aiMenu, headerActions, incidentReportHref, isClosed, isFinished, nextStep, pickTab, processLabel, ticketTabs } from "../src/app/(dashboard)/helpdesk/tickets/[name]/_view.ts";

const open = (process) => ({ process, status: "Open", status_category: "Open" });
const done = (process) => ({ process, status: "Resolved", status_category: "Resolved" });

// tabs adapt to the process
assert.deepEqual(ticketTabs(open("incident")), ["conversation", "related", "details", "activity"], "the incident report is in Reports (owner #26)");
assert.deepEqual(ticketTabs(open("incident"), { isMajor: true }), ["conversation", "rca", "related", "details", "activity"]);
assert.deepEqual(ticketTabs(open("problem")), ["conversation", "problem", "rca", "related", "details", "activity"]);
assert.deepEqual(ticketTabs(open("change")), ["conversation", "change", "approvals", "related", "details", "activity"]);
assert.deepEqual(ticketTabs(open("service_request")), ["conversation", "related", "details", "activity"]);
assert.deepEqual(ticketTabs(open("service_request"), { hasApproval: true }), ["conversation", "approvals", "related", "details", "activity"]);
assert.deepEqual(ticketTabs({ process: null }), ["conversation", "related", "details", "activity"], "no process reads as an incident");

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
assert.deepEqual(headerActions(open("problem"), { ...mgr, rcaApproved: true }), [...base, "raise_change", "run_rca"], "a problem's report is not an incident report");
assert.deepEqual(headerActions(open("incident"), { isMajor: true, rcaApproved: true }), [...base, "incident_report"], "a viewer still reaches the report");
assert.ok(headerActions({ ...open("incident"), priority: "P2 – High" }, { rcaApproved: true }).includes("incident_report"));
assert.ok(!headerActions({ ...open("incident"), priority: "P3 – Medium" }, { rcaApproved: true }).includes("incident_report"), "P3+: no report");
assert.ok(!headerActions({ ...open("incident"), priority: "P1 – Critical" }, {}).includes("incident_report"), "needs an approved RCA");
assert.deepEqual(headerActions(open("change"), mgr), base);
assert.ok(!headerActions(open("service_request"), mgr).includes("convert_problem"), "no Convert to problem on a service request");
const cancelled = { process: "problem", status: "Cancelled", status_category: "Closed" };
assert.deepEqual(headerActions(cancelled, { ...mgr, rcaApproved: true }), [], "cancelled problem #309: no Run RCA / Raise change / Reply");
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
assert.match(off(aiMenu(done("problem"), { canEdit: true })).rca, /finished/);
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

console.log("ticketView self-check: ok");
