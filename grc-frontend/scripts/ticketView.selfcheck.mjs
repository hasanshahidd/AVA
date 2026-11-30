// Self-check for the ticket page's per-process tabs and actions. Run: node scripts/ticketView.selfcheck.mjs (Node 22.18+).
import assert from "node:assert/strict";
import { TAB_SUB, aiMenu, headerActions, incidentReportHref, isClosed, isFinished, nextStep, pickTab, processLabel, tabLabel, ticketTabs } from "../src/app/(dashboard)/helpdesk/tickets/[name]/_view.ts";
import { WHY_CHANGE, WHY_ENDED, WHY_REQUEST, rcaRules } from "../src/app/(dashboard)/helpdesk/tickets/[name]/_rca_rules.ts";

const open = (process) => ({ process, status: "Open", status_category: "Open" });
const done = (process) => ({ process, status: "Resolved", status_category: "Resolved" });

// tabs adapt to the process
assert.deepEqual(ticketTabs(open("incident")), ["conversation", "rca", "related", "details"], "every incident runs its own RCA (owner 30 Nov)");
assert.deepEqual(ticketTabs(open("incident"), { isMajor: true }), ["conversation", "rca", "related", "details"]);
assert.deepEqual(ticketTabs(open("problem")), ["conversation", "rca", "related", "details"], "r14: Conversation first on every process");
assert.deepEqual(ticketTabs(open("change")), ["conversation", "change", "related", "details"], "plan, risk, CAB, release: numbered Change steps");
assert.equal(tabLabel("approvals", open("service_request")), "Approvals");
assert.equal(tabLabel("rca", open("problem")), "Root cause");
for (const k of Object.keys(TAB_SUB)) assert.ok(TAB_SUB[k].length > 10, `${k} explains itself`);
assert.deepEqual(ticketTabs(open("service_request")), ["conversation", "work", "related", "details"], "r14: fulfilment is the Work tab");
assert.deepEqual(ticketTabs(open("service_request"), { hasApproval: true }), ["conversation", "work", "related", "details"], "its approval sits in Work");
assert.equal(pickTab("approvals", ticketTabs(open("service_request"), { hasApproval: true })), "work", "old ?tab=approvals links land on Work");
assert.equal(tabLabel("change", open("change")), "Work");
assert.deepEqual(ticketTabs({ process: null }), ["conversation", "rca", "related", "details"], "no process reads as an incident");

// a URL tab the ticket doesn't have falls back
const pt = ticketTabs(open("problem"));
assert.equal(pickTab("rca", pt), "rca");
assert.equal(pickTab("problem", pt), "rca", "old ?tab=problem links open Root cause");
assert.equal(pickTab(null, pt), "conversation", "r14: a problem opens on Conversation too");
assert.equal(pickTab("change", pt), "conversation", "a tab the problem lacks falls back to its first tab");
assert.equal(pickTab("nonsense", ticketTabs(open("incident"))), "conversation");

// finished = resolved, closed or cancelled
assert.equal(isFinished(done("incident")), true);
assert.equal(isFinished({ status: "Closed" }), true);
assert.equal(isFinished({ status: "Cancelled", status_category: "Resolved" }), true);
assert.equal(isFinished(open("incident")), false);

