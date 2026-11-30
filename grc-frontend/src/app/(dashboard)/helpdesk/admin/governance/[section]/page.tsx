"use client";

// /helpdesk/admin/governance/<section>: renders that section (map in ../_tabs.tsx).
import { useParams } from "next/navigation";
import { ShieldCheck } from "lucide-react";
import { GOVERNANCE_PAGES } from "../_tabs";
import { UnknownSubpage } from "../../../_kit";

export default function GovernanceSubpage() {
  const { section } = useParams<{ section: string }>();
  const Page = GOVERNANCE_PAGES[section];
  return Page ? <Page key={section} /> : <UnknownSubpage icon={ShieldCheck} home="/helpdesk/admin/governance/priority-matrix" homeLabel="Open the priority matrix" />;
}
