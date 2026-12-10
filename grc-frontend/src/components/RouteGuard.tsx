'use client';

import { usePathname } from 'next/navigation';
import PermissionGuard from '@/components/ui/PermissionGuard';
import AiGovernanceGate from '@/components/AiGovernanceGate';

// Per-route authorization. The Sidebar only HIDES nav items a user lacks permission for; it does
// NOT stop direct-URL access. Without this guard a helpdesk-only end user could type /risk-posture,
// /assets/60, etc. and see the whole security posture. This maps the current path to the SAME
// required permission the nav uses and renders PermissionGuard's 403 block when the user lacks it.
// Longest-prefix match wins so /assets/60 resolves to the /assets rule.

// Administration. The sidebar offers it to administrators only, but a typed /admin URL still drew
// the admin shell for anyone (a Help Desk requester saw empty tabs while the data calls 403'd).
// Administrators pass through PermissionGuard's isAdmin; a custom role passes if it holds any
// admin:* permission the admin API accepts. This only adds the 403 screen — the backend checks
// are unchanged and still decide every data call.
const ADMIN_PERMS = [
  'admin:users:*', 'admin:roles:*', 'admin:permissions:*', 'admin:organization:*', 'admin:settings:*',
  'admin:audit_logs:*', 'admin:integrations:*', 'admin:integrations_sso:*', 'admin:tenants:*',
];
// NOT listed on purpose: /admin/agents, /admin/discover, /admin/connectors, /admin/cloud-connectors
// and /admin/integrations — Discovery opens those for non-admin asset roles.
const ADMIN_PAGES = ['organization', 'users', 'roles', 'teams', 'departments', 'password-policy', 'audit-logs', 'usage', 'ai-usage', 'ai-guardrails', 'ai-provider'];
// Also NOT listed: /admin/ai-models (assets:ai_governance:view) and /admin/advisory-automation (assets:asset_inventory:view) — their APIs serve non-admin roles.

const ROUTE_PERMS: { prefix: string; perms: string[]; exact?: boolean }[] = [
  { prefix: '/admin', perms: ADMIN_PERMS, exact: true },   // the tabbed Administration page itself
  ...ADMIN_PAGES.map((page) => ({ prefix: `/admin/${page}`, perms: ADMIN_PERMS })),
  { prefix: '/asset-discovery', perms: ['assets:asset_inventory:*'] },
  { prefix: '/assets', perms: ['assets:asset_inventory:*'] },
  { prefix: '/licenses', perms: ['assets:asset_inventory:*'] },
  { prefix: '/db-health', perms: ['assets:asset_inventory:*'] },
  { prefix: '/risk-posture', perms: ['erm:risks:*'] },
  { prefix: '/vulnerabilities', perms: ['vulnerabilities:vulnerability_register:*'] },
  { prefix: '/advisories', perms: ['vulnerabilities:vulnerability_register:*'] },
  { prefix: '/pentest', perms: ['vulnerabilities:vulnerability_register:*'] },
  { prefix: '/reports', perms: ['assets:asset_inventory:*', 'helpdesk:reports:view'] }, // HD reporting: the API lists HD datasets only
  // Help Desk — three areas (coordinated with the Help Desk session's nav perms). Longest-prefix
  // wins, so /helpdesk/admin and /helpdesk/portal override the /helpdesk agent-console catch-all:
  // requesters are walled from the agent console, agents from the admin area.
  { prefix: '/helpdesk/admin', perms: ['helpdesk:settings:manage'] },
  { prefix: '/helpdesk/portal', perms: ['helpdesk:requests:view_own', 'helpdesk:requests:create'] },
  { prefix: '/helpdesk', perms: ['helpdesk:tickets:view'] },
];

// AI Governance pages: "This module is not enabled" when the install switched it off (CAIVA_AI_GOVERNANCE).
const AI_GOVERNANCE_PREFIXES = ['/ai', '/assets/ai-overview', '/admin/ai-models'];

const under = (pathname: string, prefix: string) => pathname === prefix || pathname.startsWith(`${prefix}/`);

function requiredFor(pathname: string): string[] | null {
  const match = ROUTE_PERMS
    .filter(({ prefix, exact }) => (exact ? pathname === prefix : under(pathname, prefix)))
    .sort((a, b) => b.prefix.length - a.prefix.length)[0];
  return match ? match.perms : null;
}

export default function RouteGuard({ children }: { children: React.ReactNode }) {
  const pathname = usePathname() || '';
  const perms = requiredFor(pathname);
  const body = perms ? <PermissionGuard required={perms}>{children}</PermissionGuard> : <>{children}</>;
  return AI_GOVERNANCE_PREFIXES.some((p) => under(pathname, p)) ? <AiGovernanceGate>{body}</AiGovernanceGate> : body;
}
