/**
 * scoreGaps — the records behind the inventory score: per scored section, the assets that fail it and the
 * reason per asset. Rows come from GET /assets/inventory-overview `gaps` (backend build_gaps, the same
 * asset list the section metrics count), one row per (section, asset).
 *
 * Filter keys: section (hygiene · criticality · vulnerability · vuln_health · cis · scan · lifecycle · all) ·
 * reason (one of the failed checks) · asset (asset id).
 */
import apiClient from '@/lib/api';
import { cached, localEntity } from '../localEntity';
import { Mark } from '../mark';
import type { Facet } from './types';

export type GapRow = { key: string; section: string; id: number; name: string; reasons: string[] };

export const SCORE_SECTIONS = [
  { value: 'all', label: 'Inventory score (any section)' }, { value: 'hygiene', label: 'Inventory Hygiene' },
  { value: 'criticality', label: 'Criticality Coverage' }, { value: 'vulnerability', label: 'Vulnerability Exposure' },
  { value: 'vuln_health', label: 'Remediation Health' }, { value: 'cis', label: 'CIS Benchmark' },
  { value: 'scan', label: 'Scan & Monitoring' }, { value: 'lifecycle', label: 'Lifecycle & Exposure' },
];
const sectionLabel = (k: string) => SCORE_SECTIONS.find((s) => s.value === k)?.label ?? k;

/** the inventory-overview payload, shared with the cards that show the score (one request) */
export const loadInventoryOverview = cached(async () => (await apiClient.get('/assets/inventory-overview')).data as {
  gaps?: Record<string, { id: number; name: string; reasons: string[] }[]>;
  attention_ids?: Record<string, number[]>;
});

const loadGaps = async (): Promise<GapRow[]> => {
  const g = (await loadInventoryOverview()).gaps ?? {};
  return Object.entries(g).flatMap(([section, rows]) => rows.map((r) => ({ key: `${section}:${r.id}`, section, ...r })));
};

const FACETS: Facet[] = [
  { key: 'section', label: 'Score section', type: 'enum', options: SCORE_SECTIONS },
  { key: 'reason', label: 'Reason', type: 'enum' },
  { key: 'asset', label: 'Asset', type: 'enum', pick: false },
];

export default localEntity<GapRow>({
  key: 'scoreGaps', label: 'asset behind the score', plural: 'assets behind the score', registerPath: '/assets',
  registerExtra: { tab: 'overview' },
  load: loadGaps,
  facets: FACETS,
  get: {
    fields: ['name', 'reasons'],
    text: (r, f) => (f === 'reasons' ? r.reasons.join(' ') : r.name),
    value: (r, k) => (k === 'section' ? r.section : k === 'reason' ? r.reasons : k === 'asset' ? String(r.id) : undefined),
  },
  rowKey: (r) => r.key,
  rowHref: (r) => `/assets/${r.id}`,
  defaultSort: '-reasons',
  sorts: { name: (a, b) => a.name.localeCompare(b.name), reasons: (a, b) => a.reasons.length - b.reasons.length },
  groupBys: [{ key: 'reason', label: 'Reason' }, { key: 'section', label: 'Score section' }],
  groupLabel: (key, by) => (by === 'section' ? sectionLabel(key) : key),
  searchFields: [{ key: 'name', label: 'Asset' }, { key: 'reasons', label: 'Reason' }],
  title: (f) => [f.section ? `${sectionLabel(f.section)}: the assets pulling it down` : 'Assets behind the inventory score', f.reason && `Reason: ${f.reason}`].filter(Boolean).join(' · '),
  columns: [
    { key: 'name', label: 'Asset', sort: 'name', text: (r) => r.name, render: (r, { q }) => <span className="font-medium text-[#0F172A]"><Mark text={r.name} q={q} /></span> },
    { key: 'reasons', label: 'Why it counts against the score', sort: 'reasons', text: (r) => r.reasons.join('; '),
      render: (r) => <span className="flex flex-wrap gap-1">{r.reasons.map((x) => <span key={x} className="rounded-full bg-[#FBEAEA] px-2 py-[1px] text-[11px] text-[#7F1D1D]">{x}</span>)}</span> },
  ],
});
