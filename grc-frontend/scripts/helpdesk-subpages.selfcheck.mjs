// Self-check for the Help Desk Settings / Governance / Integrations sub-page maps and old-URL redirects.
// Run: node scripts/helpdesk-subpages.selfcheck.mjs   (Node 22.18+ strips TypeScript types natively)
import assert from "node:assert/strict";

const { legacyTarget, movedTarget, activeItem, SETTINGS_NAV, SETTINGS_HUB, settingsHref, hubTabOf, categoryLabel } =
  await import(new URL("../src/app/(dashboard)/helpdesk/_subpages.ts", import.meta.url).href);

// r15: ~35 sub-pages became 8 pages with tabs; every old sub-page key is exactly one tab
const OLD_KEYS = ["general", "email", "email-rules", "notifications", "whatsapp", "agents", "teams", "agent-statuses",
  "support-groups", "departments", "roles", "priorities", "priority-matrix", "sla-targets", "sla", "holidays",
  "approval-chains", "cab", "transitions", "escalations", "change-types", "risk-matrix", "ticket-statuses", "ticket-types",
  "categories", "tags", "templates", "custom-fields", "feedback", "rca", "kpis"];
for (const k of OLD_KEYS) assert.ok(hubTabOf(k), `old sub-page ${k} is a tab`);
const tabs = SETTINGS_HUB.flatMap((p) => p.tabs.map((t) => ({ ...t, page: p.key })));
assert.equal(new Set(tabs.map((t) => t.key)).size, tabs.length, "a tab key is used once");
assert.ok(SETTINGS_HUB.length >= 8 && SETTINGS_HUB.length <= 10, `${SETTINGS_HUB.length} pages`);
for (const t of tabs) assert.ok(t.desc && !t.desc.includes("\n") && t.desc.length <= 140, `${t.key}: one-line description`);
for (const p of SETTINGS_HUB) assert.ok(!hubTabOf(p.key) || hubTabOf(p.key).page.key === p.key, `page key ${p.key} never names another page's tab`);
assert.equal(SETTINGS_HUB.find((p) => p.key === "ai").label, "Help Desk AI features");
assert.deepEqual(SETTINGS_HUB.find((p) => p.key === "portal").tabs.map((t) => t.key), ["announcements"]);

// tab URLs: the first tab is the plain page URL; other params are kept
assert.equal(settingsHref("general"), "/helpdesk/settings/general");
assert.equal(settingsHref("priorities"), "/helpdesk/settings/service-levels");
assert.equal(settingsHref("sla", "?sla=at_risk"), "/helpdesk/settings/service-levels?tab=sla&sla=at_risk");
assert.equal(settingsHref("transitions", "?process=change&tab=old"), "/helpdesk/settings/approvals?tab=transitions&process=change");
assert.equal(settingsHref("rca"), "/helpdesk/settings/ai", "old AI settings open Help Desk AI features");
assert.equal(settingsHref("email"), "/helpdesk/settings/channels");
assert.equal(settingsHref("nope"), null);

// old Settings ?tab= links land on their page and tab; other params are kept
assert.equal(legacyTarget("settings", ""), "/helpdesk/settings/general");
assert.equal(legacyTarget("settings", "?tab=priorities"), "/helpdesk/settings/service-levels");
assert.equal(legacyTarget("settings", "?tab=sla"), "/helpdesk/settings/service-levels?tab=sla");
assert.equal(legacyTarget("settings", "?tab=agent-statuses"), "/helpdesk/settings/people?tab=agent-statuses");
assert.equal(legacyTarget("settings", "?tab=email&sub=rules"), "/helpdesk/settings/channels?tab=email-rules&sub=rules");
assert.equal(legacyTarget("settings", "?tab=departments"), "/helpdesk/settings/people?tab=departments");
assert.equal(legacyTarget("settings", "?tab=rca"), "/helpdesk/settings/ai");
assert.equal(legacyTarget("settings", "?tab=agents"), "/helpdesk/settings/people", "Agents & access is the first People tab");
assert.equal(legacyTarget("settings", "?tab=portal"), "/helpdesk/settings/portal", "a new page key opens that page");
assert.equal(legacyTarget("settings", "?tab=evil"), "/helpdesk/settings/general", "unknown tab opens General");
assert.equal(legacyTarget("settings", "?tab=//evil.com"), "/helpdesk/settings/general", "a tab can never build an outside URL");

