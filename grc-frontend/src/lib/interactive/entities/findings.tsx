/**
 * findings — vulnerability findings on the DASHBOARD basis (one row per distinct finding, real
 * findings only, inventory only). Totals equal the Performance tiles: both go through
 * backend/grc/modules/vuln_management/finding_basis.py.
 *
 * Filter keys: severity (list) · age (days range) · assessment (list) · internet_facing · has_cve ·
 * has_exploit · kev (bools) · epss (range, min only) · state (open|closed|all) · status · asset (id list,
 * 'none') · source (list) · department (id list, 'none') · cve (exact id list, 'none') · first / resolved
 * (date or 'from..to': first detected / resolved in that window) · overdue · exception · ai_pentest (bools) ·
 * priority (contextual-priority tier list) · family (';'-separated finding types) ·
 * raw=1 (count stored rows, not distinct findings) · q / match (search text / fields, register URL only).
 */
import { findingsParams, findingsSummary, listFindings, type FindingRow } from '../api';
import { dec, type Filters } from '../filters';
import { Mark } from '../mark';
import { nameOf } from '../names';
import { SEV, SEV_ORDER, sevOf, utc } from '../tokens';
import { registerUrl, valueLabel } from './describe';
import type { EntityDef, Facet } from './types';

/** Age buckets = the Finding age tile columns. The first is open-ended (future-dated rows count as 0–7). */
export const AGE_OPTIONS = [
  { value: '..7', label: '0–7 days' }, { value: '8..30', label: '8–30 days' },
  { value: '31..90', label: '31–90 days' }, { value: '91..', label: '90+ days' },
];
/** Assessment type of a scan source. MIRRORS finding_basis.assessment_of (backend) — change both together. */
export const ASSESSMENT_OPTIONS = [
  { value: 'vulnerability_scan', label: 'Vulnerability scan' },
  { value: 'web_application_scan', label: 'Web application scan' },
  { value: 'penetration_test', label: 'Penetration test' },
];
export const assessmentOf = (source?: string | null): string => {
  const s = (source || 'manual').toLowerCase();
  return s.includes('pentestgpt') ? 'penetration_test' : s.includes('zap') ? 'web_application_scan' : 'vulnerability_scan';
};

/** Reachability buckets of the attack-path engine. MIRRORS choke_points.REACH_BUCKETS (backend). */
export const REACH_OPTIONS = [
  { value: 'reachable', label: 'Confirmed reachable' }, { value: 'undeterminable', label: 'Can\u2019t tell yet' },
  { value: 'severed', label: 'Blocked / severed' }, { value: 'not_calculated', label: 'Path not calculated' },
];
/** EPSS bands. MIRRORS finding_basis.EPSS_BANDS (backend), the cut-offs of the threat-intel card. */
export const EPSS_BAND_OPTIONS = [
  { value: 'very_high', label: 'EPSS very high (\u2265 0.50)' }, { value: 'high', label: 'EPSS high (0.10\u20130.50)' },
  { value: 'moderate', label: 'EPSS moderate (0.01\u20130.10)' }, { value: 'low', label: 'EPSS low (< 0.01)' },
  { value: 'negligible', label: 'EPSS negligible (0)' }, { value: 'unscored', label: 'EPSS not yet scored' },
];