// header actions: only what can be used on this process in this state (qa7 #9)
const mgr = { canEdit: true, canManage: true };
const base = ["reply", "escalate", "macro"];
assert.deepEqual(headerActions(open("incident"), mgr), [...base, "convert_problem", "raise_change", "declare_major", "find_root_cause"]);
assert.deepEqual(headerActions(done("incident"), mgr), ["reply", "find_root_cause"], "resolved: reply, and it may still look for its cause");
assert.deepEqual(headerActions(open("incident"), { canEdit: true }), [...base, "find_root_cause"], "convert / change / declare need processes:manage");
assert.deepEqual(headerActions(open("incident"), { ...mgr, isChild: true }), [...base, "convert_problem", "raise_change", "find_root_cause"], "a child of a major is not declared again");
assert.deepEqual(headerActions(open("incident"), { ...mgr, isMajor: true }), [...base, "convert_problem", "raise_change", "find_root_cause"]);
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
assert.equal(inc.rca, null, "every incident runs its own RCA");
assert.match(inc.kb, /once the ticket is resolved/);
// owner G2: a problem's AI is about the investigation: no reply draft, no resolution
assert.deepEqual(ids(aiMenu(open("problem"), {})), ["rca", "fill_record", "summary", "kb"]);
const prob = off(aiMenu(open("problem"), { canEdit: true, canManage: true }));
assert.equal(prob.rca, null);
assert.equal(prob.fill_record, null);
assert.match(off(aiMenu(open("problem"), { canEdit: true })).fill_record, /problem-management/);
const fin = off(aiMenu(done("problem"), { canEdit: false }));
assert.equal(fin.kb, null);
assert.match(fin.rca, /edit rights/);
assert.match(off(aiMenu(done("service_request"), {})).resolution, /already resolved/);
assert.equal(off(aiMenu(done("problem"), { canEdit: true })).rca, null, "a resolved problem may still run its RCA (rd-rca-kb)");
assert.match(off(aiMenu({ ...cancelled, process: "incident" }, { canEdit: true })).reply, /closed/);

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

// RCA per ITIL process (mirrors backend root_cause.rules; tests/test_helpdesk_root_cause.py). owner 30 Nov: every
// incident runs its own full RCA; find = "Track as a problem" may run now; a failed change goes through a problem.
const r = (t, linked = false) => { const x = rcaRules(t, linked); return [x.mode, x.tab, x.find]; };
assert.deepEqual(r(open("problem")), ["own", true, false]);
assert.deepEqual(r({ ...open("incident"), is_major: true }), ["own", true, true]);
assert.deepEqual(r(open("incident")), ["own", true, true], "every incident: its own RCA, and it may be tracked as a problem");
assert.deepEqual(r({ ...open("incident"), priority: "P5 – Planning" }), ["own", true, true], "whatever its priority");
assert.deepEqual(r(open("incident"), true), ["own", true, false], "already tracked as a problem");
assert.deepEqual(r({ process: "incident", status: "Closed", priority: "P2" }), ["own", true, false], "closed: view only");
assert.deepEqual(r({ process: "incident", status: "Cancelled" }, true), ["own", true, false]);
assert.deepEqual(r(done("incident")), ["own", true, true], "a resolved incident may still look for its cause");
assert.deepEqual(r({ ...open("change"), pir: { outcome: "failed" } }), ["problem", true, true]);
assert.deepEqual(r({ ...open("change"), pir: JSON.stringify({ outcome: "rolled_back" }) }), ["problem", true, true]);
assert.deepEqual(r({ ...open("change"), pir: { outcome: "successful" } }), ["problem", false, false]);
assert.deepEqual(r(open("change")), ["problem", false, false]);
assert.deepEqual(r({ process: "change", status: "Closed", pir: { outcome: "failed" } }), ["problem", true, false]);
assert.deepEqual(r(open("service_request")), ["none", false, false]);
assert.deepEqual(r(open("service_request"), true), ["none", false, false], "never, even when linked");
assert.equal(rcaRules(open("change"), false).why, WHY_CHANGE);
assert.equal(rcaRules({ process: "incident", status: "Closed" }, false).why, WHY_ENDED);

