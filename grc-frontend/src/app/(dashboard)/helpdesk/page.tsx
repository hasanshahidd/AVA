import { redirect } from "next/navigation";

// The old finding-centric "remediation board" is retired: security-finding tickets are
// native Help Desk tickets now (Source = "Vulnerability finding" on the unified list).
export default function HelpDeskRoot() {
  redirect("/helpdesk/tickets");
}