// old Governance ?tab= links
assert.equal(legacyTarget("governance", ""), "/helpdesk/settings/service-levels?tab=priority-matrix");
assert.equal(legacyTarget("governance", "?tab=priority"), "/helpdesk/settings/service-levels?tab=priority-matrix");
assert.equal(legacyTarget("governance", "?tab=groups"), "/helpdesk/settings/people?tab=support-groups");
assert.equal(legacyTarget("governance", "?tab=risk"), "/helpdesk/settings/approvals?tab=risk-matrix");
assert.equal(legacyTarget("governance", "?tab=sla"), "/helpdesk/settings/service-levels?tab=sla", "SLA is edited in one place");
assert.equal(legacyTarget("governance", "?tab=transitions&process=change"), "/helpdesk/settings/approvals?tab=transitions&process=change");

// integrations root opens the connector catalogue
assert.equal(legacyTarget("integrations", ""), "/helpdesk/integrations/connectors");

// the sub-nav: one item per page, highlighted on the page's URL
const all = SETTINGS_NAV.flatMap((x) => x.items);
assert.deepEqual(all.map((i) => i.key), SETTINGS_HUB.map((p) => p.key), "every page once, in order");
assert.equal(new Set(all.map((i) => i.href)).size, all.length, "no page listed twice");
assert.ok(all.every((i) => !i.elsewhere && i.href.startsWith("/helpdesk/settings/")), "every item opens inside Settings");
assert.equal(activeItem(SETTINGS_NAV, "/helpdesk/settings/service-levels")?.key, "service-levels");
assert.equal(activeItem(SETTINGS_NAV, "/helpdesk/settings/people")?.label, "People & routing");
assert.equal(movedTarget("/helpdesk/teams", "?q=it"), "/helpdesk/settings/people?tab=teams&q=it", "old Teams links land in Settings");

assert.equal(categoryLabel("easm_source"), "External attack surface");
assert.equal(categoryLabel("new_kind"), "New kind");

// connector catalogue: status per provider and the set-up form checks
const { connectorState, validateConnector } =
  await import(new URL("../src/app/(dashboard)/helpdesk/integrations/_connector_state.ts", import.meta.url).href);
assert.equal(connectorState([]), "not_connected");
assert.equal(connectorState([{ status: "connected", consecutive_failures: 0, is_active: true }]), "connected");
assert.equal(connectorState([{ status: "connected" }, { status: "error" }]), "attention", "one failing connection needs attention");
assert.equal(connectorState([{ status: "pending" }]), "attention", "never tested is not connected yet");
assert.equal(connectorState([{ status: "connected", consecutive_failures: 2 }]), "attention");
assert.equal(connectorState([{ status: "connected", is_active: false }]), "attention", "a paused connection is not working");

