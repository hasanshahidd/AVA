// qa5 A2/A3: AI text and change plans keep their structure. Run: node scripts/helpdesk-ai-text.selfcheck.mjs (Node 22.18+).
import assert from "node:assert/strict";

const SRC = new URL("../src/", import.meta.url).href;
const { aiMarkdownToHtml, separateBlocks } = await import(SRC + "components/editor/content.ts");
const { planHtml } = await import(SRC + "app/(dashboard)/helpdesk/changes/_steps.ts");

// A2: Resolve "Fill with AI" notes, exactly as the AI writes them (each heading on its own line, no blank lines)
const notes = [
  "**What was wrong**",
  "The print spooler on PRN-03 had crashed, so jobs queued but never printed.",
  "**What was done**",
  "1. Restarted the print spooler service.",
  "2. Cleared the stuck jobs from the queue.",
  "3. Updated the printer driver to 6.2.",
  "**How it was verified**",
  "The requester printed a test page successfully.",
  "**Follow-up**",
  "None.",
].join("\n");
const html = aiMarkdownToHtml(notes).replace(/\n/g, "");
assert.equal(html,
  "<p><strong>What was wrong</strong></p><p>The print spooler on PRN-03 had crashed, so jobs queued but never printed.</p>"
  + "<p><strong>What was done</strong></p><ol><li>Restarted the print spooler service.</li><li>Cleared the stuck jobs from the queue.</li>"
  + "<li>Updated the printer driver to 6.2.</li></ol>"
  + "<p><strong>How it was verified</strong></p><p>The requester printed a test page successfully.</p>"
  + "<p><strong>Follow-up</strong></p><p>None.</p>");
assert.ok(!/<li>[^<]*<strong>/.test(html), "no heading folded into a list item");
// heading and text on one line still make separate sections
const inline = aiMarkdownToHtml("**What was wrong** Disk full.\n**What was done**\n1. Cleared logs.\n2. Restarted.\n**How it was verified** Works.\n**Follow-up** None.").replace(/\n/g, "");
assert.equal(inline, "<p><strong>What was wrong</strong> Disk full.</p><p><strong>What was done</strong></p><ol><li>Cleared logs.</li>"
  + "<li>Restarted.</li></ol><p><strong>How it was verified</strong> Works.</p><p><strong>Follow-up</strong> None.</p>");
// already well-spaced Markdown and code fences are untouched
assert.equal(separateBlocks("a\n\n- x\n- y\n\nb"), "a\n\n- x\n- y\n\nb");
assert.equal(separateBlocks("```\n**x**\n1. y\n```"), "```\n**x**\n1. y\n```");

// A3: change plan steps show as a numbered list
const ol = (...s) => `<ol>${s.map((x) => `<li>${x}</li>`).join("")}</ol>`;
assert.equal(planHtml("Fail over to secondary firewall\nSwap PSU\nFail back", true), ol("Fail over to secondary firewall", "Swap PSU", "Fail back"), "one step per line (text)");
assert.equal(planHtml("<p>Fail over</p><p>Swap PSU</p><p>Fail back</p>", true), ol("Fail over", "Swap PSU", "Fail back"), "one step per line (editor paragraphs)");
assert.equal(planHtml("<p>Fail over<br>Swap PSU</p>", true), ol("Fail over", "Swap PSU"), "one step per line (soft breaks)");
assert.equal(planHtml("1. Fail over to secondary firewall. 2. Swap PSU. 3. Fail back.", true), ol("Fail over to secondary firewall.", "Swap PSU.", "Fail back."), "inline 1. 2. 3.");
assert.equal(planHtml("<p>1. Fail over to secondary firewall. 2. Swap PSU. 3. Fail back.</p>", true), ol("Fail over to secondary firewall.", "Swap PSU.", "Fail back."), "inline in a paragraph");
assert.equal(planHtml("<ol><li>Fail over to secondary firewall. 2. Swap PSU. 3. Fail back.</li></ol>", true), ol("Fail over to secondary firewall.", "Swap PSU.", "Fail back."), "#298: one list item holding the rest");
assert.equal(planHtml("1. Back up\n2. Patch", true), ol("Back up", "Patch"));
assert.equal(planHtml("Upgrade to version 2. Then reboot.", true), "Upgrade to version 2. Then reboot.", "a sentence is not a list");
assert.equal(planHtml("<p>Restore the config.</p><p>Reboot.</p>"), "<p>Restore the config.</p><p>Reboot.</p>", "not a plan: lines stay paragraphs");
assert.equal(planHtml("<h2>Plan</h2><p>a</p><p>b</p>", true), "<h2>Plan</h2><p>a</p><p>b</p>", "richer HTML is left alone");
assert.equal(planHtml("<ol><li>a</li><li>b</li></ol>", true), ol("a", "b"));
assert.equal(planHtml("a < c & d\ne", true), ol("a &lt; c &amp; d", "e"), "plain text is escaped");

console.log("helpdesk-ai-text self-check: ok");
