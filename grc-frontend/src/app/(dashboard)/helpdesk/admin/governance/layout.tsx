"use client";

// Governance & Org Mapping: one shell for every sub-page (breadcrumbs, header band, left sub-nav).
import type { ReactNode } from "react";
import { ShieldCheck } from "lucide-react";
import { AreaShell } from "../../_kit";
import { GOVERNANCE, GOVERNANCE_NAV } from "../../_subpages";
import { GOVERNANCE_ICONS } from "./_tabs";

export default function GovernanceLayout({ children }: { children: ReactNode }) {
  return (
    <AreaShell area="Governance & Org Mapping" areaHref={`${GOVERNANCE}/priority-matrix`} icon={ShieldCheck}
      groups={GOVERNANCE_NAV} icons={GOVERNANCE_ICONS}
      subtitle="The rules every ticket follows, and how Help Desk departments, roles and groups map to CAIVA. Items with an arrow are managed in Settings.">
      {children}
    </AreaShell>
  );
}
