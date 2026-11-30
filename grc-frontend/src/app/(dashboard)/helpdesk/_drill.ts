"use client";

/**
 * Dashboard drill-down links: every Help Desk dashboard number opens /helpdesk/tickets with
 * URL filters whose definitions match the card (backend helpdesk_native/drill.py), plus
 * `back` = the page it came from, so the list can offer "Back to dashboard" to the exact
 * range and view. Private file: not a route.
 */
import { useCallback } from "react";
import { usePathname, useSearchParams } from "next/navigation";
import { fmtDate } from "./_dates";

export type Drill = Record<string, string | number | null | undefined>;
export type DrillFn = (f: Drill) => string;
/** The list's "not set" value (no team, no priority, no category, no department, unassigned). */
export const NONE = "__none";

/** Filters the list sends to the server (applied with the dashboard's own definitions there). */
export const SERVER_KEYS = ["created_from", "created_to", "resolved_from", "resolved_to", "category", "department",
  "channel", "has", "csat", "fr_sla", "res_sla", "fcr", "sort"] as const;
/** Filters with no dropdown on the list: shown as removable chips so the user sees what is applied. */
export const CHIP_KEYS = [...SERVER_KEYS, "status_category", "age"] as const;

export function drillHref(f: Drill, back?: string | null): string {
  const p = new URLSearchParams();
  Object.entries(f).forEach(([k, v]) => { if (v != null && v !== "") p.set(k, String(v)); });
  if (back) p.set("back", back);
  return `/helpdesk/tickets?${p.toString()}`;
}

/** A drill-link builder that merges `base` (e.g. the dashboard window) and returns here on Back. */
export function useDrill(base: Drill = {}): DrillFn {
  const path = usePathname();
  const sp = useSearchParams();
  const qs = sp?.toString() || "";
  const key = JSON.stringify(base);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  return useCallback((f: Drill) => drillHref({ ...base, ...f }, `${path}${qs ? `?${qs}` : ""}`), [path, qs, key]);
}

/** Only an in-app path may be a Back target (never another site). */
export const safeBack = (v?: string | null): string | null =>
  v && v.startsWith("/") && !v.startsWith("//") && !v.includes("\\") ? v : null;

export const backLabel = (path: string): string =>
  path.startsWith("/helpdesk/dashboard") ? "Back to Help Desk dashboard" : path.startsWith("/dashboard") ? "Back to Performance" : "Back";

/** The window a dashboard card counts over, as list filters. */
export const createdIn = (r: { from_date: string; to_date: string }): Drill => ({ created_from: r.from_date, created_to: r.to_date });
export const resolvedIn = (r: { from_date: string; to_date: string }): Drill => ({ resolved_from: r.from_date, resolved_to: r.to_date });

const SLA_LABEL: Record<string, string> = {
  met: "Met", breached: "Breached", at_risk: "At risk (≤24h)", on_track: "On track", waiting: "Not started (change)",
};
const HAS_LABEL: Record<string, string> = { response: "Has a first response", resolution: "Resolved (has a resolution time)", rating: "Has a CSAT rating" };
const AGE_LABEL: Record<string, string> = { d0: "< 1 day old", d1: "1–3 days old", d3: "3–7 days old", d7: "7–14 days old", d14: "14+ days old" };
const WL: Record<string, string> = { within: "within SLA", late: "late" };
const list = (v: string, m: Record<string, string>) => v.split(",").map((x) => m[x] || x).join(" or ");
const none = (v: string, what: string) => (v === NONE ? `No ${what}` : v);

export const slaLabel = (v: string) => list(v, SLA_LABEL);

/** Server values shown under the term the Help Desk screens use (display only; the value
 *  itself stays the filter key): the list's Source says "Vulnerability finding", statuses say "On hold". */
const DISPLAY: Record<string, string> = { "Security finding": "Vulnerability finding", Paused: "On hold" };
export const displayLabel = (v: string): string => DISPLAY[v] ?? v;

/** A readable chip for one drill filter (never a raw key or code). */
export function chipLabel(k: string, v: string, all: Record<string, string>): string | null {
  const range = (from?: string, to?: string) =>
    from && to ? (from === to ? fmtDate(from) : `${fmtDate(from)} – ${fmtDate(to)}`) : from ? `from ${fmtDate(from)}` : `to ${fmtDate(to)}`;
  switch (k) {
    case "created_from": return `Created ${range(v, all.created_to)}`;
    case "created_to": return all.created_from ? null : `Created ${range(undefined, v)}`;
    case "resolved_from": return `Resolved ${range(v, all.resolved_to)}`;
    case "resolved_to": return all.resolved_from ? null : `Resolved ${range(undefined, v)}`;
    case "category": return `Category: ${none(v, "category")}`;
    case "department": return `Department: ${none(v, "department")}`;
    case "channel": return `Channel: ${displayLabel(v)}`;
    case "has": return list(v, HAS_LABEL);
    case "csat": return `CSAT ${v.split(",").join(" or ")} ★`;
    case "fr_sla": return `First response ${list(v, WL)}`;
    case "res_sla": return `Resolution ${list(v, WL)}`;
    case "fcr": return "First-contact resolution";
    case "sort": return SORT_LABEL[v] ?? null;
    case "status_category": return `Status group: ${displayLabel(v)}`;
    case "age": return list(v, AGE_LABEL);
    default: return null;
  }
}
const SORT_LABEL: Record<string, string> = { first_response: "Longest first response first", resolution: "Longest resolution first" };

// r11 drill rules (pure, self-checked in scripts/hdFormat.selfcheck.mjs)
export { averageOf, ofText, percentOf } from "@/lib/hdFormat";

/** Removing a chip clears its partner date too (a half range would change the meaning). */
export const chipKeys = (k: string): string[] =>
  k.startsWith("created_") ? ["created_from", "created_to"] : k.startsWith("resolved_") ? ["resolved_from", "resolved_to"] : [k];
