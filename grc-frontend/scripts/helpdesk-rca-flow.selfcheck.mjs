// Self-check: the root cause on the ticket stepper and the Resolve pre-fill from an APPROVED RCA (r13, item 11).
// Run: node scripts/helpdesk-rca-flow.selfcheck.mjs   (Node 22.18+ strips TypeScript types natively)
import assert from "node:assert/strict";
import { register } from "node:module";

const SRC = new URL("../src/", import.meta.url).href;
register("data:text/javascript," + encodeURIComponent(`
export async function resolve(spec, ctx, next) {
  try { return await next(spec, ctx); } catch (e) {
    if (/^(\.|file:)/.test(spec) && !/\.[cm]?[jt]sx?$/.test(spec)) return next(spec + ".ts", ctx);
    throw e;
  }
}`));
const { FROM_RCA_CODE, flowPosition, rcaSub, resolvePrefill } = await import(SRC + "app/(dashboard)/helpdesk/_flows.ts");

const inc = { process: "incident", status: "In Progress", status_category: "Open", agent: "a@x" };
const approved = { status: "done", approved_by: "m@x", approved_root_cause: "<p>Expired TLS cert on the proxy</p>",
  report: { probable_cause: { statement: "draft words" }, fix_steps: [{ action: "Renew the cert" }, { action: "Restart <proxy>" }] } };
const codes = ["Solved (permanently)", "Solved (workaround)"];

// stepper sub-line: incident under Work, problem under Root cause, failed change under Review, requests none
assert.deepEqual(rcaSub(inc, null), { step: "work", text: "Root cause: not analysed", action: "Find root cause" });
assert.deepEqual(rcaSub(inc, { status: "done" }), { step: "work", text: "Draft, waiting for approval", action: "Review" });
assert.deepEqual(rcaSub(inc, approved), { step: "work", text: "Approved · Expired TLS cert on the proxy", action: "View" });
assert.equal(rcaSub({ process: "problem" }, null).step, "rca");
assert.equal(rcaSub({ process: "change", pir: { outcome: "failed" } }, null).action, "Find root cause");
assert.equal(rcaSub({ process: "change", pir: { outcome: "successful" } }, null), null);
assert.equal(rcaSub({ process: "service_request" }, null), null);

// the Next line on Work mentions the root cause
const work = flowPosition(inc, { canResolve: true });
assert.match(work.next.text, /run Find root cause first/);
assert.match(flowPosition(inc, { canResolve: true, rcaApproved: true }).next.text, /approved root cause fills the resolution notes/);

// pre-fill: approved only, never over typed text, code only when offered
const p = resolvePrefill(approved, { code: "", notes: "" }, codes);
assert.equal(p.code, FROM_RCA_CODE);
assert.equal(p.notes, "<p><strong>Root cause:</strong> Expired TLS cert on the proxy</p><p><strong>Fix:</strong></p><ol><li>Renew the cert</li><li>Restart &lt;proxy&gt;</li></ol>");
assert.deepEqual(resolvePrefill({ ...approved, approved_by: null }, { code: "", notes: "" }, codes), {}, "a draft fills nothing");
assert.deepEqual(resolvePrefill(null, { code: "", notes: "" }, codes), {});
assert.equal(resolvePrefill(approved, { code: "", notes: "<p>I rebooted it</p>" }, codes).notes, undefined, "typed notes stay");
assert.equal(resolvePrefill(approved, { code: "Duplicate", notes: "" }, codes).code, undefined, "a picked code stays");
assert.equal(resolvePrefill(approved, { code: "", notes: "" }, ["Other"]).code, undefined, "only a code the tenant offers");
assert.equal(resolvePrefill({ ...approved, report: null }, { code: "", notes: "" }, codes).code, undefined, "no fix steps: no code");

console.log("helpdesk-rca-flow self-check: ok");
