/**
 * The sub-page maps for Help Desk Settings, Governance and Integrations: which sub-pages each
 * area has (left sub-nav), where a concept lives when the other area only links to it (one place
 * per concept), and where the old `?tab=` URLs go now so saved links keep working.
 * Pure data + string helpers (no React), so scripts/helpdesk-subpages.selfcheck.mjs can test it.
 * Private file: not a route.
 */

export type NavItem = {
  key: string;
  label: string;
  href: string;
  /** Set when the concept is managed in another area: the item links there (shown with an arrow). */
  elsewhere?: string;
};
export type NavGroup = { label: string; items: NavItem[] };

export const SETTINGS = "/helpdesk/settings";
export const GOVERNANCE = "/helpdesk/admin/governance";
export const INTEGRATIONS = "/helpdesk/integrations";

// r15 (owner, 1 Dec): ~35 settings sub-pages became 8 pages with tabs (`?tab=`). Every old sub-page is now a
// tab: its old URL (/helpdesk/settings/<key>, /helpdesk/admin/governance/<key>) redirects to <page>?tab=<key>.
export type SettingsTab = {
  key: string;
  label: string;
  /** The one line under the tab strip. */
  desc: string;
  /** Old sub-page keys that open this tab (besides `key`). */
  aliases?: string[];
};
export type SettingsPage = { key: string; label: string; tabs: SettingsTab[] };

const t = (key: string, label: string, desc: string, aliases?: string[]): SettingsTab => ({ key, label, desc, aliases });

export const SETTINGS_HUB: SettingsPage[] = [
  { key: "general", label: "General", tabs: [
    t("general", "General", "Workspace defaults: business hours, branding and how new tickets start."),
    t("holidays", "Holiday lists", "Public holidays and weekly offs the SLA clock skips."),
    t("feedback", "Feedback options", "The answers requesters pick when they rate a resolved ticket."),
    t("kpis", "KPI targets", "Service desk targets the dashboard measures you against."),
  ] },
  { key: "service-levels", label: "Service levels", tabs: [
    t("priorities", "Priorities", "The priority scale (P1 – Critical … P5 – Planning) every ticket uses."),
    t("priority-matrix", "Priority matrix", "Which priority a ticket gets from its impact and urgency."),
    t("sla-targets", "Priority targets", "Response and resolution time per priority."),
    t("sla", "SLA policies", "Which tickets an SLA covers, its working hours and its targets."),
    t("ola", "OLA targets", "How fast each support team responds and finishes its part of a ticket."),
  ] },
  { key: "people", label: "People & routing", tabs: [
    t("agents", "Agents & access", "Who works tickets, their roles and what they may see."),
    t("teams", "Teams", "The AVA Administration teams tickets are routed to, and how work is shared in each."),
    t("agent-statuses", "Agent statuses", "Availability states (Available, Away …) and whether they take new tickets."),
    t("support-groups", "Support groups", "Support tiers and the teams that work each one."),
    t("departments", "Service departments", "The departments requesters raise tickets with, and the team each routes to."),
    t("roles", "Roles", "Service desk roles used by approvals, CAB and escalations."),
  ] },
  { key: "approvals", label: "Approvals & escalations", tabs: [
    t("approval-chains", "Approval chains", "Who approves which requests and changes, and in what order."),
    t("cab", "CAB", "The change advisory board: members, quorum and when it meets."),
    t("change-types", "Change types", "Standard, normal and emergency changes and whether CAB reviews them."),
    t("risk-matrix", "Risk matrix", "How a change's impact and likelihood give its risk level."),
    t("transitions", "State transitions", "Which status a ticket may move to from each status, per process."),
    t("escalations", "Escalations", "When a ticket escalates, to whom, and how they are told."),
  ] },
  { key: "channels", label: "Channels", tabs: [
    t("email", "Email accounts", "The mailboxes that turn email into tickets and send replies."),
    t("email-rules", "Email rules and intake", "Rules that route, tag or block incoming mail, and the intake log."),
    t("notifications", "Channel notifications", "Ticket updates posted to Teams, Slack or other chat channels."),
    t("whatsapp", "WhatsApp", "The WhatsApp number requesters can raise and follow tickets on."),
  ] },
  { key: "tickets", label: "Tickets & forms", tabs: [
    t("ticket-types", "Ticket types", "The kinds of ticket people can raise, per department."),
    t("ticket-statuses", "Ticket statuses", "The statuses a ticket moves through, and their order."),
    t("categories", "Categories", "The category tree incidents are classified with."),
    t("templates", "Templates", "Pre-filled ticket forms for common requests."),
    t("custom-fields", "Custom fields", "Extra fields on ticket forms, per process."),
    t("tags", "Tags", "Labels agents put on tickets to group and find them."),
  ] },
  { key: "ai", label: "Help Desk AI features", tabs: [
    t("features", "AI features", "Turn the Help Desk's AI features on or off: form suggestions, channel ticket categories, root cause analysis.", ["rca"]),
  ] },
  { key: "portal", label: "Portal", tabs: [
    t("announcements", "Announcements", "Banners on the requester portal home: outages, warnings and news, for everyone or one department."),
    t("virtual-agent", "Virtual agent", "The Get help chat that answers from help articles, shows requests and raises them; also as a Teams bot."),
    t("widget", "Website widget", "Put the Get help chat on an intranet page, and which websites may show it."),
  ] },
];

