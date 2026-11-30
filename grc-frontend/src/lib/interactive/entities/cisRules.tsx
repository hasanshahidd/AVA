/**
 * cisRules — the rule library (enabled, approved CIS rules), searched SERVER-side through
 * GET /compliance-plugins/rule-search because the library holds 20,000+ rules.
 *
 * Filter keys: severity (list) · level (list) · runner_type (list) · benchmark (list of exact names) ·
 * automated (bool: has an automated check / manual assessment) · category (list: library-tree family) · q / match (register URL only).
 * Totals and group counts come from the same query, so a count always equals the rows behind it.
 */
import apiClient from '@/lib/api';
import { dec, type Filters } from '../filters';
import { Mark } from '../mark';
import { SEV, sevOf } from '../tokens';
import { registerUrl } from './describe';
import type { EntityDef, Facet, FetchOpts, GroupCount } from './types';

export type CisRuleRow = {
  id: number; rule_id: string; title: string; benchmark: string; severity: string | null; level: string | null;
  runner_type: string | null; section_path: string | null; assessment_status: string | null;
};

const SEVS = ['critical', 'high', 'medium', 'low', 'info'];
/** The library tree's family folders (server whitelist: rule_search.CATEGORIES). */
export const CATEGORIES = [['windows', 'Windows'], ['linux', 'Linux'], ['macos', 'macOS'], ['cisco', 'Cisco'], ['cloud', 'Cloud Accounts'], ['container', 'Containers'], ['db', 'Databases'], ['network', 'Network'], ['app', 'Applications'], ['unix', 'Unix / Mainframe'], ['hypervisor', 'Hypervisors'], ['endpoint', 'Endpoints'], ['other', 'Other / unclassified']].map(([value, label]) => ({ value, label }));
const FACETS: Facet[] = [
  { key: 'severity', label: 'Severity', type: 'enum', options: SEVS.map((s) => ({ value: s, label: SEV[sevOf(s)].label, color: SEV[sevOf(s)].c })) },
  { key: 'automated', label: 'Check type', type: 'bool', trueLabel: 'Automated check', falseLabel: 'Manual assessment' },
  { key: 'level', label: 'CIS level', type: 'enum' },
  { key: 'runner_type', label: 'Runs on', type: 'enum' },
  { key: 'benchmark', label: 'Benchmark (exact name)', type: 'text' },
  { key: 'category', label: 'Library category', type: 'enum', options: CATEGORIES },
];
export const prettyBenchmark = (b?: string | null) => String(b ?? '').replace(/^CIS_/, '').replace(/_Benchmark/, '').replace(/_/g, ' ');
const nice = (s: string) => (s ? s.replace(/_/g, ' ') : 'Not set');

/** No-'!' list for the server (it has no exclude): only included values are sent. */
const inc = (v?: string) => dec.include(v).join(',') || undefined;
export function ruleParams(f: Filters, o: Partial<FetchOpts> = {}): Record<string, unknown> {
  const auto = dec.bool(f.automated);
  return {
    q: o.q || f.q || undefined, search_in: o.matchOn?.length ? o.matchOn.join(',') : f.match || undefined,   // a page search (?pf.q) rides in the filters
    severity: inc(f.severity), level: inc(f.level), runner_type: inc(f.runner_type), benchmark: f.benchmark || undefined, category: inc(f.category),
    automated: auto == null ? undefined : auto, sort: o.sort || undefined, skip: o.skip, limit: o.limit,
  };
}
export async function searchRules(f: Filters, o: Partial<FetchOpts>, groupBy?: string): Promise<{ rows: CisRuleRow[]; total: number; groups?: GroupCount[] }> {
  const r = await apiClient.get('/compliance-plugins/rule-search', { params: { ...ruleParams(f, o), group_by: groupBy } });
  const groups = (r.data.groups as { key: string; count: number }[] | undefined)?.map((g) => ({
    key: g.key, count: g.count,
    label: groupBy === 'benchmark' ? prettyBenchmark(g.key) : groupBy === 'severity' ? SEV[sevOf(g.key)].label : nice(g.key),
  }));
  return { rows: r.data.rows ?? [], total: r.data.total ?? 0, groups };
}

