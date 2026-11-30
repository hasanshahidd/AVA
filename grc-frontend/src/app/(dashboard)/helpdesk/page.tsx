import { HelpDeskLanding } from "./_access";

// The old finding-centric "remediation board" is retired: security-finding tickets are
// native Help Desk tickets now (Source = "Vulnerability finding" on the unified list).
// r12: lands on the first page the user's role opens (Tickets, Settings, or the portal).
export default function HelpDeskRoot() {
  return <HelpDeskLanding />;
}
