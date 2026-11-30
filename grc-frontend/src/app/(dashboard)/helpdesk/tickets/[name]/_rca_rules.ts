// Where a ticket's root cause analysis lives, per ITIL process (rd-rca-kb, owner decision A). Mirrors
// backend root_cause.rules exactly; self-checked in scripts/ticketView.selfcheck.mjs. Private file: not a route.
//   own      a Problem or a major incident runs its own RCA (unchanged);
//   problem  an incident (any, on request) or a change that failed / was rolled back finds its root cause through
//            a Problem ("Find root cause"); the RCA tab shows the problem's RCA. Incidents: the tab shows for P1/P2
//            and once linked;
//   none     a service request never gets one.
// A closed or cancelled ticket only views an existing RCA.

export type RcaRuleTicket = {
  process?: string | null; status?: string | null; priority?: string | null; is_major?: boolean | null;
  pir?: { outcome?: string } | string | null;
};
export type RcaRules = { mode: "own" | "problem" | "none"; tab: boolean; find: boolean; why: string | null };

export const WHY_REQUEST = "A service request has no root cause analysis. Convert it to an incident or a problem first.";
export const WHY_CHANGE = "Only a change that failed or was rolled back gets a root cause analysis: record that outcome in its post-implementation review.";
export const WHY_ENDED = "This ticket is closed or cancelled: you can view an existing root cause analysis, not start one.";
export const WHY_LINKED = "This ticket is linked to a problem already: that problem's root cause analysis covers it.";

const LEGACY: Record<string, string> = { urgent: "P1", critical: "P1", high: "P2", medium: "P3", low: "P4", planning: "P5" };

/** "P2 – High" / "High" → "P2" (backend sla_unify.code_for). */
export function priorityCode(p?: string | null): string | null {
  if (!p) return null;
  const m = /^\s*(P[1-5])\b/i.exec(p);
  return m ? m[1].toUpperCase() : LEGACY[p.trim().toLowerCase()] ?? null;
}

/** Closed or cancelled / rejected (a resolved ticket may still look for its cause). */
export const isEnded = (t: { status?: string | null }) => /^(closed|cancelled|canceled|rejected)$/i.test((t.status || "").trim());

function pirOutcome(pir: RcaRuleTicket["pir"]): string | undefined {
  if (typeof pir === "string") { try { return JSON.parse(pir)?.outcome; } catch { return undefined; } }
  return pir?.outcome;
}

export function rcaRules(t: RcaRuleTicket, linked: boolean, isMajor = !!t.is_major): RcaRules {
  const p = (t.process || "incident").toLowerCase();
  if (p === "problem" || (p === "incident" && isMajor)) return { mode: "own", tab: true, find: false, why: null };
  if (p !== "incident" && p !== "change") return { mode: "none", tab: false, find: false, why: WHY_REQUEST };
  const eligible = p === "incident" || ["failed", "rolled_back"].includes(pirOutcome(t.pir) || "");
  const p12 = ["P1", "P2"].includes(priorityCode(t.priority) || "");
  const tab = linked || (p === "incident" ? p12 : eligible);
  const why = !eligible ? WHY_CHANGE : isEnded(t) ? WHY_ENDED : linked ? WHY_LINKED : null;
  return { mode: "problem", tab, find: why === null, why };
}
