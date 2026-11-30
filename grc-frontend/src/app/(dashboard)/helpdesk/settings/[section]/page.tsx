"use client";

// /helpdesk/settings/<section>: renders that section (map in ../_registry.tsx).
import { useParams } from "next/navigation";
import { Settings } from "lucide-react";
import { SETTINGS_PAGES } from "../_registry";
import { UnknownSubpage } from "../../_kit";

export default function SettingsSubpage() {
  const { section } = useParams<{ section: string }>();
  const Page = SETTINGS_PAGES[section];
  return Page ? <Page /> : <UnknownSubpage icon={Settings} home="/helpdesk/settings/general" homeLabel="Open General settings" />;
}