/** The page and tab an old sub-page key (or a tab key) belongs to. */
export function hubTabOf(key: string): { page: SettingsPage; tab: SettingsTab } | null {
  for (const page of SETTINGS_HUB) {
    const tab = page.tabs.find((x) => x.key === key || x.aliases?.includes(key));
    if (tab) return { page, tab };
  }
  return null;
}

/** The URL of a settings tab, other query parameters kept ("priorities", "?x=1" -> /helpdesk/settings/service-levels?tab=priorities&x=1).
 *  The first tab of a page is the page's plain URL. Null for an unknown key. */
export function settingsHref(key: string, search = ""): string | null {
  const hit = hubTabOf(key);
  if (!hit) return null;
  const sp = new URLSearchParams(search.startsWith("?") ? search.slice(1) : search);
  sp.delete("tab");
  const q = sp.toString();
  const tab = hit.tab.key === hit.page.tabs[0].key ? "" : `tab=${hit.tab.key}`;
  const query = [tab, q].filter(Boolean).join("&");
  return `${SETTINGS}/${hit.page.key}${query ? `?${query}` : ""}`;
}

const pageItem = (p: SettingsPage): NavItem => ({ key: p.key, label: p.label, href: `${SETTINGS}/${p.key}` });

/** The Settings sub-nav: one item per page (r13: every page sits in exactly ONE menu place, checked by
 *  scripts/helpdesk-nav-unique.selfcheck.mjs, which also checks the tabs). */
export const SETTINGS_NAV: NavGroup[] = [
  { label: "Service desk", items: SETTINGS_HUB.slice(0, 4).map(pageItem) },
  { label: "Intake", items: SETTINGS_HUB.slice(4, 6).map(pageItem) },
  { label: "AI and portal", items: SETTINGS_HUB.slice(6).map(pageItem) },
];

/** rd-flows: routes that moved into the Settings hub (or out of it). The old page redirects, keeping its query. */
export const MOVED: Record<string, string> = {
  "/helpdesk/admin/approvals": `${SETTINGS}/approvals`,
  "/helpdesk/admin/escalations": `${SETTINGS}/approvals?tab=escalations`,
  "/helpdesk/admin/channels": `${SETTINGS}/channels?tab=whatsapp`,
  "/helpdesk/teams": `${SETTINGS}/people?tab=teams`, // r13: one menu place (Settings → People & routing)
  "/helpdesk/change-calendar": "/helpdesk/changes/calendar", // r13 (prod #16): was a 404
};

/** Where an old URL goes now, with its query kept; null when the path did not move. */
export function movedTarget(path: string, search: string): string | null {
  const to = MOVED[path.replace(/\/+$/, "")];
  if (!to) return null;
  const q = search.startsWith("?") ? search.slice(1) : search;
  return q ? `${to}${to.includes("?") ? "&" : "?"}${q}` : to;
}

