"use client";

// Help Desk Settings: one shell for every page (breadcrumbs, header band, left sub-nav of pages; tabs in _hub.tsx).
import type { ReactNode } from "react";
import { Settings } from "lucide-react";
import { AreaShell } from "../_kit";
import { SETTINGS, SETTINGS_NAV } from "../_subpages";
import { SETTINGS_ICONS } from "./_registry";

export default function SettingsLayout({ children }: { children: ReactNode }) {
  return (
    <AreaShell area="Help Desk settings" areaHref={`${SETTINGS}/general`} icon={Settings} groups={SETTINGS_NAV} icons={SETTINGS_ICONS}
      subtitle="One place to set up the service desk: service levels, people, approvals, channels, ticket forms, AI features and the portal.">
      {children}
    </AreaShell>
  );
}
