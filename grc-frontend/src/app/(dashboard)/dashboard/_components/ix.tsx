'use client';

/**
 * Interaction helpers for the Performance dashboard (docs/interactive/KIT.md).
 *
 *   useFindingCounts(summary)  the finding numbers for the page: the exec summary, or the faceted recount
 *                              under a page cross-filter. Every finding tile reads this one hook, so a
 *                              Ctrl+click anywhere recounts all of them together.
 *   useFlow()                  opened vs resolved per day under the page filter (bars = their drill totals)
 *   riskUnits / idFilter       asset counts on this page are ROLLED UP (one apex domain = one asset); a
 *                              number only drills when the ids we can name add up to exactly that number.
 *   <Num>                      an inline number that drills    <NotFiltered>  the honest marker for a tile
 *                              whose source cannot apply the page filter
 */
import Link from 'next/link';
import type { ReactNode } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { Drill, usePageFilters, type DrillProps } from '@/components/interactive';
import { findingsFlow, findingsSummary, type FindingCounts } from '@/lib/interactive/api';
import { getEntity } from '@/lib/interactive/entities';
import findingsEntity from '@/lib/interactive/entities/findings';
import { enc, type Filters } from '@/lib/interactive/filters';
import { dnsName, externalUnitKey, isExternalAsset } from '@/lib/domains';
import { toBand, type Band } from './kit';

type Q<X> = { data?: X | null; isLoading: boolean; isFetching?: boolean };

export function useFindingCounts(q: Q<{ findings: FindingCounts; top_assets?: FindingCounts['top_assets'] }>) {
  const pf = usePageFilters();
  const filtered = useQuery({
    queryKey: ['idash', 'findings-summary', pf.filters], queryFn: () => findingsSummary(pf.filters),
    enabled: pf.active, placeholderData: keepPreviousData, staleTime: 15_000, retry: 1,
  });
  const f: FindingCounts | undefined = pf.active ? filtered.data?.findings : q.data?.findings;
  return {
    pf, f,
    topAssets: (pf.active ? filtered.data?.findings.top_assets : q.data?.top_assets) ?? [],
    loading: q.isLoading || (pf.active && filtered.isLoading),
    busy: (!!q.isFetching && !q.isLoading) || (pf.active && filtered.isFetching),
    registerHref: findingsEntity.toRegisterUrl(pf.filters),
  };
}

/** AI-pentest findings are counted on stored rows (not distinct findings): the same rule as the exec summary. */
export const PENTEST: Filters = { raw: '1', ai_pentest: '1' };
export function usePentestCounts() {
  const pf = usePageFilters();
  const q = useQuery({
    queryKey: ['idash', 'findings-summary', { ...pf.filters, ...PENTEST }], queryFn: () => findingsSummary({ ...pf.filters, ...PENTEST }),
    enabled: pf.active, placeholderData: keepPreviousData, staleTime: 15_000, retry: 1,
  });
  return { active: pf.active, f: q.data?.findings, busy: pf.active && q.isFetching };
}

export const FLOW_DAYS = 90;
export function useFlow(shared: object = {}) {
  const pf = usePageFilters();
  return useQuery({
    queryKey: ['idash', 'findings-flow', pf.filters, FLOW_DAYS], queryFn: () => findingsFlow(pf.filters, FLOW_DAYS),
    placeholderData: keepPreviousData, retry: 1, ...shared,
  });
}
/** 'YYYY-MM-DD..YYYY-MM-DD' — the value of the findings `first` / `resolved` facets. */
export const span = (from: string, to: string) => `${from.slice(0, 10)}..${to.slice(0, 10)}`;

/** An id-list filter for the `assets` entity. An empty list must match nothing, never everything. */
export const idFilter = (ids: (number | string)[]): Filters => ({ id: ids.length ? enc.list(ids) : '0' });

export type UnitAsset = {
  id: number; name: string; host_name?: string | null; score: number | null; band?: { label: string } | null; owner_id?: number | null; cde_environment?: boolean | null;
  internet_facing?: boolean | null; is_internet_facing?: boolean | null; origin_source?: string | null; last_seen_source?: string | null;
};
export type Unit = { key: string; rep: UnitAsset; external: boolean; band: Band; owned: boolean; cde: boolean };
/** The page's asset basis: internal assets one by one, external hosts rolled up to their apex domain,
 *  represented by the weakest (highest-risk) host — the rule behind every asset count on this page. */
export function riskUnits(assets: UnitAsset[]): Unit[] {
  const m = new Map<string, Unit>();
  for (const a of assets) {
    const external = isExternalAsset(a);
    const key = external ? externalUnitKey(a, dnsName(a)) : `int:${a.id}`;
    const cur = m.get(key);
    if (!cur) m.set(key, { key, rep: a, external, band: 'unknown', owned: a.owner_id != null, cde: !!a.cde_environment });
    else {
      cur.cde = cur.cde || !!a.cde_environment;
      if ((a.score ?? -1) > (cur.rep.score ?? -1)) cur.rep = a;
      cur.owned = cur.owned || a.owner_id != null;
    }
  }
  const out = Array.from(m.values());
  for (const u of out) u.band = toBand(u.rep.band?.label, u.rep.score);
  return out;
}
export const unitIds = (units: Unit[]) => units.map((u) => u.rep.id);

/** Inline number that drills (sentences, sub-lines). Renders a span, so it can sit inside a <p>. */
export function Num({ children, className = '', ...p }: DrillProps) {
  return <Drill as="span" variant="text" className={`font-semibold tabular-nums text-[#0F172A] ${className}`} {...p}>{children}</Drill>;
}

/** Assets by id: drills only when the ids add up to the number on screen (otherwise the bases disagree). */
export function AssetNum({ ids, n, label, title, children, className }: { ids: (number | string)[] | null; n: number; label: string; title?: string; children: ReactNode; className?: string }) {
  return <Num entity="assets" scope="none" filters={idFilter(ids ?? [])} count={n} label={label} title={title ?? label} disabled={!ids || ids.length !== n} className={className}>{children}</Num>;
}

/** A drill on an entity another module owns: a real <Drill> once that entity is implemented, a link until then. */
export function DrillOr({ href, children, className = '', ...p }: DrillProps & { href: string }) {
  if (getEntity(p.entity)?.implemented) return <Drill className={className} {...p}>{children}</Drill>;
  return <Link href={href} className={`${className} rounded-[4px] hover:text-[#005B96] hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96]`} title={`${p.label ?? 'Open'} — open in the module`}>{children}</Link>;
}

/** Shown in a tile header while a page filter is active and that tile's source cannot apply it. */
export function NotFiltered() {
  const pf = usePageFilters();
  if (!pf.active) return null;
  const keys = Object.keys(pf.filters), q = keys.includes('q');
  const words = q ? (keys.length > 1 ? 'not filtered by search or filters' : 'not filtered by search') : 'not filtered';
  return (
    <span data-not-filtered title={`The page ${q ? 'search and filters are' : 'filter is'} about findings; this tile's source cannot apply ${q ? 'them' : 'it'}, so it still shows every record.`}
      className="shrink-0 cursor-help whitespace-nowrap rounded-full border border-dashed border-[#CBD5E1] px-2 py-[1px] text-[10.5px] font-medium leading-[1.5] text-[#64748B]">{words}</span>
  );
}
