// Self-check for the Help Desk URL-state + draft helpers (no test runner in this frontend).
// Run: node scripts/helpdesk-nav.selftest.mjs   (Node 22.18+ strips TypeScript types natively)
import assert from "node:assert/strict";
import { register } from "node:module";

const SRC = new URL("../src/", import.meta.url).href;
// resolve the app's extensionless and "@/..." imports to the .ts sources
register(
  "data:text/javascript," +
    encodeURIComponent(`
const SRC = ${JSON.stringify(SRC)};
export async function resolve(spec, ctx, next) {
  if (spec.startsWith("@/")) spec = SRC + spec.slice(2);
  try { return await next(spec, ctx); } catch (e) {
    if (/^(\\.|file:)/.test(spec) && !/\\.[cm]?[jt]sx?$/.test(spec)) return next(spec + ".ts", ctx);
    throw e;
  }
}`),
);

const { withParams, readParam } = await import(SRC + "lib/queryString.ts");
const { readWizard, wizardSearch } = await import(SRC + "app/(dashboard)/helpdesk/portal/request/_wizard_url.ts");
const { draftHasContent } = await import(SRC + "app/(dashboard)/helpdesk/_draft.ts");
const { matchArticles } = await import(SRC + "app/(dashboard)/helpdesk/_kb_match.ts");

// withParams: set, replace, delete, keep unrelated keys, empty result
assert.equal(withParams("", { tab: "runs" }), "?tab=runs");
assert.equal(withParams("?tab=runs&q=Help%20Desk", { tab: "templates" }), "?tab=templates&q=Help+Desk");
assert.equal(withParams("?tab=runs&new=1", { new: null }), "?tab=runs");
assert.equal(withParams("?new=1", { new: "" }), "");

// readParam: fallback when missing, empty or not allowed; validator function
assert.equal(readParam("", "tab", "general"), "general");
assert.equal(readParam("?tab=", "tab", "general"), "general");
assert.equal(readParam("?tab=email", "tab", "general", ["general", "email"]), "email");
assert.equal(readParam("?tab=evil", "tab", "general", ["general", "email"]), "general");
assert.equal(readParam("?month=2026-13", "month", "", (v) => /^\d{4}-(0[1-9]|1[0-2])$/.test(v)), "");
assert.equal(readParam("?month=2026-11", "month", "", (v) => /^\d{4}-(0[1-9]|1[0-2])$/.test(v)), "2026-11");

// wizard position: clamp the step, round-trip, keep foreign params, drop step 0
assert.deepEqual(readWizard("?step=3&cat=c1&svc=s2&item=item-9"), { step: 3, cat: "c1", svc: "s2", item: "item-9" });
assert.equal(readWizard("?step=99").step, 4);
assert.equal(readWizard("?step=-2").step, 0);
assert.equal(readWizard("?step=abc").step, 0);
assert.equal(readWizard("?step=1.5").step, 0);
const w = { step: 2, cat: "c1", svc: "s2", item: null };
assert.deepEqual(readWizard(wizardSearch("", w)), w);
assert.equal(wizardSearch("?x=1&step=3&item=i", { step: 0, cat: null, svc: null, item: null }), "?x=1");
// KB matching: a two-word request needs two words in the title; drafts never show
const arts = [{ title: "VPN access from home" }, { title: "Request application access in SAP" },
  { title: "Shared mailbox access" }, { title: "Application access (draft)", status: "Draft" }, { title: "Replace a laptop battery" }];
assert.deepEqual(matchArticles("Application Access", arts).map((a) => a.title), ["Request application access in SAP"]);
assert.deepEqual(matchArticles("New laptop", arts).map((a) => a.title), ["Replace a laptop battery"]);
assert.deepEqual(matchArticles("help", arts), []);

// the entry left when a pick advances the step keeps that pick, so Back shows it selected (step 0 included)
const left = { step: 0, cat: "c1", svc: null, item: null };
assert.equal(wizardSearch("", left), "?cat=c1");
assert.deepEqual(readWizard(wizardSearch("", left)), left);

// draft content: editor HTML with no text is empty; arrays/objects count when filled
const keys = ["subject", "description", "linkedIncs", "cf", "ci"];
assert.equal(draftHasContent(null, keys), false);
assert.equal(draftHasContent({ subject: "  ", description: "<p></p>", linkedIncs: [], cf: {}, ci: null }, keys), false);
assert.equal(draftHasContent({ description: "<p>&nbsp;</p>" }, keys), false);
assert.equal(draftHasContent({ description: "<p>VPN down</p>" }, keys), true);
assert.equal(draftHasContent({ subject: "Laptop" }, keys), true);
assert.equal(draftHasContent({ linkedIncs: [12] }, keys), true);
assert.equal(draftHasContent({ cf: { asset_tag: "" } }, keys), false);
assert.equal(draftHasContent({ cf: { asset_tag: "A-1" } }, keys), true);
assert.equal(draftHasContent({ process: "change" }, keys), false); // a non-content key alone is not a draft

console.log("helpdesk-nav selftest: all checks passed");