/** Integrations: the connector catalogue (one item per category, counts filled in by the page) + intake tools. */
export const INTEGRATIONS_TOOLS: NavItem[] = [
  { key: "api-keys", label: "API keys", href: `${INTEGRATIONS}/api-keys` },
  { key: "api-reference", label: "API reference", href: `${INTEGRATIONS}/api-reference` },
  { key: "webhooks", label: "Webhooks", href: `${INTEGRATIONS}/webhooks` },
  { key: "itsm-sync", label: "Two-way ITSM sync", href: `${INTEGRATIONS}/itsm-sync` },
  { key: "powerbi", label: "Power BI / OData feed", href: `${INTEGRATIONS}/powerbi` },
  { key: "network", label: "Network monitoring", href: `${INTEGRATIONS}/network` },
  // key differs from the "directory" connector category, so the sub-nav highlight and badge never mix them up
  { key: "directory-sync", label: "Directory sync", href: `${INTEGRATIONS}/directory` },
];

/** Connector categories in display order, with plain names (backend registry `category`). */
export const CONNECTOR_CATEGORIES: [string, string][] = [
  ["ticketing", "Ticketing"], ["cmdb", "CMDB"], ["siem", "SIEM"], ["edr", "Endpoint / EDR"], ["identity", "Identity"],
  ["directory", "Directory"], ["collab", "Collaboration"], ["transcribe", "Transcription"], ["pentest", "Pen-test"],
  ["easm_source", "External attack surface"],
];
/** A label inside a sentence: lower-case, but acronyms stay ("Endpoint / EDR" -> "endpoint / EDR", "SIEM" -> "SIEM"). */
export const inSentence = (label: string): string =>
  label.split(" ").map((w) => (/^[A-Z0-9]{2,}$/.test(w.replace(/[^A-Za-z0-9]/g, "")) ? w : w.toLowerCase())).join(" ");

export const categoryLabel = (c: string): string =>
  CONNECTOR_CATEGORIES.find(([k]) => k === c)?.[1] ?? c.replace(/_/g, " ").replace(/^./, (x) => x.toUpperCase());

// ── old URLs ────────────────────────────────────────────────────────────────
/** Old area `?tab=` keys whose sub-page had another name. Every other key is looked up in SETTINGS_HUB. */
const SETTINGS_TABS: Record<string, string> = { email: "email-rules" };
const GOVERNANCE_TABS: Record<string, string> = { priority: "priority-matrix", risk: "risk-matrix", groups: "support-groups" };

/**
 * Where an old area URL (`/helpdesk/settings?tab=email&sub=rules`) goes now: the page and tab, with every other
 * query parameter kept (`/helpdesk/settings/channels?tab=email-rules&sub=rules`). An unknown or missing tab opens
 * the area's first page.
 */
export function legacyTarget(area: "settings" | "governance" | "integrations", search: string): string {
  const sp = new URLSearchParams(search.startsWith("?") ? search.slice(1) : search);
  const tab = sp.get("tab") || "";
  sp.delete("tab");
  const rest = sp.toString();
  if (area === "integrations") return rest ? `${INTEGRATIONS}/connectors?${rest}` : `${INTEGRATIONS}/connectors`;
  const key = area === "settings" ? SETTINGS_TABS[tab] ?? tab : GOVERNANCE_TABS[tab] ?? (tab || "priority-matrix");
  const page = SETTINGS_HUB.find((p) => p.key === key);
  if (page) return rest ? `${SETTINGS}/${page.key}?${rest}` : `${SETTINGS}/${page.key}`;
  return settingsHref(key, rest) ?? `${SETTINGS}/general`;
}

/** The nav item a path belongs to (longest href that is the path or a parent of it). */
export function activeItem(groups: NavGroup[], path: string): NavItem | null {
  let best: NavItem | null = null;
  for (const it of groups.flatMap((x) => x.items)) {
    if (it.elsewhere) continue;
    if ((path === it.href || path.startsWith(`${it.href}/`)) && (!best || it.href.length > best.href.length)) best = it;
  }
  return best;
}
