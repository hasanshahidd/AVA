/**
 * scannerFindings — the findings behind the Scanner Integration Dashboard (/integrations), on that
 * dashboard's own basis: every scanner-sourced finding row of the tenant (source nessus / nexpose,
 * raw rows, NOT de-duplicated). GET /integrations/analytics/findings applies the same filters as
 * /integrations/analytics/overview, so a tile, its drawer and the on-page register agree.
 *
 * This is deliberately not the `findings` entity: that one counts distinct findings on the
 * Performance-dashboard basis and would disagree with these tiles.
 *
 * Filter keys: severity (list) · state (open | closed | overdue: open = open, under review or in
 * remediation; closed = everything else; overdue = open and past its due date) · connection (id).
 */
import apiClient from '@/lib/api';
import { dec, type Filters } from '../filters';
import { cap, day, Muted, Sev, SEV_OPTIONS, Two, words } from './_cShared';
import { registerUrl } from './describe';
import type { EntityDef, Facet } from './types';

export type ScannerFindingRow = {
  id: number; vuln_id: string | null; title: string; severity: string | null; status: string | null; cve_id: string | null;
  affected_host: string | null; source: string | null; connection_id: number | null; due_date: string | null; discovered_at: string | null;
};
export const SCANNER_STATES = [
  { value: 'open', label: 'Open' }, { value: 'closed', label: 'Closed' }, { value: 'overdue', label: 'Overdue (open, past due date)' },
];
const FACETS: Facet[] = [
  { key: 'severity', label: 'Severity', type: 'enum', options: SEV_OPTIONS },
  { key: 'state', label: 'State', type: 'enum', options: SCANNER_STATES },
  { key: 'connection', label: 'Scanner connection', type: 'text' },
];
const params = (f: Filters, q?: string) => ({
  // the endpoint takes ONE state and an include-list of severities; exclusions are not expressible there
  severity: dec.include(f.severity ?? '').join(',') || undefined,
  state: dec.include(f.state ?? '')[0] || undefined,
  connection_id: Number(f.connection) || undefined,
  search: q || undefined,
});
/** Total for a filter set: the number a tile shows (same call the drawer makes, limit 0). */
export const scannerFindingsTotal = async (f: Filters): Promise<number> =>
  (await apiClient.get('/integrations/analytics/findings', { params: { ...params(f), limit: 0 } })).data?.total ?? 0;

const scannerFindings: EntityDef<ScannerFindingRow> = {
  key: 'scannerFindings', label: 'scanner finding', plural: 'scanner findings', implemented: true,
  registerPath: '/integrations',
  toRegisterUrl: (f, o) => `${registerUrl('/integrations', f, o)}#scanner-findings`,
  fetch: async (f, o) => {
    const r = await apiClient.get('/integrations/analytics/findings', { params: { ...params(f, o.q), skip: o.skip, limit: o.limit } });
    return { rows: (r.data?.rows ?? []) as ScannerFindingRow[], total: r.data?.total ?? 0 };
  },
  rowKey: (r) => r.id,
  rowHref: (r) => `/vulnerabilities/${r.id}`,
  facets: FACETS,
  groupBys: [],
  searchFields: [{ key: 'all', label: 'Title, CVE, host, finding ID' }],
  title: (f) => ['Scanner findings', f.state && words(f.state, (x) => SCANNER_STATES.find((s) => s.value === x)?.label ?? cap(x)), f.severity && `Severity: ${words(f.severity)}`,
    f.connection && `Connection #${f.connection}`].filter(Boolean).join(' · '),
  columns: [
    { key: 'title', label: 'Scanner finding', text: (r) => r.title, render: (r, { q }) => <Two a={r.title} b={[r.affected_host, r.vuln_id, r.source].filter(Boolean).join(' · ')} q={q} /> },
    { key: 'severity', label: 'Severity', width: 78, text: (r) => cap(r.severity), render: (r) => <Sev s={r.severity} /> },
    { key: 'status', label: 'Status', width: 104, text: (r) => r.status ?? '', render: (r) => <Muted>{cap(r.status)}</Muted> },
    { key: 'cve', label: 'CVE', width: 128, text: (r) => r.cve_id ?? '', render: (r) => (r.cve_id ? <span className="whitespace-nowrap font-mono text-[11px] text-[#334155]">{r.cve_id}</span> : <span className="text-[#94A3B8]">—</span>) },
    { key: 'due', label: 'Due', width: 84, align: 'right', text: (r) => day(r.due_date), render: (r) => <Muted>{day(r.due_date)}</Muted> },
  ],
};
export default scannerFindings;
