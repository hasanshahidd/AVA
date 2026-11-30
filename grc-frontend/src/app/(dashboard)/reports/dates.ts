// Date parsing/formatting for the Reports surfaces. Pure (no JSX) so it can be
// unit-checked in Node — see scripts/reportDates.selfcheck.mjs.

/**
 * Parse a date string the API returns into a correct instant.
 *
 * Two server shapes, two rules:
 *  - A NAIVE datetime ("2026-10-20 20:03:28", no zone) is UTC wall-clock (SQLAlchemy
 *    `datetime.utcnow()`). Parsed as-is JS treats it as LOCAL, so a 20:03 UTC save
 *    shows the PREVIOUS day in +offset zones ("saved 21 Oct" → "Updated 20 Oct").
 *    We normalise it to an explicit UTC instant.
 *  - A pure calendar date ("2026-10-21") means that exact day; `new Date("…")` reads
 *    it as UTC midnight, which is the day BEFORE for viewers west of UTC. We build it
 *    as a LOCAL date so the day is stable in every timezone.
 * Anything already carrying a zone (Z or ±hh:mm) is left untouched.
 */
export function parseServerDate(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  const s = iso.trim();
  const dateOnly = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s);
  if (dateOnly) {
    const d = new Date(Number(dateOnly[1]), Number(dateOnly[2]) - 1, Number(dateOnly[3]));
    return Number.isNaN(d.getTime()) ? null : d;
  }
  let t = s;
  const hasZone = /[zZ]$|[+-]\d{2}:?\d{2}$/.test(t);
  if (!hasZone && /^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}/.test(t)) {
    t = t.replace(' ', 'T') + 'Z';
  }
  const d = new Date(t);
  return Number.isNaN(d.getTime()) ? null : d;
}

/** A datetime-local value ('YYYY-MM-DDTHH:MM') showing instant `d` as wall-clock time in `timeZone`. */
export function toZoneInput(d: Date, timeZone: string): string {
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat('en-CA', {
      timeZone, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
    }).formatToParts(d).map((p) => [p.type, p.value]),
  );
  return `${parts.year}-${parts.month}-${parts.day}T${parts.hour}:${parts.minute}`;
}

/** Tomorrow at `hour`:00 in `timeZone`, as a datetime-local value. */
export function tomorrowAt(hour: number, timeZone: string, now = new Date()): string {
  const day = toZoneInput(new Date(now.getTime() + 86400 * 1000), timeZone).slice(0, 10);
  return `${day}T${String(hour).padStart(2, '0')}:00`;
}

// The house date format, shared with Help Desk (helpdesk/_dates.ts): "29 Nov 2026" / "29 Nov 2026, 13:00".
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

/** "29 Nov 2026" in the viewer's timezone, correct for both server shapes. */
export function fmtDate(iso: string | null | undefined): string {
  const d = parseServerDate(iso);
  return d ? `${d.getDate()} ${MONTHS[d.getMonth()]} ${d.getFullYear()}` : '-';
}

/** "29 Nov 2026, 13:00" for instant `d`, shown in `timeZone` (the viewer's zone when omitted). */
export function fmtDateTimeIn(d: Date, timeZone?: string): string {
  const p = Object.fromEntries(
    new Intl.DateTimeFormat('en-CA', {
      ...(timeZone ? { timeZone } : {}), year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
    }).formatToParts(d).map((x) => [x.type, x.value]),
  );
  return `${Number(p.day)} ${MONTHS[Number(p.month) - 1]} ${p.year}, ${p.hour}:${p.minute}`;
}

const ISO_DATE = /^(\d{4})-(\d{2})-(\d{2})$/;
const ISO_DATETIME = /^\d{4}-\d{2}-\d{2}[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d+))?)?([zZ]|[+-]\d{2}:?\d{2})?$/;

/**
 * A report cell value in the house format, the same rules as the server's file export
 * (backend report_scheduler/house_dates.py): a calendar date stays that day; an instant shows
 * as wall-clock time in `timeZone` (the workspace zone); a naive midnight timestamp is a date
 * stored in a DateTime column and shows as that date. Anything else is returned unchanged.
 */
export function fmtCell(v: string, timeZone?: string): string {
  const s = v.trim();
  if (ISO_DATE.test(s)) return fmtDate(s);
  const m = ISO_DATETIME.exec(s);
  if (!m) return v;
  if (!m[5] && m[1] === '00' && m[2] === '00' && !/[1-9]/.test(`${m[3] ?? ''}${m[4] ?? ''}`)) return fmtDate(s.slice(0, 10));
  const d = parseServerDate(s);
  return d ? fmtDateTimeIn(d, timeZone) : v;
}

/** 'GMT+5' / 'GMT+5:30' / 'GMT': the zone's offset at instant `d` (matches the server's house_dates.zone_label). */
export function zoneLabel(d: Date, timeZone?: string): string {
  const p = new Intl.DateTimeFormat('en-GB', { ...(timeZone ? { timeZone } : {}), timeZoneName: 'shortOffset' }).formatToParts(d);
  return p.find((x) => x.type === 'timeZoneName')?.value ?? 'GMT';
}

/**
 * For documents sent outside (a regulator): "30 Nov 2026, 02:40 GMT+5 (29 Nov, 21:40 UTC)", the UTC
 * day repeated only when it differs; a UTC zone reads "29 Nov 2026, 21:40 UTC". Same as the
 * server's house_dates.fmt_with_utc, so the screen and the .docx / printed report agree.
 */
export function fmtWithUtc(d: Date, timeZone?: string): string {
  const label = zoneLabel(d, timeZone);
  const utc = fmtDateTimeIn(d, 'UTC');
  if (label === 'GMT') return `${utc} UTC`;
  const local = fmtDateTimeIn(d, timeZone);
  const sameDay = local.split(',')[0] === utc.split(',')[0];
  const [day, time] = utc.split(', ');
  return `${local} ${label} (${sameDay ? time : `${day.split(' ').slice(0, 2).join(' ')}, ${time}`} UTC)`;
}
