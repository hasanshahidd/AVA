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

const { SETTINGS_NAV, SETTINGS_HUB, settingsHref, hubTabOf } = await import(new URL("app/(dashboard)/helpdesk/_subpages.ts", src).href);
const settingsItems = SETTINGS_NAV.flatMap((g) => g.items);
for (const it of settingsItems) assert.ok(!it.elsewhere, `Settings → ${it.label} opens a page outside Settings (${it.href})`);

const seen = new Map();
for (const [where, href] of [...sidebarHrefs.map((h) => ["sidebar", h]), ...settingsItems.map((i) => [`Settings → ${i.label}`, i.href])]) {
  const path = href.split("?")[0].replace(/\/+$/, "");
  assert.ok(!seen.has(path), `${path} is in two menus: ${seen.get(path)} and ${where}`);
  seen.set(path, where);
}
// r15: Settings pages have tabs. Each tab sits on exactly ONE page, has its own URL, has an editor to render, and no
// sidebar entry opens a tab directly (that would be a second menu place for it).
const tabs = SETTINGS_HUB.flatMap((p) => p.tabs.map((t) => ({ ...t, page: p.key })));
const tabUrls = new Map();
const panels = ["app/(dashboard)/helpdesk/settings/_registry.tsx", "app/(dashboard)/helpdesk/admin/governance/_tabs.tsx"]
  .map((f) => readFileSync(new URL(f, src), "utf8")).join("\n");
for (const t of tabs) {
  assert.equal(hubTabOf(t.key).page.key, t.page, `tab ${t.key} is on two pages`);
  const url = settingsHref(t.key);
  assert.ok(!tabUrls.has(url), `${url} is two tabs: ${tabUrls.get(url)} and ${t.key}`);
  tabUrls.set(url, t.key);
  assert.ok(new RegExp(`(^|[\\s{,])"?${t.key}"?:\\s`, "m").test(panels), `tab ${t.key} has no editor in settings/_registry.tsx`);
}
for (const href of sidebarHrefs) {
  const path = href.split("?")[0];
  assert.ok(!path.startsWith("/helpdesk/admin/governance") && !(path.startsWith("/helpdesk/settings/") && hubTabOf(path.split("/")[3])),
    `sidebar ${href} opens a Settings tab directly`);
}
console.log(`helpdesk nav-unique self-check ok (${seen.size} menu entries, each route once; ${tabs.length} settings tabs, each on one page)`);
