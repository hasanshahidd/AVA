/**
 * The ONE place Help Desk converts between an <input type="datetime-local"> and the API.
 * The input holds the viewer's local wall-clock time with no zone; the API stores UTC
 * and returns ISO with a "Z" (older rows come back naive and are read as UTC by utcDate).
 *   fromLocalInput("2026-12-05T10:00") in PKT -> "2026-12-05T05:00:00.000Z"
 *   toLocalInput("2026-12-05T05:00:00Z")      -> "2026-12-05T10:00" in PKT
 */
import { utcDate } from "./_ui";

const pad = (n: number) => String(n).padStart(2, "0");

/** API timestamp -> datetime-local value in the viewer's local time ("" when blank/invalid). */
export function toLocalInput(iso?: string | null): string {
  const d = utcDate(iso);
  if (!iso || Number.isNaN(d.getTime())) return "";
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/** datetime-local value (local wall clock) -> UTC ISO for the API, or null when blank/invalid. */
export function fromLocalInput(local?: string | null): string | null {
  if (!local) return null;
  const d = new Date(local); // a zone-less date-time string is parsed as LOCAL time
  return Number.isNaN(d.getTime()) ? null : d.toISOString();
}

/** A friendly error when a start/end window is out of order, else null. Blank ends are allowed. */
export function windowError(start?: string | null, end?: string | null, what = "planned end"): string | null {
  if (!start || !end) return null;
  return new Date(end).getTime() <= new Date(start).getTime() ? `The ${what} must be after the start.` : null;
}

/** API timestamp -> the viewer's local date and time, or "—". */
export function fmtLocal(iso?: string | null): string {
  const d = utcDate(iso);
  return iso && !Number.isNaN(d.getTime()) ? d.toLocaleString() : "—";
}
