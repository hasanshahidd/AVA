/**
 * The calendar an SLA clock runs on, in words, from the same data the engine uses
 * (GET /helpdesk/sla: each policy row carries `round_the_clock`, set from the priority
 * target's service window exactly as sla.recompute does). Settings → SLA policies and
 * Settings → Priority targets both read these helpers, so they can never disagree.
 * Pure (no React), tested by scripts/helpdesk-subpages.selfcheck.mjs. Private file: not a route.
 */

const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const DAY3 = (d: string) => d.slice(0, 3);

type Day = { workday: string; start_time?: string | null; end_time?: string | null };
type Row = { code?: string | null; priority?: string | null; round_the_clock?: boolean };
export type Policy = { process?: string | null; priorities?: Row[]; service_days?: Day[] };

/** "Mon–Fri, 09:00–17:00" when the days share hours; otherwise each day with its hours; "No working days". */
export function workdays(days?: Day[]): string {
  const on = WEEKDAYS.map((d) => (days || []).find((x) => x.workday === d)).filter(Boolean) as Day[];
  if (!on.length) return "No working days";
  const hours = (x: Day) => `${String(x.start_time || "").slice(0, 5)}–${String(x.end_time || "").slice(0, 5)}`;
  const same = on.every((x) => hours(x) === hours(on[0]));
  const idx = on.map((x) => WEEKDAYS.indexOf(x.workday));
  const run = idx.every((v, i) => i === 0 || v === idx[i - 1] + 1);
  const names = run && on.length > 2 ? `${DAY3(on[0].workday)}–${DAY3(on[on.length - 1].workday)}` : on.map((x) => DAY3(x.workday)).join(", ");
  return same ? `${names}, ${hours(on[0])}` : on.map((x) => `${DAY3(x.workday)} ${hours(x)}`).join(" · ");
}

/** ["P1", "P2", "P4"] → "P1–P2, P4"; names without a code are listed as they are. */
export function codeRanges(codes: string[]): string {
  const nums = codes.map((c) => /^P(\d)$/.exec(c)?.[1]).filter(Boolean).map(Number).sort((a, b) => a - b);
  const other = codes.filter((c) => !/^P\d$/.test(c));
  const out: string[] = [];
  for (let i = 0; i < nums.length; i++) {
    let j = i;
    while (j + 1 < nums.length && nums[j + 1] === nums[j] + 1) j++;
    out.push(i === j ? `P${nums[i]}` : `P${nums[i]}–P${nums[j]}`);
    i = j;
  }
  return [...out, ...other].join(", ");
}

/**
 * One line per calendar a policy's priorities run on, e.g.
 * [{ who: "P1–P2", when: "24×7 (round the clock)" }, { who: "P3–P5", when: "Mon–Fri, 09:00–17:00" }].
 * A policy with no 24×7 row is one line for every priority ("All priorities").
 */
export function calendarLines(p: Policy): { who: string; when: string; always: boolean }[] {
  const rows = p.priorities || [];
  const name = (r: Row) => r.code || r.priority || "Priority removed";
  const always = rows.filter((r) => r.round_the_clock).map(name);
  const office = rows.filter((r) => !r.round_the_clock).map(name);
  const hours = workdays(p.service_days);
  if (!always.length) return [{ who: "All priorities", when: hours, always: false }];
  if (!office.length) return [{ who: "All priorities", when: "24×7 (round the clock)", always: true }];
  return [
    { who: codeRanges(always), when: "24×7 (round the clock)", always: true },
    { who: codeRanges(office), when: hours, always: false },
  ];
}

/** The working hours a business-hours target of `process` counts (its process policy), or null when no policy runs it. */
export function businessHoursOf(policies: (Policy & { enabled?: boolean })[], process: string): string | null {
  const pol = policies.find((s) => s.process === process && s.enabled !== false);
  return pol ? workdays(pol.service_days) : null;
}

type Holiday = { id?: number; holiday_date: string; description?: string | null; weekly_off?: boolean };
type HolidayList = { name: string; holiday_list_name: string; holidays?: Holiday[] };

/** The public holidays (never weekly offs) dated in `year`, across all lists, by date: what the
 *  "Holidays in <year>" tile counts and opens, so the number always equals the rows shown. */
export function holidaysInYear(lists: HolidayList[], year: number): { list: string; listName: string; date: string; name: string }[] {
  return lists.flatMap((l) => (l.holidays || [])
    .filter((h) => !h.weekly_off && String(h.holiday_date || "").startsWith(`${year}-`))
    .map((h) => ({ list: l.name, listName: l.holiday_list_name, date: h.holiday_date, name: h.description || "Holiday" })))
    .sort((a, b) => a.date.localeCompare(b.date) || a.listName.localeCompare(b.listName));
}
