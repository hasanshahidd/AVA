// Self-check for the Help Desk Settings / Governance / Integrations sub-page maps and old-URL redirects.
// Run: node scripts/helpdesk-subpages.selfcheck.mjs   (Node 22.18+ strips TypeScript types natively)
import assert from "node:assert/strict";

const { legacyTarget, activeItem, SETTINGS_NAV, GOVERNANCE_NAV, categoryLabel } =
  await import(new URL("../src/app/(dashboard)/helpdesk/_subpages.ts", import.meta.url).href);

// old Settings ?tab= links land on their sub-page; other params are kept
assert.equal(legacyTarget("settings", ""), "/helpdesk/settings/general");
assert.equal(legacyTarget("settings", "?tab=priorities"), "/helpdesk/settings/priorities");
assert.equal(legacyTarget("settings", "?tab=sla"), "/helpdesk/settings/sla");
assert.equal(legacyTarget("settings", "?tab=agent-statuses"), "/helpdesk/settings/agent-statuses");
assert.equal(legacyTarget("settings", "?tab=email&sub=rules"), "/helpdesk/settings/email-rules?sub=rules");
assert.equal(legacyTarget("settings", "?tab=departments"), "/helpdesk/admin/governance/departments", "departments live in Governance");
assert.equal(legacyTarget("settings", "?tab=rca"), "/helpdesk/settings/rca");
assert.equal(legacyTarget("settings", "?tab=evil"), "/helpdesk/settings/general", "unknown tab opens General");
assert.equal(legacyTarget("settings", "?tab=//evil.com"), "/helpdesk/settings/general", "a tab can never build an outside URL");

// old Governance ?tab= links
assert.equal(legacyTarget("governance", ""), "/helpdesk/admin/governance/priority-matrix");
assert.equal(legacyTarget("governance", "?tab=priority"), "/helpdesk/admin/governance/priority-matrix");
assert.equal(legacyTarget("governance", "?tab=groups"), "/helpdesk/admin/governance/support-groups");
assert.equal(legacyTarget("governance", "?tab=risk"), "/helpdesk/admin/governance/risk-matrix");
assert.equal(legacyTarget("governance", "?tab=sla"), "/helpdesk/settings/sla", "SLA is edited in one place: Settings");
assert.equal(legacyTarget("governance", "?tab=transitions&process=change"), "/helpdesk/admin/governance/transitions?process=change");

// integrations root opens the connector catalogue
assert.equal(legacyTarget("integrations", ""), "/helpdesk/integrations/connectors");

// the sub-nav highlights the item the path belongs to; cross-area links are never "active"
assert.equal(activeItem(SETTINGS_NAV, "/helpdesk/settings/sla")?.key, "sla");
assert.equal(activeItem(SETTINGS_NAV, "/helpdesk/settings/sla-targets")?.key, "sla-targets", "longest match wins");
assert.equal(activeItem(SETTINGS_NAV, "/helpdesk/settings/email")?.key, "email");
assert.equal(activeItem(SETTINGS_NAV, "/helpdesk/admin/governance/departments"), null);
assert.equal(activeItem(GOVERNANCE_NAV, "/helpdesk/admin/governance/cab")?.key, "cab");

// one home per concept: a key managed in one area is only a link in the other
const own = (nav) => new Set(nav.flatMap((x) => x.items).filter((i) => !i.elsewhere).map((i) => i.key));
const sOwn = own(SETTINGS_NAV), gOwn = own(GOVERNANCE_NAV);
for (const k of sOwn) assert.ok(!gOwn.has(k), `${k} is managed in both Settings and Governance`);
for (const it of [...SETTINGS_NAV, ...GOVERNANCE_NAV].flatMap((x) => x.items).filter((i) => i.elsewhere)) {
  assert.ok((it.elsewhere === "Governance" ? gOwn : sOwn).has(it.key), `${it.key} links to an area that does not manage it`);
}
for (const k of ["priorities", "sla"]) assert.ok(sOwn.has(k));
for (const k of ["priority-matrix", "categories", "departments", "support-groups"]) assert.ok(gOwn.has(k));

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

console.log("helpdesk-subpages self-check: ok");
