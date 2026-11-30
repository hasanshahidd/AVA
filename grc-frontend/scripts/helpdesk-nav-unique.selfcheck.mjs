// Self-check (r13, owner): every Help Desk page sits in exactly ONE menu place. Fails when two entries of the
// Help Desk sidebar (Agent Console, Service Desk Admin, End-user Portal) and the Settings sub-nav point to the
// same route, or when a Settings item opens a page outside the hub. Run: node scripts/helpdesk-nav-unique.selfcheck.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const src = new URL("../src/", import.meta.url);
const sidebar = readFileSync(new URL("components/layout/Sidebar.tsx", src), "utf8");
// the Help Desk block of `navigation`: from its name to the next top-level entry
const start = sidebar.indexOf("name: 'Help Desk'");
const end = sidebar.indexOf("\n  // Reports", start);
assert.ok(start > 0 && end > start, "Help Desk block not found in Sidebar.tsx");
const sidebarHrefs = [...sidebar.slice(start, end).matchAll(/href:\s*'([^']+)'/g)].map((m) => m[1]);
assert.ok(sidebarHrefs.length >= 10, `only ${sidebarHrefs.length} Help Desk sidebar entries parsed`);

const { SETTINGS_NAV } = await import(new URL("app/(dashboard)/helpdesk/_subpages.ts", src).href);
const settingsItems = SETTINGS_NAV.flatMap((g) => g.items);
for (const it of settingsItems) assert.ok(!it.elsewhere, `Settings → ${it.label} opens a page outside Settings (${it.href})`);

const seen = new Map();
for (const [where, href] of [...sidebarHrefs.map((h) => ["sidebar", h]), ...settingsItems.map((i) => [`Settings → ${i.label}`, i.href])]) {
  const path = href.split("?")[0].replace(/\/+$/, "");
  assert.ok(!seen.has(path), `${path} is in two menus: ${seen.get(path)} and ${where}`);
  seen.set(path, where);
}
console.log(`helpdesk nav-unique self-check ok (${seen.size} menu entries, each route once)`);
