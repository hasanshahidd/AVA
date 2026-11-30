// Self-check for parseServerDate. Run: node scripts/reportDates.selfcheck.mjs (Node 22.18+).
// Every assertion is timezone-stable (epoch ms via Date.UTC, or LOCAL calendar getters),
// so it passes regardless of the machine's TZ — the point of the fix.
import assert from 'node:assert/strict';
import { fmtCell, fmtDateTimeIn, fmtWithUtc, parseServerDate } from '../src/app/(dashboard)/reports/dates.ts';

// Naive server datetime (SQLAlchemy utcnow, no zone) must be read as UTC, not local.
assert.equal(
  parseServerDate('2026-10-20 20:03:28').getTime(),
  Date.UTC(2026, 9, 20, 20, 3, 28),
  'naive datetime not treated as UTC — the "saved 21 Oct shows 20 Oct" bug',
);
// Fractional seconds + a T separator, still naive → UTC.
assert.equal(parseServerDate('2026-10-20T20:03:28.305').getTime(), Date.UTC(2026, 9, 20, 20, 3, 28, 305));

// Pure calendar date → that exact LOCAL day (no UTC-midnight shift).
const d = parseServerDate('2026-10-21');
assert.equal(d.getFullYear(), 2026);
assert.equal(d.getMonth(), 9);   // October
assert.equal(d.getDate(), 21);   // stays the 21st in every timezone

// Already-zoned strings are left exactly as-is.
assert.equal(parseServerDate('2026-10-20T20:03:28Z').getTime(), Date.UTC(2026, 9, 20, 20, 3, 28));
assert.equal(parseServerDate('2026-10-20T20:03:28+05:00').getTime(), Date.UTC(2026, 9, 20, 15, 3, 28));

// Empty / bad input → null (fmtDate renders '-').
assert.equal(parseServerDate(''), null);
assert.equal(parseServerDate(null), null);
assert.equal(parseServerDate('not-a-date'), null);

// The house display format (same as Help Desk): "29 Nov 2026, 13:00", 24-hour, in the given zone.
assert.equal(fmtDateTimeIn(new Date(Date.UTC(2026, 10, 29, 20, 5)), 'UTC'), '29 Nov 2026, 20:05');
assert.equal(fmtDateTimeIn(new Date(Date.UTC(2026, 10, 29, 20, 5)), 'Asia/Karachi'), '30 Nov 2026, 01:05');
assert.equal(fmtDateTimeIn(new Date(Date.UTC(2026, 8, 1, 0, 0)), 'UTC'), '1 Sep 2026, 00:00');

// Report cells: instants in the workspace zone, dates stay their day, other text unchanged.
assert.equal(fmtCell('2026-11-29T21:40:00', 'Asia/Karachi'), '30 Nov 2026, 02:40');
assert.equal(fmtCell('2026-11-29T21:40:00Z', 'UTC'), '29 Nov 2026, 21:40');
assert.equal(fmtCell('2026-11-29', 'America/New_York'), '29 Nov 2026');
assert.equal(fmtCell('2026-11-29T00:00:00', 'Asia/Karachi'), '29 Nov 2026');
assert.equal(fmtCell('Network sweep', 'UTC'), 'Network sweep');
assert.equal(fmtCell('INC-2026-11', 'UTC'), 'INC-2026-11');

// Regulator documents: workspace time with its offset, UTC alongside (same as house_dates.fmt_with_utc).
const late = new Date(Date.UTC(2026, 10, 29, 21, 40));
assert.equal(fmtWithUtc(late, 'Asia/Karachi'), '30 Nov 2026, 02:40 GMT+5 (29 Nov, 21:40 UTC)');
assert.equal(fmtWithUtc(new Date(Date.UTC(2026, 10, 29, 8, 40)), 'Asia/Kolkata'), '29 Nov 2026, 14:10 GMT+5:30 (08:40 UTC)');
assert.equal(fmtWithUtc(late, 'UTC'), '29 Nov 2026, 21:40 UTC');

console.log('reportDates.selfcheck OK');