const FACETS: Facet[] = [
  { key: 'severity', label: 'Severity', type: 'enum', options: SEV_ORDER.map((s) => ({ value: s, label: SEV[s].label, color: SEV[s].c })) },
  { key: 'age', label: 'Age', type: 'range', unit: 'days', options: AGE_OPTIONS },
  { key: 'assessment', label: 'Assessment', type: 'enum', options: ASSESSMENT_OPTIONS },
  { key: 'internet_facing', label: 'Internet-facing asset', type: 'bool', trueLabel: 'On internet-facing assets', falseLabel: 'Not on internet-facing assets' },
  { key: 'has_cve', label: 'Carries a CVE', type: 'bool', trueLabel: 'Carries a CVE', falseLabel: 'No CVE' },
  { key: 'has_exploit', label: 'Public exploit', type: 'bool', trueLabel: 'Public exploit', falseLabel: 'No public exploit' },
  { key: 'kev', label: 'CISA KEV', type: 'bool', trueLabel: 'CISA KEV', falseLabel: 'Not in CISA KEV' },
  { key: 'epss', label: 'EPSS', type: 'range', options: [{ value: '0.1..', label: 'EPSS ≥ 10%' }, { value: '0.5..', label: 'EPSS ≥ 50%' }] },
  { key: 'state', label: 'State', type: 'enum', options: [{ value: 'open', label: 'Open' }, { value: 'closed', label: 'Closed' }, { value: 'all', label: 'Open + closed' }] },
  { key: 'asset', label: 'Asset', type: 'text' },
  { key: 'source', label: 'Source', type: 'text' },
  { key: 'first', label: 'First detected', type: 'date' },
  { key: 'resolved', label: 'Resolved', type: 'date' },
  { key: 'overdue', label: 'Overdue', type: 'bool', trueLabel: 'Past due date', falseLabel: 'Not overdue' },
  { key: 'exception', label: 'Exception', type: 'bool', trueLabel: 'Has an exception', falseLabel: 'No exception' },
  { key: 'department', label: 'Department', type: 'text' },
  { key: 'cve', label: 'CVE', type: 'text' },
  { key: 'ai_pentest', label: 'AI pentest', type: 'bool', trueLabel: 'Raised by AI pentest', falseLabel: 'Not from AI pentest' },
  { key: 'priority', label: 'Contextual priority', type: 'enum', options: ['critical', 'high', 'medium', 'low', 'unscored'].map((v) => ({ value: v, label: v[0].toUpperCase() + v.slice(1) })) },
  { key: 'family', label: 'Finding type', type: 'text', sep: ';' },   // ';'-separated plugin families ('uncategorized' = none)
  { key: 'status', label: 'Status', type: 'text', single: true },
  { key: 'analysable', label: 'Analysable', type: 'bool', trueLabel: 'Real vulnerability (CVE, CWE or CVSS vector)', falseLabel: 'Informational (nothing to analyse)' },
  { key: 'scope', label: 'CTEM scope', type: 'text', pick: false },      // scope id: findings on that scope's assets
  { key: 'ids', label: 'Selected findings', type: 'text', pick: false }, // csv of finding ids (a counter that names its findings)
  { key: 'first_scan', label: 'First seen by scan run', type: 'text', pick: false },   // scan job id
  { key: 'last_scan', label: 'Last seen by scan run', type: 'text', pick: false },     // scan job id
  { key: 'report', label: 'Imported from report', type: 'text', pick: false },         // uploaded report id
  { key: 'reach', label: 'Reachability', type: 'enum', options: REACH_OPTIONS },
  { key: 'assignee', label: 'Assignee', type: 'text' },                   // user id list, 'none' = unassigned
  { key: 'mitigated', label: 'Mitigation', type: 'bool', trueLabel: 'With mitigations', falseLabel: 'Without mitigations' },
  { key: 'has_patch', label: 'Vendor patch', type: 'bool', trueLabel: 'Vendor patch on file', falseLabel: 'No vendor patch on file' },
  { key: 'epss_band', label: 'EPSS band', type: 'enum', options: EPSS_BAND_OPTIONS },
  { key: 'enriched', label: 'Threat-intel enrichment', type: 'bool', trueLabel: 'Enriched (NVD, EPSS, KEV or exploit feed)', falseLabel: 'Not enriched yet' },
  { key: 'changed', label: 'Status changed', type: 'date' },               // a workflow status change in that window
];
const facet = (k: string) => FACETS.find((f) => f.key === k);

