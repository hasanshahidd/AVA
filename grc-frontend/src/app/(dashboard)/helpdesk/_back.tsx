"use client";

/**
 * "← Incidents": a detail page's back link returns to the exact page the user came from (its filters,
 * search and scroll, by going back in history) and names it. Opened straight from a link or a new tab
 * (nothing in the app before it), it goes to the page's natural list instead (QA r10 #2).
 * <NavTrail/> in the Help Desk layout keeps the trail of pages the user went through (a browser Back trims it).
 * Private file: not a route.
 */
import Link from "next/link";
import { useEffect, useState, type ReactNode } from "react";
import { usePathname, useRouter } from "next/navigation";
import { ArrowLeft } from "lucide-react";

let trail: string[] = [];  // the in-app pages (path + query) the user went through, the current one last
let popped: string | null = null;  // the path a browser Back / Forward landed on (not a ?query-only step)
const listeners = new Set<() => void>();
const pathOf = (url: string) => url.split(/[?#]/)[0];
if (typeof window !== "undefined") window.addEventListener("popstate", () => { popped = window.location.pathname; });

export function NavTrail() {
  const path = usePathname();
  useEffect(() => {
    const here = `${window.location.pathname}${window.location.search}`;
    const wentBack = popped === path;
    popped = null;
    if (wentBack) {  // went back (or forward): the trail ends at this page again
      const at = trail.map(pathOf).lastIndexOf(path);
      trail = at >= 0 ? trail.slice(0, at + 1) : [here];
    } else if (pathOf(trail[trail.length - 1] ?? "") !== path) {
      trail = [...trail, here];
    }
    listeners.forEach((update) => update());  // back links mounted before this effect ran read it again
  }, [path]);
  return null;
}

const PLACES: [string, string][] = [
  ["/helpdesk/incidents", "Incidents"], ["/helpdesk/changes", "Changes"], ["/helpdesk/problems", "Problems"],
  ["/helpdesk/service-requests", "Service requests"], ["/helpdesk/tickets", "All tickets"],
  ["/helpdesk/admin/memory", "Incident memory"], ["/helpdesk/dashboard", "Help Desk dashboard"],
  ["/helpdesk/my-notifications", "My notifications"], ["/helpdesk/portal/my-requests", "My Requests"],
  ["/helpdesk/portal/approve", "My approvals"], ["/helpdesk/portal/kb", "Knowledge Base"], ["/helpdesk/kb", "Knowledge Base"],
  ["/helpdesk/releases", "Releases"], ["/helpdesk/home", "Help Desk"], ["/dashboard", "Performance"],
  ["/helpdesk/portal", "Self-service"], ["/helpdesk/portal/my-approvals", "My approvals"], // rd-portal
  ["/helpdesk/portal/request", "Request something"], ["/helpdesk/portal/report", "Report an issue"],
];

/** The name of an in-app page for a back link ("Incidents", "Ticket #12"), or null when it has none. */
export function placeName(url: string): string | null {
  const path = url.split(/[?#]/)[0];
  const ticket = /^\/helpdesk\/tickets\/([^/]+)$/.exec(path);
  if (ticket) return `Ticket #${decodeURIComponent(ticket[1])}`;
  if (path === "/helpdesk/kb" && /[?&]tab=review\b/.test(url)) return "Drafts to review";  // qa7 #12
  const hit = PLACES.find(([p]) => path === p);
  if (!hit && /^\/helpdesk\/kb\/[^/]+$/.test(path)) return "Knowledge article";
  return hit ? hit[1] : null;
}

/** The list a ticket of this process lives in, for a back link with no page before it. */
export function processList(process?: string | null): [string, string] {
  switch (process) {
    case "incident": return ["/helpdesk/incidents", "Incidents"];
    case "change": return ["/helpdesk/changes", "Changes"];
    case "problem": return ["/helpdesk/problems", "Problems"];
    case "service_request": return ["/helpdesk/service-requests", "Service requests"];
    default: return ["/helpdesk/tickets", "All tickets"];
  }
}

/** Where Back goes: the page before this one when the app showed one (null on a deep link). */
function origin(here: string): string | null {
  if (trail.length > 1 && pathOf(trail[trail.length - 1]) === here) return trail[trail.length - 2];
  // arrived from a page outside the Help Desk layout (e.g. Performance): this document started elsewhere
  try {
    const nav = performance.getEntriesByType("navigation")[0] as PerformanceNavigationTiming | undefined;
    const first = nav ? new URL(nav.name) : null;
    if (first && first.pathname !== here && window.history.length > 1) return `${first.pathname}${first.search}`;
  } catch { /* no navigation timing: treat as a deep link */ }
  return null;
}

export function BackLink({ fallback, label, className, children }: {
  fallback: string; label: string; className: string; children?: ReactNode;
}) {
  const router = useRouter();
  const here = usePathname();
  const [from, setFrom] = useState<string | null>(null);
  useEffect(() => {
    const update = () => setFrom(origin(here));
    update();
    listeners.add(update);
    return () => { listeners.delete(update); };
  }, [here]);
  const name = from ? placeName(from) ?? "Back" : label;
  return (
    <Link href={from ?? fallback} className={className}
      onClick={(e) => {
        if (!from || e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
        e.preventDefault();
        router.back(); // the exact page: its query (filters, tab, search) and, where the list keeps it, its scroll
      }}>
      {children ?? <ArrowLeft size={14} />} {name}
    </Link>
  );
}
