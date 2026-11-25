/** Help Desk reporting window: the last `days` days ending today, as API date strings (UTC).
 *  Shared by the Help Desk dashboard and the Performance page's Help Desk lens so both
 *  always query the identical window. */
export function periodRange(days: number): { from_date: string; to_date: string } {
  const to = new Date();
  const from = new Date(to.getTime() - (days - 1) * 86400 * 1000);
  const iso = (d: Date) => d.toISOString().slice(0, 10);
  return { from_date: iso(from), to_date: iso(to) };
}
