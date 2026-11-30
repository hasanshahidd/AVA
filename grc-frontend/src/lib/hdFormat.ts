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

/** Words that are acronyms however they were stored ("easm" -> "EASM", "has_edr" -> "Has EDR"). */
const ACRONYMS: Record<string, string> = Object.fromEntries(
  ["easm", "edr", "xdr", "av", "os", "ip", "cpu", "sla", "ola", "ci", "cmdb", "kb", "vpn", "pci", "cde",
    "fqdn", "dns", "api", "sso", "mfa", "ldap", "url", "ssl", "tls", "it", "hr", "id", "snmp", "ssh", "rdp", "smb"]
    .map((w) => [w, w.toUpperCase()]).concat([["ephi", "ePHI"]]));

/** The ONE Help Desk helper for showing a stored code word to a person: "in_use" -> "In use",
 *  "network_sweep" -> "Network sweep", "preventive maintenance" -> "Preventive maintenance".
 *  Sentence case only (the first letter), so "VPN" or "P1 – Critical" stay as they are; known
 *  acronyms are upper-cased ("easm" -> "EASM", "has_edr" -> "Has EDR").
 *  Help Desk Chip colour maps still match: Chip keys "In use" the same as "in_use". */
export function humanize(v?: string | null): string {
  const s = (v ?? "").replace(/_/g, " ").replace(/\s+/g, " ").trim();
  return s.split(" ").filter(Boolean)
    .map((w, i) => ACRONYMS[w.toLowerCase()] ?? (i ? w : w.charAt(0).toUpperCase() + w.slice(1))).join(" ");
}

/** A stored value shown in a detail grid: strings humanized, anything else as is. */
export const humanValue = (v: unknown): unknown => (typeof v === "string" ? humanize(v) : v);

/** Seconds -> "45s" / "12m" / "3h 5m" / "2d 4h": the same text the report files carry
 *  (backend reporting_router._fmt_duration), so a preview cell reads like the download. */
export function fmtSeconds(v: unknown): string | null {
  const n = typeof v === "string" && v.trim() !== "" ? Number(v) : v;
  if (typeof n !== "number" || !Number.isFinite(n) || n < 0) return null;
  const s = Math.round(n);
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
  if (d) return `${d}d ${h}h`;
  if (h) return `${h}h ${m}m`;
  return m ? `${m}m` : `${s % 60}s`;
}

/** The previous window's figure a change chip is measured from, in the KPI's own unit
 *  ("0m", "25%", "4.2/5"); null when there was no previous data. */
export function baselineText(prev: number | null | undefined, suffix = "%"): string | null {
  if (prev == null || !Number.isFinite(prev)) return null;
  switch (suffix.trim()) {
    case "hrs": return fmtDuration(prev);
    case "days": return fmtDurationDays(prev);
    case "pts": return `${one(prev)}%`;
    case "stars": return `${one(prev)}/5`;
    default: return one(prev);
  }
}

/** "Medium impact · High urgency" (blank parts dropped). */
export function impactUrgency(impact?: string | null, urgency?: string | null): string {
  return [impact && `${humanize(impact)} impact`, urgency && `${humanize(urgency)} urgency`].filter(Boolean).join(" · ");
}
