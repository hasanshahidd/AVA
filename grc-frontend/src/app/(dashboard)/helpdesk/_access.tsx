"use client";
// r12: who may open which Help Desk page. The gates are the sidebar's (Sidebar.helpdeskNavItems) and each
// sidebar gate is its page's API gate, so the /helpdesk landing, this route guard and the menu always agree.
import { useEffect } from "react";
import { usePathname, useRouter } from "next/navigation";
import { Lock } from "lucide-react";
import { helpdeskNavItems } from "@/components/layout/Sidebar";
import { usePermissions } from "@/hooks/usePermissions";

// The Admin > Roles matrix's names (backend grc/permissions.py PERMISSION_MATRIX, module "helpdesk")
const AREA: Record<string, string> = {
  tickets: "Tickets (agent queue)", processes: "Incidents / Problems / Changes / Service Requests",
  kb: "Knowledge Base", settings: "Help Desk Settings & SLA", requests: "My Requests (end user)", reports: "Help Desk Reports",
};
const ACTION: Record<string, string> = {
  view: "View", view_own: "View own", create: "Create", edit: "Edit", manage: "Manage", author: "Author",
  assign: "Assign", delete: "Delete", script: "Script",
};

export const permLabel = (perm: string): string => {
  const [, area, action] = perm.split(":");
  return `Help Desk › ${AREA[area] ?? area} › ${ACTION[action] ?? action}`;
};

export function NoAccess({ what, perm }: { what: string; perm: string }) {
  return (
    <div role="alert" className="rounded-xl border border-slate-200 bg-white px-6 py-16 text-center">
      <Lock size={28} className="mx-auto mb-3 text-slate-300" />
      <p className="font-medium text-slate-700">You don&apos;t have access to {what}</p>
      <p className="mt-1 text-sm text-slate-500">Ask an administrator for the <b className="font-semibold">{permLabel(perm)}</b> permission.</p>
    </div>
  );
}

// The portal is left out: a named approver opens My Approvals with no Help Desk role (approver_access.py).
const guarded = () => helpdeskNavItems().filter((i) => i.href.startsWith("/helpdesk/") && !i.href.startsWith("/helpdesk/portal"));

/** The gate of the longest sidebar href `path` sits under (/helpdesk/kb/captured beats /helpdesk/kb). */
export const gateFor = (path: string) =>
  guarded().filter((i) => path === i.href || path.startsWith(`${i.href}/`))
    .sort((a, b) => b.href.length - a.href.length)[0];

/** The first Help Desk page the user can open: Tickets, then Settings (a settings-only admin), then the
 *  sidebar order (a requester lands in the portal). */
export function landingFor(can: (perms?: string[]) => boolean): string | null {
  const items = helpdeskNavItems().filter((i) => i.href.startsWith("/helpdesk/"));
  const first = ["/helpdesk/tickets", "/helpdesk/settings"].map((h) => items.find((i) => i.href === h));
  return [...first, ...items].find((i) => i && can(i.requiredPermissions))?.href ?? null;
}

const useCan = () => {
  const { hasAnyPermission, isLoading } = usePermissions();
  return { isLoading, can: (perms?: string[]) => !perms?.length || hasAnyPermission(perms) };
};

/** Wraps every Help Desk page: a page the user's role can't read shows why, instead of failing calls. */
export function HelpDeskGuard({ children }: { children: React.ReactNode }) {
  const gate = gateFor(usePathname() || "");
  const { isLoading, can } = useCan();
  if (!gate?.requiredPermissions?.length) return <>{children}</>;
  if (isLoading) return null;
  if (can(gate.requiredPermissions)) return <>{children}</>;
  return <div className="p-6"><NoAccess what={gate.name} perm={gate.requiredPermissions[0]} /></div>;
}

/** /helpdesk: go to the first page the user can open. */
export function HelpDeskLanding() {
  const router = useRouter();
  const { isLoading, can } = useCan();
  const to = isLoading ? null : landingFor(can);
  useEffect(() => { if (to) router.replace(to); }, [to, router]);
  if (isLoading || to) return <div className="py-20 text-center text-slate-400">Opening the Help Desk…</div>;
  return <div className="p-6"><NoAccess what="the Help Desk" perm="helpdesk:requests:view_own" /></div>;
}
