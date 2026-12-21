'use client';

/**
 * Shared data + formatting for the CIS dashboard (docs/cis-dashboard/PLAN.md). Data comes from
 * /compliance-plugins/cis-dashboard/* (one request per widget group, cached 60 s server-side); the filters live in
 * the URL (?pf.*) so a link or a saved view reproduces the page.
 */
import { useEffect, useMemo, useState, type ReactNode } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { compliancePluginsApi } from '@/lib/api';
import { useUrlFilters, type FilterGroup, type FilterValue } from '@/components/interactive';
import { SEV, T, type Tone } from '../../../dashboard/_components/kit';

/* ---------- filters ---------- */
export const FILTER_KEYS = ['q', 'benchmark', 'os_family', 'criticality', 'department', 'environment', 'exclude_retired',
  'method', 'band', 'scan_age', 'severity', 'section', 'status', 'changed_days'] as const;

export function useCisFilters() {
  const f = useUrlFilters('pf');
  const value = useMemo(() => Object.fromEntries(FILTER_KEYS.filter((k) => f.filters[k]).map((k) => [k, f.filters[k]])) as FilterValue, [f.filters]);
  return { value, params: toParams(value), setAll: (v: FilterValue) => f.replaceAll(v), set: f.set };
}

export function toParams(v: FilterValue): Record<string, string> {
  const p: Record<string, string> = {};
  for (const k of FILTER_KEYS) if (v[k]) p[k] = k === 'exclude_retired' ? 'true' : v[k];
  return p;
}

/* ---------- data ---------- */
export function useDash<T = any>(path: string, params: Record<string, unknown>, enabled = true) {
  return useQuery<T>({
    queryKey: ['cis-dash', path, params], enabled, staleTime: 60_000, placeholderData: keepPreviousData,
    queryFn: async () => (await compliancePluginsApi.cisDash(path, params)).data,
  });
}
export function useAssetCis<T = any>(assetId: number, path: string, params: Record<string, unknown> = {}, enabled = true) {
  return useQuery<T>({
    queryKey: ['cis-asset', assetId, path, params], enabled, staleTime: 30_000, placeholderData: keepPreviousData,
    queryFn: async () => (await compliancePluginsApi.cisAsset(assetId, path, params)).data,
  });
}
export const countAssets = async (v: FilterValue) =>
  (await compliancePluginsApi.cisDash('summary', { ...toParams(v), count_only: true })).data.assets as number;

/* ---------- tones ---------- */
export const GOOD: Tone = { label: 'Strong', c: '#047857', ink: '#047857', bg: '#E7F5EE' };
export const MID: Tone = { label: 'Moderate', c: '#D97706', ink: '#92400E', bg: '#FEF4E4' };
export const BAD: Tone = { label: 'Weak', c: '#B91C1C', ink: '#991B1B', bg: '#FDECEC' };
export const NONE: Tone = { label: 'Unmeasured', c: '#94A3B8', ink: '#475569', bg: '#F1F5F9' };
/** Score bands: green ≥ 85, amber 55-84, red < 55. */
export const bandTone = (s?: number | null): Tone => (s == null ? NONE : s >= 85 ? GOOD : s >= 55 ? MID : BAD);
export const STATUS: Record<string, Tone> = {
  passed: { label: 'Passed', c: '#047857', ink: '#047857', bg: '#E7F5EE' },
  failed: { label: 'Failed', c: '#991B1B', ink: '#991B1B', bg: '#FDECEC' },
  error: { label: 'Error', c: '#94A3B8', ink: '#475569', bg: '#F1F5F9' },
  skipped: { label: 'N/A', c: '#CBD5E1', ink: '#475569', bg: '#F8FAFC' },
  manual: { label: 'Manual pending', c: '#6D28D9', ink: '#5B21B6', bg: '#F1EBFE' },
  pending: { label: 'Pending', c: '#CBD5E1', ink: '#475569', bg: '#F8FAFC' },
  running: { label: 'Running', c: '#CBD5E1', ink: '#475569', bg: '#F8FAFC' },
};
export const METHOD: Record<string, Tone> = {
  agent: { label: 'Agent', c: T.base, ink: T.strong, bg: '#E6F0F7' },
  agentless: { label: 'Agentless', c: '#64748B', ink: '#334155', bg: '#F1F5F9' },
  manual: { label: 'Attestation', c: '#7C3AED', ink: '#5B21B6', bg: '#F1EBFE' },
};
export const sevTone = (s?: string | null): Tone => SEV[(s || 'info') as keyof typeof SEV] ?? SEV.info;
export const CRIT_ORDER = ['critical', 'high', 'medium', 'low', 'unset'];
export const critTone = (c?: string | null): Tone => (c && c in SEV ? SEV[c as keyof typeof SEV] : { ...SEV.info, label: 'Not set' });
export const cap = (s?: string | null) => (s ? s.charAt(0).toUpperCase() + s.slice(1) : '—');

