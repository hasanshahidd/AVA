"use client";

/**
 * /helpdesk/settings: every section is its own sub-page now (/helpdesk/settings/<section>).
 * Old links (?tab=priorities, ?tab=email&sub=rules …) are sent to their sub-page, keeping
 * the other query parameters; replace() so Back does not bounce through this redirect.
 */
import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { legacyTarget } from "../_subpages";

export default function HelpDeskSettings() {
  const router = useRouter();
  useEffect(() => { router.replace(legacyTarget("settings", window.location.search)); }, [router]);
  return <div className="py-20 text-center text-slate-400">Opening settings…</div>;
}
