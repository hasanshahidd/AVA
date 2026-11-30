// Self-check for "Fill with AI" auto-fill: which suggestions are written into a form. Run: node scripts/aiFill.selfcheck.mjs
import assert from "node:assert/strict";
import { autoFillable, fillBefore, normFill } from "../src/app/(dashboard)/helpdesk/_ai_fill.ts";

const s = (field, value, source = "ai") => ({ field, value, source });
const ids = (xs) => xs.map((x) => x.field);
const base = { initial: {}, filled: {}, undone: new Set(), fresh: true };

// empty fields are filled; the person's own values never are
assert.deepEqual(ids(autoFillable([s("team", "Print"), s("subject", "Jam")], { ...base, current: { team: "", subject: "My words" }, initial: { team: "", subject: "" } })), ["team"]);
// a new form's untouched default (process = incident) may be replaced; an existing record's stored value may not
assert.deepEqual(ids(autoFillable([s("process", "service_request")], { ...base, current: { process: "incident" }, initial: { process: "incident" } })), ["process"]);
assert.deepEqual(ids(autoFillable([s("process", "service_request")], { ...base, fresh: false, current: { process: "incident" }, initial: { process: "incident" } })), []);
// a field the person changed after opening is theirs even on a new form
assert.deepEqual(ids(autoFillable([s("urgency", "high")], { ...base, current: { urgency: "low" }, initial: { urgency: "" } })), []);
// a later answer may replace what an earlier fill wrote, as long as the person left it alone
assert.deepEqual(ids(autoFillable([s("team", "Network")], { ...base, fresh: false, current: { team: "Print" }, filled: { team: "Print" } })), ["team"]);
// ...but not once they edited it, and never a field they undid
assert.deepEqual(ids(autoFillable([s("team", "Network")], { ...base, fresh: false, current: { team: "Desk" }, filled: { team: "Print" } })), []);
assert.deepEqual(ids(autoFillable([s("team", "Network")], { ...base, current: { team: "" }, undone: new Set(["team"]) })), []);
// a value already in place is not "filled" again; booleans and numbers compare as text
assert.deepEqual(ids(autoFillable([s("sla", 4), s("approval", true)], { ...base, current: { sla: "4", approval: false }, initial: { sla: "", approval: "false" } })), ["approval"]);
assert.equal(normFill(null), "");
// deploy 4: Undo restores what the field held before the first fill, read at fill time
assert.deepEqual(fillBefore(["impact", "department"], { impact: "", department: "3" }, {}, ""), { impact: "", department: "3" });
assert.deepEqual(fillBefore(["impact"], { impact: "high" }, { impact: { before: "" } }, ""), { impact: "" });
assert.equal(normFill("  x "), "x");

// r13 (owner): the AI runs only on "Fill with AI": no timer-driven ask in the agent or the portal fill
import { readFileSync } from "node:fs";
for (const f of ["_ai_assist.tsx", "portal/_ai_fill.tsx", "_ai_scope.tsx"]) {
  const src = readFileSync(new URL(`../src/app/(dashboard)/helpdesk/${f}`, import.meta.url), "utf8");
  assert.ok(!/DEBOUNCE|setTimeout\(/.test(src), `${f} must not ask the AI on its own`);
}

console.log("aiFill self-check: ok");
