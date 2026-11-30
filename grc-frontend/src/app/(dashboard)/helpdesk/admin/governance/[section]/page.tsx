"use client";

// /helpdesk/admin/governance/<section>: r15 — every governance section is a tab of a Settings page now
// (/helpdesk/admin/governance/cab -> /helpdesk/settings/approvals?tab=cab), other query parameters kept.
// replace(), so Back does not bounce through the redirect.
import { useEffect } from "react";
import { useParams, useRouter } from "next/navigation";
import { settingsHref } from "../../../_subpages";

export default function GovernanceSubpage() {
  const { section } = useParams<{ section: string }>();
  const router = useRouter();
  useEffect(() => {
    router.replace(settingsHref(section, window.location.search) ?? "/helpdesk/settings/general");
  }, [router, section]);
  return <div className="py-20 text-center text-slate-400">Opening settings…</div>;
}
