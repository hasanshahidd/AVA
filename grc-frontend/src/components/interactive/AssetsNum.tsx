'use client';
/**
 * An asset count that names its assets (`ids`) and proves itself: it opens the inventory list of those assets
 * only when that list holds every one of them. Ids that are not inventory assets (an ad-hoc scan target) leave
 * the number plain, with the reason in its tooltip.
 */
import type { ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';
import { getEntity } from '@/lib/interactive/entities';
import { Drill } from './Drill';

export function AssetsNum({ ids, label, children, className }: { ids: number[]; label: string; children?: ReactNode; className?: string }) {
  const id = ids.join(',') || '0';
  const q = useQuery({ queryKey: ['idash', 'assets-num', id], queryFn: async () => (await getEntity('assets')!.fetch({ id }, { skip: 0, limit: 1 })).total, staleTime: 60_000 });
  if (q.data !== ids.length) {
    return <span className={className} data-findings-num-plain title={q.data == null ? undefined : `${ids.length - q.data} of ${ids.length} ${ids.length - q.data === 1 ? 'is' : 'are'} not in the asset inventory (for example an ad-hoc scan target): no inventory list to open.`}>{children ?? ids.length}</span>;
  }
  return <Drill as="span" variant="text" scope="none" entity="assets" filters={{ id }} count={ids.length} label={label} title={label} className={className}>{children ?? ids.length}</Drill>;
}
