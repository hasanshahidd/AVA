"use client";

/**
 * /helpdesk/admin/governance: r15 — every section is a tab of a Settings page (/helpdesk/settings/<page>?tab=<section>).
 * Old links (?tab=groups, ?tab=transitions&process=change …) go to their sub-page with the other
 * parameters kept; ?tab=sla goes to Settings → SLA policies, its one home. replace(): no Back bounce.
 */
import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { legacyTarget } from "../../_subpages";

export default function GovernancePage() {
  const router = useRouter();
  useEffect(() => { router.replace(legacyTarget("governance", window.location.search)); }, [router]);
  return <div className="py-20 text-center text-slate-400">Opening governance…</div>;
}