/* ---------- formatting ---------- */
export const pct = (n?: number | null) => (n == null ? '—' : `${n.toFixed(1)}%`);
export const utcDate = (s?: string | null) => (s ? new Date(/(Z|[+-]\d\d:?\d\d)$/i.test(s) ? s : `${s}Z`) : null);
export const ageDays = (s?: string | null) => { const d = utcDate(s); return d ? Math.floor((Date.now() - d.getTime()) / 86_400_000) : null; };
export function when(s?: string | null, withTime = false) {
  const d = utcDate(s);
  if (!d) return '—';
  const days = ageDays(s) ?? 0;
  const t = d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
  if (days === 0 && new Date().getDate() === d.getDate()) return withTime ? `today ${t}` : 'today';
  const date = d.toLocaleDateString(undefined, { day: 'numeric', month: 'short' });
  return withTime ? `${date} ${t}` : date;
}
export const dur = (s?: number | null) => (s == null ? '—' : s < 60 ? `${s} s` : s < 3600 ? `${Math.floor(s / 60)} m ${s % 60} s` : `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} m`);
export const benchShort = (b?: string | null) => (b || '—').replace(/^CIS[_ ]/i, '').replace(/[_ ]Benchmark/i, '').replace(/_/g, ' ')
  .replace(/^Microsoft /, '').replace(/^Red Hat Enterprise Linux/, 'RHEL');
export const sectionLabel = (s?: string | null) => (!s || s === '-' ? 'No CIS number' : `Section ${s}`);
export const TRIGGER: Record<string, string> = {
  scan_all: 'Scan', manual: 'Rescan / answer', agent: 'Agent scan', soc2_automation: 'Automation',
};

/* ---------- one shared tooltip: any element with data-tip, on hover and on keyboard focus ---------- */
export function TipLayer() {
  const [tip, setTip] = useState<{ text: string; x: number; y: number } | null>(null);
  useEffect(() => {
    const show = (e: Event) => {
      const el = (e.target as HTMLElement | null)?.closest?.('[data-tip]') as HTMLElement | null;
      if (!el) return;
      const r = el.getBoundingClientRect();
      setTip({ text: el.dataset.tip || '', x: r.left + r.width / 2, y: r.top });
    };
    const hide = (e: Event) => { if ((e.target as HTMLElement | null)?.closest?.('[data-tip]')) setTip(null); };
    document.addEventListener('mouseover', show); document.addEventListener('focusin', show);
    document.addEventListener('mouseout', hide); document.addEventListener('focusout', hide);
    const off = () => setTip(null);
    window.addEventListener('scroll', off, true);
    return () => {
      window.removeEventListener('scroll', off, true);
      document.removeEventListener('mouseover', show); document.removeEventListener('focusin', show);
      document.removeEventListener('mouseout', hide); document.removeEventListener('focusout', hide);
    };
  }, []);
  if (!tip?.text) return null;
  return (
    <div role="tooltip" className="pointer-events-none fixed z-[1100] max-w-[280px] -translate-x-1/2 -translate-y-full whitespace-pre-line rounded-[8px] bg-[#0F172A] px-2.5 py-1.5 text-[11.5px] leading-[1.45] text-white shadow-lg"
      style={{ left: tip.x, top: tip.y - 6 }}>{tip.text}</div>
  );
}

/** Quiet section label between card rows: "POSTURE  How hardened the estate is now…" */
export const SectionLabel = ({ title, sub }: { title: string; sub?: ReactNode }) => (
  <div className="mt-2 flex items-center gap-3">
    <span className="text-[10.5px] font-bold uppercase tracking-[.08em] text-[#475569]">{title}</span>
    {sub && <span className="text-[11.5px] text-[#94A3B8]">{sub}</span>}
    <span className="h-px flex-1 bg-[#E2E5EC]" />
  </div>
);