const F = [
  { key: "console_url", label: "Instance URL", kind: "url", required: true, is_credential: false },
  { key: "password", label: "Password", kind: "password", required: true, is_credential: true },
  { key: "verify", label: "Verify TLS", kind: "toggle", required: true, is_credential: false },
];
assert.match(validateConnector(F, " ", {}, false), /name/);
assert.equal(validateConnector(F, "Prod", { password: "x" }, false), "Instance URL is required.");
assert.match(validateConnector(F, "Prod", { console_url: "javascript:alert(1)", password: "x" }, false), /https:\/\//);
assert.match(validateConnector(F, "Prod", { console_url: "acme.service-now.com", password: "x" }, false), /https:\/\//);
assert.equal(validateConnector(F, "Prod", { console_url: "https://acme.service-now.com" }, false), "Password is required.");
assert.equal(validateConnector(F, "Prod", { console_url: "https://acme.service-now.com" }, true), null, "edit keeps the saved password");
assert.equal(validateConnector(F, "Prod", { console_url: "https://acme.service-now.com", password: "x" }, false), null);
assert.match(validateConnector(F, "x".repeat(121), {}, false), /120/);

// Integrations sub-nav: a tool key never equals a connector category key (Directory sync vs Directory)
const { INTEGRATIONS_TOOLS, CONNECTOR_CATEGORIES, inSentence } =
  await import(new URL("../src/app/(dashboard)/helpdesk/_subpages.ts", import.meta.url).href);
for (const t of INTEGRATIONS_TOOLS) assert.ok(!CONNECTOR_CATEGORIES.some(([k]) => k === t.key), `${t.key} is both a tool and a category`);
assert.equal(inSentence("CMDB"), "CMDB");
assert.equal(inSentence("SIEM"), "SIEM");
assert.equal(inSentence("Endpoint / EDR"), "endpoint / EDR");
assert.equal(inSentence("External attack surface"), "external attack surface");

// Governance ordering and labels
const gov = await import(new URL("../src/app/(dashboard)/helpdesk/admin/governance/_gov_order.ts", import.meta.url).href);
assert.deepEqual(gov.axisOf(["high", "low", "medium"], []), ["low", "medium", "high"], "lowest first, never alphabetical");
assert.deepEqual(gov.axisOf(["very_high", "Low", "very_low", "Medium"], []), ["very_low", "Low", "Medium", "very_high"]);
assert.deepEqual(gov.axisOf(["Likely", "Rare", "Possible"], []), ["Rare", "Possible", "Likely"]);
assert.deepEqual(gov.axisOf([], ["low", "medium", "high"]), ["low", "medium", "high"]);
assert.equal(gov.levelLabel("very_high"), "Very high");
assert.equal(gov.levelLabel("Critical"), "Critical");
assert.equal(gov.riskKey("Very High"), "very_high");
const st = [
  { name: "1", category: "Open", order: 1 }, { name: "2", category: "Open", order: 1 }, { name: "3", category: "Open", order: null },
  { name: "4", category: "Paused", order: 5 }, { name: "5", category: "Resolved", order: 2 },
];
assert.deepEqual(gov.sortStatuses(st).map((r) => r.name), ["1", "2", "3", "4", "5"], "category first, then order");
assert.deepEqual(gov.moveStatus(st, "3", -1), [
  { name: "1", order: 10 }, { name: "3", order: 20 }, { name: "2", order: 30 }, { name: "4", order: 40 }, { name: "5", order: 50 },
], "renumbered so blank/duplicate orders are fixed");
assert.deepEqual(gov.moveStatus(st, "1", -1), [], "first cannot move up");
assert.deepEqual(gov.moveStatus(st, "3", 1), [], "never moves into another category");
const tree = [{ id: 1, name: "Hardware", level: "category", enabled: true, children: [
  { id: 2, name: "Laptop / Desktop", level: "subcategory", enabled: true, children: [
    { id: 3, name: "Battery not charging", level: "item", enabled: true },
    { id: 4, name: "Old item", level: "item", enabled: false }] }] },
  { id: 5, name: "Network", level: "category", enabled: true, children: [] }];
assert.equal(gov.countBelow(tree[0], false), 2);
assert.equal(gov.countBelow(tree[0], true), 3);
const hit = gov.searchTree(tree, "battery", false);
assert.equal(hit.hits, 1);
assert.deepEqual([...hit.show].sort(), [1, 2, 3]);
assert.deepEqual([...hit.open].sort(), [1, 2], "ancestors open so the hit is seen in place");
assert.equal(gov.searchTree(tree, "old item", false).hits, 0, "retired entries are not found unless shown");
assert.equal(gov.searchTree(tree, "  ", false), null);
assert.deepEqual(gov.pathOf(tree, 3), ["Hardware", "Laptop / Desktop"]);

// SLA calendar: SLA policies and Priority targets read the same rule
const cal = await import(new URL("../src/app/(dashboard)/helpdesk/settings/_sla_calendar.ts", import.meta.url).href);
const weekdays = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"].map((d) => ({ workday: d, start_time: "09:00:00", end_time: "17:00:00" }));
assert.equal(cal.workdays(weekdays), "Mon–Fri, 09:00–17:00");
assert.equal(cal.workdays([]), "No working days");
assert.equal(cal.codeRanges(["P2", "P1", "P4", "P5", "P3"]), "P1–P5");
assert.equal(cal.codeRanges(["P1", "P2", "P4"]), "P1–P2, P4");
const pol = { process: "incident", service_days: weekdays, priorities: ["P1", "P2", "P3", "P4", "P5"].map((c) => ({ code: c, round_the_clock: c <= "P2" })) };
assert.deepEqual(cal.calendarLines(pol), [
  { who: "P1–P2", when: "24×7 (round the clock)", always: true },
  { who: "P3–P5", when: "Mon–Fri, 09:00–17:00", always: false },
]);
assert.deepEqual(cal.calendarLines({ ...pol, priorities: [{ code: "P3" }] }), [{ who: "All priorities", when: "Mon–Fri, 09:00–17:00", always: false }]);
assert.equal(cal.businessHoursOf([pol], "incident"), "Mon–Fri, 09:00–17:00");
assert.equal(cal.businessHoursOf([{ ...pol, enabled: false }], "incident"), null);
const lists = [
  { name: "1", holiday_list_name: "2027", holidays: [{ holiday_date: "2027-08-14", description: "Independence Day" }] },
  { name: "2", holiday_list_name: "2026", holidays: [{ holiday_date: "2026-12-25", description: "Quaid Day" },
    { holiday_date: "2026-12-27", weekly_off: true }, { holiday_date: "2026-03-23", description: "Pakistan Day" }] },
];
assert.deepEqual(cal.holidaysInYear(lists, 2026).map((h) => h.date), ["2026-03-23", "2026-12-25"], "this year's public holidays only");
assert.equal(cal.holidaysInYear(lists, 2025).length, 0);

console.log("helpdesk-subpages self-check: ok");