/** "Critical findings · 8–30 days old" */
function title(f: Filters): string {
  const inc = dec.include(f.severity).map((s) => SEV[sevOf(s)].label);
  const exc = dec.exclude(f.severity).map((s) => SEV[sevOf(s)].label);
  const head = inc.length ? `${inc.join(' + ')} findings` : f.state === 'closed' ? 'Closed findings' : f.state === 'all' ? 'All findings' : 'Open findings';
  const parts: string[] = [];
  if (exc.length) parts.push(`not ${exc.join(', ')}`);
  if (f.age) parts.push(`${valueLabel(facet('age'), f.age)} old`);
  for (const k of ['internet_facing', 'has_cve', 'has_exploit', 'kev']) if (f[k]) parts.push(valueLabel(facet(k), f[k]));
  if (f.epss) parts.push(valueLabel(facet('epss'), f.epss));
  if (f.assessment) parts.push(valueLabel(facet('assessment'), f.assessment));
  if (f.source) parts.push(`source ${f.source}`);
  if (f.first) parts.push(`first detected ${valueLabel(facet('first'), f.first)}`);
  if (f.resolved) parts.push(`resolved ${valueLabel(facet('resolved'), f.resolved)}`);
  for (const k of ['overdue', 'exception', 'ai_pentest']) if (f[k]) parts.push(valueLabel(facet(k), f[k]).toLowerCase());
  if (f.cve) parts.push(f.cve === 'none' ? 'no CVE' : f.cve.toUpperCase());
  if (f.department) parts.push(f.department === 'none' ? 'no department' : `department ${nameOf('department', f.department)}`);
  if (f.asset) parts.push(f.asset === 'none' ? 'no linked asset' : f.asset === '!none' ? 'linked to an asset' : `on ${nameOf('asset', f.asset)}`);
  if (f.scope) parts.push(`CTEM scope ${nameOf('scope', f.scope)}`);
  if (f.ids) parts.push(`${f.ids.split(',').length} selected`);
  if (f.first_scan) parts.push(`first seen by scan run #${f.first_scan}`);
  if (f.last_scan) parts.push(`last seen by scan run #${f.last_scan}`);
  if (f.report) parts.push(`imported from ${nameOf('report', f.report)}`);
  if (f.reach) parts.push(valueLabel(facet('reach'), f.reach).toLowerCase());
  if (f.assignee) parts.push(f.assignee === 'none' ? 'unassigned' : `assigned to ${nameOf('assignee', f.assignee)}`);
  if (f.mitigated) parts.push(valueLabel(facet('mitigated'), f.mitigated).toLowerCase());
  if (f.epss_band) parts.push(valueLabel(facet('epss_band'), f.epss_band));
  if (f.enriched) parts.push(valueLabel(facet('enriched'), f.enriched).toLowerCase());
  if (f.changed) parts.push(`status changed ${valueLabel(facet('changed'), f.changed)}`);
  if (f.status) parts.push(f.status.replace(/_/g, ' '));
  if (f.priority) parts.push(`${valueLabel(facet('priority'), f.priority)} contextual priority`);
  if (f.family) parts.push(`type ${f.family.replace(/;/g, ', ')}`);
  if (inc.length && f.state === 'closed') parts.push('closed');
  if (f.q) parts.push(`matching “${f.q}”`);
  return [head, ...parts].join(' · ');
}

const ageDays = (r: FindingRow) => {
  const d = utc(r.discovered_at);
  return d ? Math.floor((Date.now() - d.getTime()) / 864e5) : null;
};
const SevPill = ({ s }: { s?: string | null }) => {
  const t = SEV[sevOf(s)];
  return <span className="inline-flex items-center gap-1.5 whitespace-nowrap rounded-full px-2 py-[1px] text-[11px] font-semibold" style={{ background: t.bg, color: t.ink }}><i aria-hidden className="inline-block h-[6px] w-[6px] rounded-full" style={{ background: t.c }} />{t.label}</span>;
};

