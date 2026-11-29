/** Help Desk display helpers shared by the HD dashboard, My performance, the TAT card and the
 *  Performance page's Help Desk card, so an average time or a change chip reads the same
 *  everywhere. Pure (no imports): scripts/hdFormat.selfcheck.mjs runs it under plain Node. */

/** Hours → one adaptive unit: "35m" under an hour, "4.6h" under two days, else "2.3d". */
export function fmtDuration(hours: number | null | undefined, empty = "—"): string {
  if (hours == null || !Number.isFinite(hours)) return empty;
  const h = Math.max(0, hours);
  const m = Math.round(h * 60);
  if (m < 60) return `${m}m`;
  if (h < 48) return `${h.toFixed(1)}h`;
  return `${(h / 24).toFixed(1)}d`;
}

/** Days (the API's avg_resolution_days) → the same adaptive unit, never "0.0d". */
export const fmtDurationDays = (days: number | null | undefined, empty = "—"): string =>
  fmtDuration(days == null ? days : days * 24, empty);

const one = (n: number) => String(Number(n.toFixed(1)));

/** Text of a KPI change chip (magnitude only; the arrow gives the direction), or null when
 *  there is no previous period to compare with, so the chip is hidden rather than "new".
 *  `suffix` is the API's deltaSuffix: "%" relative change, " pts" percentage points (rates),
 *  " hrs" / " days" a time difference, " stars" a rating difference. */
export function deltaText(delta: number | null | undefined, suffix = "%"): string | null {
  if (delta == null || !Number.isFinite(delta)) return null;
  const n = Math.abs(delta);
  switch (suffix.trim()) {
    case "hrs": return fmtDuration(n);
    case "days": return fmtDurationDays(n);
    case "pts": return `${one(n)} pts`;
    case "stars": return `${one(n)}★`;
    default: return `${one(n)}${suffix.trim()}`;
  }
}

/** "1 ticket matches" / "3 tickets match": the verb agrees with the count. */
export const matchVerb = (n: number): string => (n === 1 ? "matches" : "match");

/** Agents with nothing in the window (no ticket assigned, none resolved) go behind a
 *  "Show N agents with no activity" toggle instead of a row of blanks. Order is kept. */
export function splitByActivity<R extends { assigned: number; resolved: number }>(rows: R[]): { active: R[]; idle: R[] } {
  const active: R[] = [], idle: R[] = [];
  for (const r of rows) (r.assigned || r.resolved ? active : idle).push(r);
  return { active, idle };
}

/** The ONE Help Desk helper for showing a stored code word to a person: "in_use" -> "In use",
 *  "network_sweep" -> "Network sweep", "preventive maintenance" -> "Preventive maintenance".
 *  Sentence case only (the first letter), so "VPN" or "P1 – Critical" stay as they are.
 *  Help Desk Chip colour maps still match: Chip keys "In use" the same as "in_use". */
export function humanize(v?: string | null): string {
  const s = (v ?? "").replace(/_/g, " ").replace(/\s+/g, " ").trim();
  return s ? s.charAt(0).toUpperCase() + s.slice(1) : "";
}

/** "Medium impact · High urgency" (blank parts dropped). */
export function impactUrgency(impact?: string | null, urgency?: string | null): string {
  return [impact && `${humanize(impact)} impact`, urgency && `${humanize(urgency)} urgency`].filter(Boolean).join(" · ");
}