const cisRules: EntityDef<CisRuleRow> = {
  key: 'cisRules', label: 'CIS rule', plural: 'CIS rules', implemented: true,
  registerPath: '/compliance-plugins/library',
  toRegisterUrl: (f, o) => registerUrl('/compliance-plugins/library', f, o),
  fetch: async (f, o) => { const r = await searchRules(f, { ...o, limit: Math.min(o.limit, 200) }); return { rows: r.rows, total: r.total }; },
  // groups without a key (no level, no severity) cannot be selected by a filter, so they are not offered as drills
  groups: async (f, by, o) => ((await searchRules(f, { ...o, limit: 1 }, by)).groups ?? []).filter((g) => g.key !== ''),
  rowKey: (r) => r.id,
  rowHref: (r) => `/compliance-plugins/${r.id}`,
  defaultSort: 'benchmark',
  facets: FACETS,
  groupBys: [{ key: 'severity', label: 'Severity' }, { key: 'benchmark', label: 'Benchmark' }, { key: 'level', label: 'CIS level' }, { key: 'runner_type', label: 'Runs on' }],
  searchFields: [{ key: 'rule_id', label: 'Rule ID' }, { key: 'title', label: 'Title' }, { key: 'benchmark', label: 'Benchmark' }, { key: 'section_path', label: 'Section' }, { key: 'description', label: 'Description' }],
  title: (f) => {
    const parts = [
      dec.include(f.severity).map((s) => SEV[sevOf(s)].label).join(' + '),
      f.automated ? (dec.bool(f.automated) ? 'automated' : 'manual') : '',
    ].filter(Boolean);
    const tail = [f.level && `level ${f.level}`, f.runner_type && `runs on ${nice(f.runner_type)}`, f.benchmark && prettyBenchmark(f.benchmark), f.category && dec.include(f.category).map((c) => CATEGORIES.find((x) => x.value === c)?.label ?? c).join(' + ')].filter(Boolean);
    return [`${parts.join(' ')} CIS rules`.trim().replace(/^./, (c) => c.toUpperCase()), ...tail].join(' · ');
  },
  columns: [
    { key: 'rule_id', label: 'Rule', width: 86, sort: 'rule_id', text: (r) => r.rule_id, render: (r, { q }) => <span className="font-mono text-[11.5px] text-[#334155]"><Mark text={r.rule_id} q={q} /></span> },
    {
      key: 'title', label: 'Title', sort: 'title', text: (r) => r.title,
      render: (r, { q }) => <span className="block truncate font-medium text-[#0F172A]" title={r.title}><Mark text={r.title} q={q} /></span>,
    },
    { key: 'benchmark', label: 'Benchmark', width: 170, sort: 'benchmark', text: (r) => r.benchmark, render: (r, { q }) => <span className="block truncate text-[11px] text-[#64748B]" title={r.benchmark}><Mark text={prettyBenchmark(r.benchmark)} q={q} /></span> },
    { key: 'severity', label: 'Severity', width: 78, sort: 'severity', text: (r) => r.severity ?? '', render: (r) => (r.severity ? <span className="font-semibold capitalize" style={{ color: SEV[sevOf(r.severity)].ink }}>{r.severity}</span> : <span className="text-[#94A3B8]">—</span>) },
    { key: 'level', label: 'Level', width: 56, sort: 'level', text: (r) => r.level ?? '', render: (r) => <span className="text-[#334155]">{r.level || '—'}</span> },
    { key: 'runner_type', label: 'Check', width: 96, sort: 'runner_type', text: (r) => r.runner_type ?? '', render: (r) => <span className="text-[#334155]">{r.runner_type === 'manual' ? 'Manual' : nice(r.runner_type ?? '')}</span> },
  ],
};
export default cisRules;