const findings: EntityDef<FindingRow> = {
  key: 'findings', label: 'finding', plural: 'findings', implemented: true,
  registerPath: '/vulnerabilities',
  toRegisterUrl: (f, o) => registerUrl('/vulnerabilities', f, o, { pane: 'reg' }),
  fetch: listFindings,
  groups: async (f, by, o) => (await findingsSummary(f, by, o)).groups ?? [],
  rowKey: (r) => r.id,
  rowHref: (r) => `/vulnerabilities/${r.id}`,
  defaultSort: '-severity',
  title,
  facets: FACETS,
  groupBys: [
    { key: 'severity', label: 'Severity' }, { key: 'age', label: 'Age' }, { key: 'assessment', label: 'Assessment' },
    { key: 'asset', label: 'Asset' }, { key: 'source', label: 'Source' }, { key: 'status', label: 'Status' },
    { key: 'department', label: 'Department' }, { key: 'cve', label: 'CVE' },
    { key: 'priority', label: 'Contextual priority' }, { key: 'family', label: 'Finding type' },
    { key: 'assignee', label: 'Assignee' }, { key: 'mitigated', label: 'Mitigation' }, { key: 'epss_band', label: 'EPSS band' },
  ],
  searchFields: [
    { key: 'title', label: 'Title' }, { key: 'cve_id', label: 'CVE' }, { key: 'vuln_id', label: 'Finding ID' },
    { key: 'affected_host', label: 'Host' }, { key: 'asset', label: 'Asset name' },
  ],
  columns: [
    {
      key: 'title', label: 'Finding', sort: 'title', text: (r) => r.title,
      render: (r, { q }) => (
        <span className="block min-w-0">
          <span className="block truncate font-medium text-[#0F172A]" title={r.title}><Mark text={r.title} q={q} /></span>
          <span className="block truncate text-[10.5px] text-[#94A3B8]"><Mark text={r.vuln_id || `VULN-${r.id}`} q={q} /></span>
        </span>
      ),
    },
    { key: 'severity', label: 'Severity', width: 86, sort: 'severity', text: (r) => SEV[sevOf(r.severity)].label, render: (r) => <SevPill s={r.severity} /> },
    { key: 'cvss', label: 'CVSS', width: 46, align: 'right', sort: 'cvss', text: (r) => (r.cvss_score == null ? '' : String(r.cvss_score)), render: (r) => <span className="tabular-nums">{r.cvss_score ?? '—'}</span> },
    { key: 'cve', label: 'CVE', width: 118, sort: 'cve', text: (r) => r.cve_id ?? '', render: (r, { q }) => (r.cve_id ? <span className="font-mono text-[11px] text-[#334155]"><Mark text={r.cve_id} q={q} /></span> : <span className="text-[#94A3B8]">—</span>) },
    {
      key: 'asset', label: 'Asset', width: 104, text: (r) => (r.linked_assets ?? []).join('; '),
      render: (r, { q }) => {
        const a = r.linked_assets ?? [];
        return a.length ? <span className="block truncate" title={a.join(', ')}><Mark text={a[0]} q={q} />{a.length > 1 && <span className="text-[#94A3B8]"> +{a.length - 1}</span>}</span> : <span className="text-[#94A3B8]">—</span>;
      },
    },
    { key: 'age', label: 'Age', width: 44, align: 'right', sort: 'discovered_at', text: (r) => { const d = ageDays(r); return d == null ? '' : String(d); }, render: (r) => { const d = ageDays(r); return <span className="tabular-nums">{d == null ? '—' : `${d}d`}</span>; } },
    { key: 'status', label: 'Status', width: 70, sort: 'status', text: (r) => r.status ?? 'open', render: (r) => <span className="capitalize text-[#334155]">{(r.status ?? 'open').replace(/_/g, ' ')}</span> },
  ],
};
export default findings;
export { findingsParams };
