/** Small hooks/helpers shared by the operational pages (pentest, advisories, agents, connectors, reports). */
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { getEntity } from './entities';

/** An id filter that matches nothing: an empty selection must drill to an empty list, never to everything. */
export const NO_ID = '0';
export const idList = (xs: (number | string)[]) => (xs.length ? xs.join(',') : NO_ID);

/**
 * Of these inventory asset ids, the ones the `assets` entity can actually list. A tile that says
 * "N assets" counts through this, so it equals its drawer even when a record still points at an asset
 * that has since been removed from the inventory.
 */
export function useInventoryIds(ids: number[]): number[] {
  const key = [...ids].sort((a, b) => a - b).join(',');
  const q = useQuery({
    queryKey: ['idash', 'inventory-ids', key], enabled: ids.length > 0, placeholderData: keepPreviousData,
    queryFn: async () => new Set<number>((await getEntity('assets')!.fetch({ id: key }, { skip: 0, limit: 5000 })).rows.map((a: { id: number }) => a.id)),
  });
  return ids.filter((id) => q.data?.has(id));
}
