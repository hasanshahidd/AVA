"use client";

// /helpdesk/settings/<page>: a Settings page with its tabs (../_hub.tsx). r15: an old sub-page URL
// (/helpdesk/settings/priorities?x=1) is sent to its page and tab (/helpdesk/settings/service-levels?tab=priorities&x=1);
// replace(), so Back does not bounce through the redirect.
import { useEffect } from "react";
import { useParams, useRouter } from "next/navigation";
import { Settings } from "lucide-react";
import { SETTINGS_HUB, settingsHref } from "../../_subpages";
import { SettingsTabsPage } from "../_hub";
import { UnknownSubpage } from "../../_kit";

export default function SettingsSubpage() {
  const { section } = useParams<{ section: string }>();
  const page = SETTINGS_HUB.find((p) => p.key === section);
  if (page) return <SettingsTabsPage page={page} />;
  return <OldSubpage section={section} />;
}

function OldSubpage({ section }: { section: string }) {
  const router = useRouter();
  const to = settingsHref(section, typeof window === "undefined" ? "" : window.location.search);
  useEffect(() => { if (to) router.replace(to); }, [router, to]);
  return to ? <div className="py-20 text-center text-slate-400">Opening settings…</div>
    : <UnknownSubpage icon={Settings} home="/helpdesk/settings/general" homeLabel="Open General settings" />;
}
