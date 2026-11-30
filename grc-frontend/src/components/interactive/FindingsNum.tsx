'use client';
/**
 * A findings number that proves itself before it becomes a control: it asks the findings summary for the
 * total behind `filters` and drills only when that total equals the number on screen. Use it for numbers that
 * were counted by another query than the finding basis (a stamped report count, an attack-path coverage
 * counter); when the two disagree the number stays plain and its tooltip says by how much.
 */
import type { ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';
import { findingsSummary } from '@/lib/interactive/api';
import type { Filters } from '@/lib/interactive/filters';
import { Drill } from './Drill';

export function FindingsNum({ n, filters, label, children }: { n: number; filters: Filters; label: string; children?: ReactNode }) {
  const q = useQuery({ queryKey: ['idash', 'findings-num', filters], queryFn: () => findingsSummary(filters), staleTime: 60_000, retry: 1 });
  const total = q.data?.total;
  if (total !== n) {
    // still a control: a disabled drill opens the findings register, its tooltip says the list is not filtered to it
    // not proven yet (summary still loading or failed): still a drill; the drawer shows the list's own total
    if (total == null) return <Drill as="span" variant="text" scope="none" entity="findings" filters={filters} count={n} label={label} title={label}>{children ?? n}</Drill>;
    return <Drill as="span" variant="text" scope="none" entity="findings" disabled data-findings-num-plain="" label={`${label} (the list behind it holds ${total}, not ${n})`}>{children ?? n}</Drill>;
  }
  return <Drill as="span" variant="text" scope="none" entity="findings" filters={filters} count={n} label={label} title={label}>{children ?? n}</Drill>;
}

/** The number of findings behind `filters`, read from the findings summary itself, as a control: the number
 *  IS the total of the list it opens. Use it where no other query has to agree (a count the page did not have). */
export function FindingsTotal({ filters, label }: { filters: Filters; label: string }) {
  const q = useQuery({ queryKey: ['idash', 'findings-num', filters], queryFn: () => findingsSummary(filters), staleTime: 60_000, retry: 1 });
  if (!q.data) return <span data-findings-num-plain aria-busy="true">…</span>;
  return <Drill as="span" variant="text" scope="none" entity="findings" filters={filters} count={q.data.total} label={label} title={label}>{q.data.total}</Drill>;
}
