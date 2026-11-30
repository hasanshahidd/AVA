"use client";

// Help Desk Settings: one shell for every sub-page (breadcrumbs, header band, left sub-nav).
import type { ReactNode } from "react";
import { Settings } from "lucide-react";
import { AreaShell } from "../_kit";
import { SETTINGS, SETTINGS_NAV } from "../_subpages";
import { SETTINGS_ICONS } from "./_registry";

export default function SettingsLayout({ children }: { children: ReactNode }) {
  return (
    <AreaShell area="Help Desk settings" areaHref={`${SETTINGS}/general`} icon={Settings} groups={SETTINGS_NAV} icons={SETTINGS_ICONS}
      subtitle="Departments, agents, ticket set-up, priorities and SLAs. Items with an arrow are managed in Governance.">
      {children}
    </AreaShell>
  );
}
