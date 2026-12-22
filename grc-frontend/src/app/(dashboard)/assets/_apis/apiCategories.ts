'use client';

/*
 * API categories in the catalogue: GET /api-security/map (each API's domain, channels, exposure, sensitivity,
 * confidence, why, found by + the bank map groups) and GET /api-security/categories (the lists).
 * Filters and the group-by live in the URL (api.domain, api.channel, api.exposure, api.sens, api.group).
 */
import { useMemo } from 'react';
import { useQuery } from '@tanstack/react-query';
import apiClient from '@/lib/api';
import { useUrlState } from '@/lib/interactive/nav';

export type Cat = { key: string; label: string };
export type Categories = { domains: Cat[]; channels: Cat[]; sensitivity: Cat[]; exposures: Cat[] };
export type ApiCategory = {
  id: number; name: string; base_url: string; gateway: string | null; found_by: string[]; open_findings: number;
  domain: string; channels: string[]; exposure: string; sensitivity: string[]; confidence: number; why: string[];
  manual_fields: string[]; manual_by: string | null; manual_at: string | null;
};
export type MapGroup = Cat & { api_ids: number[]; count: number; open_findings: number };
export type BankMap = {
  channels: MapGroup[]; domains: MapGroup[]; exposures: MapGroup[];
  gateway: { count: number; names: string[]; api_ids: number[]; open_findings: number }; apis: ApiCategory[];
};

export const MAP_KEY = ['api-catalogue', 'map'];
export const BTN = 'inline-flex cursor-pointer items-center gap-1.5 whitespace-nowrap rounded-[8px] border border-[#005B96] bg-white px-2.5 py-[5px] text-[11.5px] font-semibold text-[#005B96] hover:bg-[#EFF5FA] disabled:cursor-default disabled:opacity-50';
export const BTN_PRIMARY = 'inline-flex cursor-pointer items-center gap-1.5 whitespace-nowrap rounded-[8px] border border-[#005B96] bg-[#005B96] px-2.5 py-[5px] text-[11.5px] font-semibold text-white hover:bg-[#004a7a] disabled:cursor-default disabled:opacity-50';
export const SELECT = 'rounded-[8px] border border-[#D5DBE3] bg-white px-2 py-1 text-[12px] text-[#0F172A] focus:border-[#005B96] focus:outline-none';
export const INPUT = 'w-full rounded-[8px] border border-[#D5DBE3] bg-white px-2.5 py-1.5 text-[12.5px] text-[#0F172A] focus:border-[#005B96] focus:outline-none';
export const LBL = 'mb-1 block text-[11px] font-semibold uppercase tracking-[.04em] text-[#64748B]';
export const errText = (e: any) => e?.response?.data?.detail || e?.message || 'Request failed';

export function useCategories() {
  return useQuery({ queryKey: ['api-categories'], staleTime: 3600_000,
    queryFn: async () => (await apiClient.get('/api-security/categories')).data as Categories });
}

export function useBankMap() {
  return useQuery({ queryKey: MAP_KEY, queryFn: async () => (await apiClient.get('/api-security/map')).data as BankMap });
}

export const labelOf = (list: Cat[] | undefined, key: string) => list?.find((c) => c.key === key)?.label ?? key;

export type GroupBy = '' | 'domain' | 'channel' | 'exposure';

/** The catalogue rows filtered by the URL filters and ordered by the group-by; groupOf names a row's group. */
export function useCategorised<T extends { id: number; name: string }>(rows: T[]) {
  const map = useBankMap();
  const cats = useCategories();
  const [domain, setDomain] = useUrlState<string>('api.domain', '');
  const [channel, setChannel] = useUrlState<string>('api.channel', '');
  const [exposure, setExposure] = useUrlState<string>('api.exposure', '');
  const [sens, setSens] = useUrlState<string>('api.sens', '');
  const [group, setGroup] = useUrlState<GroupBy>('api.group', '', ['', 'domain', 'channel', 'exposure']);
  const byId = useMemo(() => new Map((map.data?.apis ?? []).map((a) => [a.id, a])), [map.data]);
  const groupOf = (id: number) => {
    const c = byId.get(id);
    if (!c || !group) return '';
    if (group === 'domain') return labelOf(cats.data?.domains, c.domain);
    if (group === 'exposure') return labelOf(cats.data?.exposures, c.exposure);
    return c.channels.length ? c.channels.map((k) => labelOf(cats.data?.channels, k)).join(' + ') : 'Not known';
  };
  const filtered = rows.filter((r) => {
    const c = byId.get(r.id);
    if (!c) return !(domain || channel || exposure || sens);
    return (!domain || c.domain === domain)
      && (!channel || (channel === 'unknown' ? !c.channels.length : c.channels.includes(channel)))
      && (!exposure || c.exposure === exposure) && (!sens || c.sensitivity.includes(sens));
  });
  const ordered = group ? [...filtered].sort((a, b) => groupOf(a.id).localeCompare(groupOf(b.id)) || a.name.localeCompare(b.name)) : filtered;
  return {
    rows: ordered, groupOf, byId, map, cats,
    filters: { domain, channel, exposure, sens, group },
    set: { domain: setDomain, channel: setChannel, exposure: setExposure, sens: setSens, group: setGroup },
  };
}
