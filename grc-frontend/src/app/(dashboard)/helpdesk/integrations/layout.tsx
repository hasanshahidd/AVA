"use client";

// Help Desk Integrations: one shell for every sub-page. The left sub-nav lists each connector
// category with how many connectors it has (from the backend registry), then the intake tools.
import { Suspense, type ReactNode } from "react";
import { usePathname, useSearchParams } from "next/navigation";
import { ArrowLeftRight, BarChart3, BookOpen, KeyRound, LayoutGrid, Network, Plug, Users, Webhook, type LucideIcon } from "lucide-react";
import { AreaShell } from "../_kit";
import { useHd } from "../_ui";
import { CONNECTOR_CATEGORIES, INTEGRATIONS, INTEGRATIONS_TOOLS, type NavGroup } from "../_subpages";
import { CATEGORY_ICON } from "./_catalog";

const ICONS: Record<string, LucideIcon> = {
  all: LayoutGrid, ...CATEGORY_ICON, "api-keys": KeyRound, "api-reference": BookOpen, webhooks: Webhook, "itsm-sync": ArrowLeftRight,
  powerbi: BarChart3, network: Network, "directory-sync": Users,
};

function Shell({ children }: { children: ReactNode }) {
  const path = usePathname() || "";
  const sp = useSearchParams();
  const cat = useHd<{ providers: { category: string }[] }>("/connectors/providers");
  const providers = cat.data?.providers || [];
  const counts: Record<string, number> = { all: providers.length };
  providers.forEach((p) => { counts[p.category] = (counts[p.category] || 0) + 1; });
  // once the catalogue is in, only categories that have connectors are listed
  const cats = CONNECTOR_CATEGORIES.filter(([k]) => !cat.data || counts[k]);
  const groups: NavGroup[] = [
    { label: "Connectors", items: [{ key: "all", label: "All connectors", href: `${INTEGRATIONS}/connectors` },
      ...cats.map(([k, label]) => ({ key: k, label, href: `${INTEGRATIONS}/connectors?cat=${k}` }))] },
    { label: "Help Desk intake", items: INTEGRATIONS_TOOLS },
  ];
  const onConnectors = path === `${INTEGRATIONS}/connectors`;
  const c = sp?.get("cat") || "";
  const activeKey = onConnectors ? (cats.some(([k]) => k === c) ? c : "all")
    : INTEGRATIONS_TOOLS.find((t) => path === t.href || path.startsWith(`${t.href}/`))?.key ?? null;
  return (
    <AreaShell area="Integrations" areaHref={`${INTEGRATIONS}/connectors`} icon={Plug} groups={groups} icons={ICONS}
      counts={cat.data ? counts : undefined} activeKey={activeKey}
      subtitle="Connect ticketing, monitoring, identity and collaboration tools, and let other systems raise tickets.">
      {children}
    </AreaShell>
  );
}

export default function IntegrationsLayout({ children }: { children: ReactNode }) {
  return <Suspense fallback={<div className="py-20 text-center text-slate-400">Loading integrations…</div>}><Shell>{children}</Shell></Suspense>;
}
