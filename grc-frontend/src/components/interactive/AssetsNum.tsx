'use client';
/**
 * An asset count that names its assets (`ids`) and proves itself: it opens the inventory list of those assets
 * only when that list holds every one of them. Ids that are not inventory assets (an ad-hoc scan target) leave
 * the number plain, with the reason in its tooltip.
 * A long list of numbers passes `known`: the ids that list holds, read once for the whole page (useKnownAssets),
 * instead of one check per number (the Software register has ~4,000 of them).
 */
import type { ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';
import { getEntity } from '@/lib/interactive/entities';
import { Drill } from './Drill';

/** The ids (of `ids`) that the inventory list holds: the asset filter is per row, so one read answers every number. */
export function useKnownAssets(ids: number[]) {
  const id = Array.from(new Set(ids)).sort((a, b) => a - b).join(',') || '0';
  return useQuery({ queryKey: ['idash', 'assets-known', id], staleTime: 60_000,
    queryFn: async () => new Set((await getEntity('assets')!.fetch({ id }, { skip: 0, limit: 1_000_000 })).rows.map((r) => (r as { id: number }).id)) });
}

export function AssetsNum({ ids, label, children, className, known }: { ids: number[]; label: string; children?: ReactNode; className?: string; known?: ReadonlySet<number> }) {
  const id = ids.join(',') || '0';
  const q = useQuery({ queryKey: ['idash', 'assets-num', id], queryFn: async () => (await getEntity('assets')!.fetch({ id }, { skip: 0, limit: 1 })).total, staleTime: 60_000, enabled: !known });
  const held = known ? ids.filter((i) => known.has(i)).length : q.data;
  if (held !== ids.length) {
    return <span className={className} data-findings-num-plain title={held == null ? undefined : `${ids.length - held} of ${ids.length} ${ids.length - held === 1 ? 'is' : 'are'} not in the asset inventory (for example an ad-hoc scan target): no inventory list to open.`}>{children ?? ids.length}</span>;
  }
  return <Drill as="span" variant="text" scope="none" entity="assets" filters={{ id }} count={ids.length} label={label} title={label} className={className}>{children ?? ids.length}</Drill>;
}
