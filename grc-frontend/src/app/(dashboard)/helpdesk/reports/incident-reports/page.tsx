"use client";

/** /helpdesk/reports/incident-reports?ticket=<id> → Reports → Incident reports (SBP) (rd-rca-kb, owner item C).
 *  The workspace lives at /reports?tab=incident; this keeps the Help Desk-side link working. Replace, not push,
 *  so Back skips this hop. */
import { useEffect } from "react";
import { useRouter } from "next/navigation";

export default function IncidentReportsRedirect() {
  const router = useRouter();
  useEffect(() => {
    const ticket = new URLSearchParams(window.location.search).get("ticket"); // no useSearchParams: no Suspense needed
    router.replace(`/reports?tab=incident${ticket ? `&ticket=${encodeURIComponent(ticket)}` : ""}`);
  }, [router]);
  return <p className="p-6 text-sm text-slate-400">Opening Reports → Incident reports…</p>;
}