// tabs: a failed change shows its problem's RCA tab
assert.deepEqual(ticketTabs(open("change"), { rcaTab: true }), ["conversation", "rca", "change", "related", "details"]);
// header "Find root cause": on an incident (edit rights) it runs the RCA on the incident; on a failed change
// (manager) it raises the problem; none on closed / cancelled; none on requests
const p1 = { ...open("incident"), priority: "P1" };
assert.ok(headerActions(p1, { canEdit: true, rca: rcaRules(p1, false) }).includes("find_root_cause"));
assert.ok(!headerActions(p1, { rca: rcaRules(p1, false) }).includes("find_root_cause"), "needs edit rights");
const failed = { ...open("change"), pir: { outcome: "failed" } };
assert.deepEqual(headerActions(failed, { ...mgr, rca: rcaRules(failed, false) }), [...base, "find_root_cause"]);
assert.ok(!headerActions(failed, { canEdit: true, rca: rcaRules(failed, false) }).includes("find_root_cause"), "a change's needs processes:manage");
const closedP1 = { process: "incident", status: "Closed", priority: "P1" };
assert.deepEqual(headerActions(closedP1, { ...mgr, rca: rcaRules(closedP1, false) }), ["incident_report"], "closed: only the report link");
assert.deepEqual(headerActions(open("service_request"), { ...mgr, rca: rcaRules(open("service_request"), false) }), base);
assert.deepEqual(headerActions({ process: "problem", status: "Closed" }, mgr), [], "no Run RCA on a closed problem");
// AI menu
const ai = (t, linked, o = {}) => aiMenu(t, { canEdit: true, canManage: true, ...o, rca: rcaRules(t, linked) }).find((i) => i.id === "rca");
assert.deepEqual([ai(open("incident"), false).label, ai(open("incident"), false).disabled], ["Run root-cause analysis", undefined]);
assert.match(ai(open("incident"), false, { canEdit: false }).disabled, /edit rights/);
assert.deepEqual([ai({ process: "incident", status: "Cancelled" }, false).label, ai({ process: "incident", status: "Cancelled" }, false).disabled],
  ["View root cause", undefined], "cancelled: view only, never a new run");
assert.equal(ai(open("service_request"), false).disabled, WHY_REQUEST);
assert.equal(ai(open("change"), false).disabled, WHY_CHANGE);
assert.equal(ai({ process: "problem", status: "Closed" }, false).label, "View root cause");
assert.equal(ai(open("problem"), false).label, "Run root-cause analysis");

console.log("ticketView self-check: ok");

// r14: system events fold into one line; the #82 team ping-pong becomes one group
{
  const { foldSystem, systemSummary } = await import("../src/app/(dashboard)/helpdesk/tickets/[name]/_timeline.ts");
  const ev = ["SLA escalation L2: first-response SLA breached", "moved to team Support Rotation",
    "Moved to Support Rotation: auto-assigned to admin@caiva.io", "moved to team Finance Ops", "cleared team",
    "moved to team IT Helpdesk", "assigned to Tahir.Ikram@caiva.io", "cleared team"];
  assert.equal(systemSummary(ev), "8 system events (escalations, team moves, assignments)");
  assert.deepEqual(foldSystem(ev), [{ kind: "one", index: 0 }, { kind: "group", indexes: [1, 2, 3, 4, 5] },
    { kind: "one", index: 6 }, { kind: "one", index: 7 }]);
  assert.deepEqual(foldSystem(["moved to team A", "moved to team B"]), [{ kind: "one", index: 0 }, { kind: "one", index: 1 }], "two moves stay as they are");
  assert.equal(systemSummary(["replied"]), "1 system event");
}
console.log("r14 timeline fold self-check: ok");

// r14: Resolve's Fill with AI (replace a few words after a confirm, else insert below) and remediation steps
{
  const { aiNotesAction, remediationSteps } = await import("../src/app/(dashboard)/helpdesk/tickets/[name]/_resolve_ai.ts");
  assert.equal(aiNotesAction(""), "fill");
  assert.equal(aiNotesAction("<p><br></p>"), "fill", "an empty editor counts as empty");
  assert.equal(aiNotesAction("<p>rebooted it</p>"), "ask", "a few words: replace after a confirm");
  assert.equal(aiNotesAction("<p>" + "Replaced the faulty SFP on core switch two and re-ran the test. ".repeat(2) + "</p>"), "insert");
  assert.deepEqual(remediationSteps("Patch now.\n\n1. Download **KB5034441**\n2. Install it\n- Reboot the host\nnot a step"),
    ["Download KB5034441", "Install it", "Reboot the host"]);
  assert.deepEqual(remediationSteps("<ol><li>Stop the service</li><li>Apply the patch</li></ol>"), ["Stop the service", "Apply the patch"]);
}
console.log("r14 resolve self-check: ok");
