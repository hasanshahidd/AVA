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

const s = (key: string, label: string, seg = key): NavItem => ({ key, label, href: `${SETTINGS}/${seg}` });
const g = (key: string, label: string, seg = key): NavItem => ({ key, label, href: `${GOVERNANCE}/${seg}` });

// rd-flows (owner, 30 Nov): ONE Settings hub. Settings and Governance pages share this nav, grouped the way the work
// is organised. r13: every page sits in exactly ONE menu place, so no item here repeats a sidebar entry or an
// Administration page (scripts/helpdesk-nav-unique.selfcheck.mjs).
export const SETTINGS_NAV: NavGroup[] = [
  { label: "Workspace", items: [s("general", "General")] },
  {
    label: "People",
    items: [s("agents", "Agents & access"), s("agent-statuses", "Agent statuses"),
      s("teams", "Teams"), g("support-groups", "Support groups"),
      g("departments", "Service departments"), g("roles", "Roles")],
  },
  {
    label: "Service levels",
    items: [s("priorities", "Priorities"), g("priority-matrix", "Priority matrix"), s("sla-targets", "Priority targets"),
      s("sla", "SLA policies"), s("holidays", "Holiday lists")],
  },
  {
    label: "Approvals & escalations",
    items: [s("approval-chains", "Approval chains"), g("cab", "CAB"), g("transitions", "State transitions"),
      s("escalations", "Escalations"), g("change-types", "Change types"), g("risk-matrix", "Risk matrix")],
  },
  {
    label: "Channels",
    items: [{ key: "email", label: "Email accounts", href: `${SETTINGS}/email` }, s("email-rules", "Email rules and intake"),
      s("notifications", "Channel notifications"), s("whatsapp", "WhatsApp")],
  },
  {
    label: "Tickets",
    items: [s("ticket-statuses", "Ticket statuses"), s("ticket-types", "Ticket types"), g("categories", "Incident categories"),
      s("tags", "Tags"), s("templates", "Templates"), s("custom-fields", "Custom fields")],
  },
  { label: "Feedback, AI and KPIs", items: [s("feedback", "Feedback options"), s("rca", "AI settings"), g("kpis", "KPI targets")] },
];

/** Governance sub-pages render inside the same hub (one nav, no second settings area). */
export const GOVERNANCE_NAV: NavGroup[] = SETTINGS_NAV;

/** rd-flows: routes that moved into the Settings hub (or out of it). The old page redirects, keeping its query. */
export const MOVED: Record<string, string> = {
  "/helpdesk/admin/approvals": `${SETTINGS}/approval-chains`,
  "/helpdesk/admin/escalations": `${SETTINGS}/escalations`,
  "/helpdesk/admin/channels": `${SETTINGS}/whatsapp`,
  "/helpdesk/teams": `${SETTINGS}/teams`, // r13: one menu place (Settings → People)
  "/helpdesk/change-calendar": "/helpdesk/changes/calendar", // r13 (prod #16): was a 404
};

/** Where an old URL goes now, with its query kept; null when the path did not move. */
export function movedTarget(path: string, search: string): string | null {
  const to = MOVED[path.replace(/\/+$/, "")];
  if (!to) return null;
  const q = search.startsWith("?") ? search.slice(1) : search;
  return q ? `${to}?${q}` : to;
}

/** Integrations: the connector catalogue (one item per category, counts filled in by the page) + intake tools. */
export const INTEGRATIONS_TOOLS: NavItem[] = [
  { key: "api-keys", label: "API keys", href: `${INTEGRATIONS}/api-keys` },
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
/** Old Settings `?tab=` keys → sub-page. Missing keys keep their name as the sub-page. */
const SETTINGS_TABS: Record<string, string> = {
  email: `${SETTINGS}/email-rules`,
  departments: `${GOVERNANCE}/departments`,
  agents: `${SETTINGS}/agents`, // r13: Agents & access lives in Settings → People
};
const SETTINGS_KEYS = new Set(["general", "notifications", "agent-statuses", "ticket-statuses", "ticket-types",
  "priorities", "tags", "templates", "custom-fields", "sla", "sla-targets", "holidays", "feedback", "rca"]);
/** Old Governance `?tab=` keys → sub-page. */
const GOVERNANCE_TABS: Record<string, string> = {
  priority: `${GOVERNANCE}/priority-matrix`, sla: `${SETTINGS}/sla`, "change-types": `${GOVERNANCE}/change-types`,
  risk: `${GOVERNANCE}/risk-matrix`, cab: `${GOVERNANCE}/cab`, transitions: `${GOVERNANCE}/transitions`,
  categories: `${GOVERNANCE}/categories`, kpis: `${GOVERNANCE}/kpis`, departments: `${GOVERNANCE}/departments`,
  roles: `${GOVERNANCE}/roles`, groups: `${GOVERNANCE}/support-groups`,
};

/**
 * Where an old area URL (`/helpdesk/settings?tab=email&sub=rules`) goes now: the sub-page, with every other
 * query parameter kept (`/helpdesk/settings/email-rules?sub=rules`). An unknown or missing tab opens the
 * area's first sub-page.
 */
export function legacyTarget(area: "settings" | "governance" | "integrations", search: string): string {
  const sp = new URLSearchParams(search.startsWith("?") ? search.slice(1) : search);
  const tab = sp.get("tab") || "";
  sp.delete("tab");
  let path: string;
  if (area === "settings") path = SETTINGS_TABS[tab] ?? (SETTINGS_KEYS.has(tab) ? `${SETTINGS}/${tab}` : `${SETTINGS}/general`);
  else if (area === "governance") path = GOVERNANCE_TABS[tab] ?? `${GOVERNANCE}/priority-matrix`;
  else path = `${INTEGRATIONS}/connectors`;
  const rest = sp.toString();
  return rest ? `${path}?${rest}` : path;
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
