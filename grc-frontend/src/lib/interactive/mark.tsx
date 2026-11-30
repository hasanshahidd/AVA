import type { ReactNode } from 'react';

/** Case-insensitive "does this row match the search text" over a few strings (local SmartSearch mode). */
export function matches(q: string, ...hay: (string | number | null | undefined)[]): boolean {
  const n = q.trim().toLowerCase();
  if (!n) return true;
  return hay.some((h) => h != null && String(h).toLowerCase().includes(n));
}

/** Highlights every occurrence of the search text inside a cell. Renders plain text when there is no query. */
export function Mark({ text, q }: { text?: string | number | null; q?: string }): ReactNode {
  const s = text == null ? '' : String(text);
  const n = (q ?? '').trim().toLowerCase();
  if (!n || !s) return s;
  const low = s.toLowerCase();
  const out: ReactNode[] = [];
  let i = 0;
  for (let at = low.indexOf(n); at !== -1; at = low.indexOf(n, i)) {
    if (at > i) out.push(s.slice(i, at));
    out.push(<mark key={at} className="rounded-[2px] bg-[#FDE68A] px-0 text-inherit">{s.slice(at, at + n.length)}</mark>);
    i = at + n.length;
  }
  if (i < s.length) out.push(s.slice(i));
  return <>{out}</>;
}
