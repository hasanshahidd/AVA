"use client";

// /helpdesk/integrations: every part is its own sub-page now; the root opens the connector catalogue.
// replace() so Back does not bounce through this redirect.
import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { legacyTarget } from "../_subpages";

export default function IntegrationsPage() {
  const router = useRouter();
  useEffect(() => { router.replace(legacyTarget("integrations", window.location.search)); }, [router]);
  return <div className="py-20 text-center text-slate-400">Opening integrations…</div>;
}
