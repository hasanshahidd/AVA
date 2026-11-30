/** The ONE Help Desk date format: "29 Nov 2026" and "29 Nov 2026, 13:00" (24-hour,
 *  viewer's local time). Server timestamps are naive UTC, so they go through utcDate;
 *  a bare "2026-11-29" is a calendar day and is read as that local day (no TZ shift). */
// no import from _ui: _ui itself uses these (same naive-UTC rule as _ui.utcDate)
const utcDate = (iso: string) => new Date(/[zZ]$|[+-]\d{2}:?\d{2}$/.test(iso) ? iso : `${iso}Z`);

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const pad = (n: number) => String(n).padStart(2, "0");

export function toDate(v?: string | Date | null): Date | null {
  if (!v) return null;
  const d = v instanceof Date ? v : /^\d{4}-\d{2}-\d{2}$/.test(v) ? new Date(`${v}T00:00:00`) : utcDate(v);
  return isNaN(d.getTime()) ? null : d;
}

/** "29 Nov 2026" (fallback when empty/invalid). */
export function fmtDate(v?: string | Date | null, fallback = "—"): string {
  const d = toDate(v);
  return d ? `${d.getDate()} ${MONTHS[d.getMonth()]} ${d.getFullYear()}` : fallback;
}

/** "29 Nov 2026, 13:00" (fallback when empty/invalid). */
export function fmtDateTime(v?: string | Date | null, fallback = "—"): string {
  const d = toDate(v);
  return d ? `${fmtDate(d)}, ${pad(d.getHours())}:${pad(d.getMinutes())}` : fallback;
}

/** "29 Nov" for chart axes, where the year is in the card's caption. */
export function fmtDay(v?: string | Date | null): string {
  const d = toDate(v);
  return d ? `${d.getDate()} ${MONTHS[d.getMonth()]}` : String(v ?? "");
}

/** "Nov 2026" for month labels. */
export function fmtMonth(v?: string | Date | null): string {
  const d = toDate(v);
  return d ? `${MONTHS[d.getMonth()]} ${d.getFullYear()}` : String(v ?? "");
}
