"use client";

// Governance & Org Mapping: one shell for every sub-page (breadcrumbs, header band, left sub-nav).
import type { ReactNode } from "react";
import { ShieldCheck } from "lucide-react";
import { AreaShell } from "../../_kit";
import { GOVERNANCE_NAV } from "../../_subpages";
import { SETTINGS_ICONS } from "../../settings/_registry";
import { GOVERNANCE_ICONS } from "./_tabs";

export default function GovernanceLayout({ children }: { children: ReactNode }) {
  return (
    <AreaShell area="Help Desk settings" areaHref="/helpdesk/settings/general" icon={ShieldCheck}
      groups={GOVERNANCE_NAV} icons={{ ...SETTINGS_ICONS, ...GOVERNANCE_ICONS }}
      subtitle="One place to set up the service desk: people, service levels, approvals and escalations, channels and tickets. Items with an arrow open a page outside Settings.">
      {children}
    </AreaShell>
  );
}