/** Footer naming where a card's numbers come from. */
export const Source = ({ children }: { children: ReactNode }) => (
  <p className="m-0 mt-3 border-t border-[#EEF1F5] pt-2 text-[10.5px] text-[#94A3B8]">Source: {children}</p>
);

export type FilterGroupsInput = { summary?: any; benchmarks?: { benchmark: string; assets: number }[] };

/** The drawer's groups, with counts and fill notes from the summary payload. */
export function filterGroups({ summary, benchmarks }: FilterGroupsInput): FilterGroup[] {
  const groups = (summary?.groups ?? []) as { dim: string; key: string; assets: number }[];
  const opts = (dim: string, order?: string[]) => groups.filter((g) => g.dim === dim)
    .sort((a, b) => (order ? order.indexOf(a.key) - order.indexOf(b.key) : b.assets - a.assets))
    .map((g) => ({ value: g.key, label: dim === 'criticality' ? cap(g.key === 'unset' ? 'not set' : g.key) : g.key, count: g.assets }));
  const total = summary?.totals?.assets || 0;
  const fill = (n?: number) => (total && (n ?? 0) / total < 0.5 ? `filled on ${Math.round(((n ?? 0) / total) * 100)}% of assets` : undefined);
  return [
    { title: 'Search', fields: [{ key: 'q', label: 'Asset, host name or IP', kind: 'text', placeholder: 'e.g. srv-app or 10.0.4' }] },
    { title: 'What is checked', fields: [
      { key: 'benchmark', label: 'Benchmark', kind: 'multi', options: (benchmarks ?? []).map((b) => ({ value: b.benchmark, label: benchShort(b.benchmark), count: b.assets })) },
      { key: 'os_family', label: 'OS family', kind: 'multi', options: opts('os_family') },
      { key: 'section', label: 'Benchmark section', kind: 'text', placeholder: 'section numbers, e.g. 1,18', note: 'rule-level: narrows rules, heatmap and drift' },
    ] },
    { title: 'Business context', fields: [
      { key: 'criticality', label: 'Criticality', kind: 'multi', options: opts('criticality', CRIT_ORDER) },
      { key: 'department', label: 'Department', kind: 'multi', options: opts('department'), note: fill(summary?.totals?.has_department) },
      { key: 'environment', label: 'Environment', kind: 'multi', options: opts('environment'), note: fill(summary?.totals?.has_environment) },
      { key: 'exclude_retired', label: 'Exclude retired / decommissioned assets', kind: 'toggle' },
    ] },
    { title: 'Results', fields: [
      { key: 'status', label: 'Result status', kind: 'multi', options: ['passed', 'failed', 'error', 'skipped'].map((s) => ({ value: s, label: STATUS[s].label })) },
      { key: 'severity', label: 'Severity', kind: 'multi', options: ['critical', 'high', 'medium', 'low'].map((s) => ({ value: s, label: cap(s) })) },
      { key: 'band', label: 'Asset score band', kind: 'multi', options: [
        { value: 'strong', label: 'Strong ≥ 85' }, { value: 'moderate', label: 'Moderate 55–84' }, { value: 'weak', label: 'Weak < 55' }, { value: 'unscored', label: 'Unmeasured' }] },
      { key: 'changed_days', label: 'Result changed within', kind: 'single', options: [
        { value: '1', label: '1 day' }, { value: '7', label: '7 days' }, { value: '30', label: '30 days' }] },
    ] },
    { title: 'Scanning', fields: [
      { key: 'method', label: 'Last scan method', kind: 'multi', options: [
        { value: 'agent', label: 'Agent', count: summary?.totals?.m_agent }, { value: 'agentless', label: 'Agentless', count: summary?.totals?.m_agentless },
        { value: 'manual', label: 'Attestation', count: summary?.totals?.m_manual }] },
      { key: 'scan_age', label: 'Last scan', kind: 'single', options: [
        { value: '7', label: '< 7 days' }, { value: '30', label: '< 30 days' }, { value: '90', label: '< 90 days' },
        { value: 'stale30', label: '> 30 days ago' }, { value: 'stale90', label: '> 90 days ago' }, { value: 'never', label: 'Never scanned' }] },
    ] },
  ];
}
