/**
 * Search definitions for lists that live inside pages and asset tabs (rule detail, ingest, AI usage,
 * asset attachments / controls / scans / lifecycle / trajectory). They sit here, not in the page files,
 * so the fixture page (/kit-demo-e) renders the very same definitions the product pages use.
 * Each `scope` says in words what its search box looks through; see cardSearch.tsx.
 */
import type { ListDef } from './cardSearch';

/* eslint-disable @typescript-eslint/no-explicit-any */

export const PLUGIN_MAPPINGS: ListDef<any> = {
  key: 'plugin-controls', scope: 'controls this rule is mapped to',
  fields: [{ key: 'framework_name', label: 'Framework', get: (m) => m.framework_name }, { key: 'control_code', label: 'Control', get: (m) => m.control_code }, { key: 'weight', label: 'Weight', get: (m) => m.weight ?? 1 }],
  facets: [{ key: 'framework', label: 'Framework', type: 'enum', get: (m) => m.framework_name }],
};
export const PLUGIN_RUNS: ListDef<any> = {
  key: 'plugin-runs', scope: 'runs of this rule',
  fields: [{ key: 'asset_name', label: 'Asset', get: (r) => r.asset_name }, { key: 'connection_name', label: 'Connection', get: (r) => r.connection_name }, { key: 'status', label: 'Status', get: (r) => r.status }, { key: 'summary', label: 'Summary', get: (r) => r.result_summary ?? r.summary }, { key: 'evidence_hash', label: 'Evidence hash', get: (r) => r.evidence_hash }],
  facets: [
    { key: 'status', label: 'Result', type: 'enum', get: (r) => r.status },
    { key: 'triggered', label: 'Triggered', type: 'enum', get: (r) => r.trigger_type ?? r.triggered_by },
    { key: 'asset', label: 'Asset', type: 'enum', get: (r) => r.asset_name },
  ],
};

export const INGEST_JOBS: ListDef<any> = {
  key: 'ingest-jobs', scope: 'CIS benchmark ingest jobs',
  fields: [{ key: 'original_filename', label: 'File', get: (j) => j.original_filename }, { key: 'benchmark', label: 'Benchmark', get: (j) => j.benchmark ?? j.benchmark_name }, { key: 'status', label: 'Status', get: (j) => j.status }, { key: 'error', label: 'Error', get: (j) => j.error ?? j.error_message }],
  facets: [{ key: 'status', label: 'Status', type: 'enum', get: (j) => j.status }],
};
export const REVIEW_QUEUE: ListDef<any> = {
  key: 'review-queue', scope: 'rules waiting for review',
  fields: [{ key: 'rule_id', label: 'Rule ID', get: (p) => p.rule_id }, { key: 'title', label: 'Title', get: (p) => p.title }, { key: 'benchmark', label: 'Benchmark', get: (p) => p.benchmark }],
  facets: [{ key: 'benchmark', label: 'Benchmark', type: 'enum', get: (p) => p.benchmark }, { key: 'severity', label: 'Severity', type: 'enum', get: (p) => p.severity }, { key: 'runner_type', label: 'Runs on', type: 'enum', get: (p) => p.runner_type }],
};

const RUN_FIELDS = [
  { key: 'feature', label: 'Feature', get: (r: any) => r.feature }, { key: 'status', label: 'Status', get: (r: any) => r.status },
  { key: 'model', label: 'Model', get: (r: any) => r.model }, { key: 'user', label: 'User', get: (r: any) => r.user_name ?? r.user_email },
];
const RUN_FACETS = [
  { key: 'feature', label: 'Feature', type: 'enum' as const, get: (r: any) => r.feature },
  { key: 'status', label: 'Status', type: 'enum' as const, get: (r: any) => r.status },
  { key: 'model', label: 'Model', type: 'enum' as const, get: (r: any) => r.model },
];
export const AI_RUNS: ListDef<any> = { key: 'ai-runs', scope: 'AI runs in this period', fields: RUN_FIELDS, facets: RUN_FACETS };
export const AI_RECENT: ListDef<any> = { key: 'ai-recent', scope: 'recent AI runs', fields: RUN_FIELDS, facets: RUN_FACETS };

/** The AI calls behind one mark of the token-usage page (a bar, a module, a feature, a person). */
export const AI_CALLS: ListDef<any> = {
  key: 'ai-calls', scope: 'AI calls behind this figure',
  fields: [
    { key: 'username', label: 'User', get: (e) => e.username ?? 'System' }, { key: 'module_key', label: 'Module', get: (e) => e.module_key }, { key: 'feature_key', label: 'Feature', get: (e) => e.feature_key },
    { key: 'model', label: 'Model', get: (e) => e.model }, { key: 'status', label: 'Status', get: (e) => e.status }, { key: 'endpoint', label: 'Endpoint', get: (e) => e.endpoint },
    { key: 'total_tokens', label: 'Tokens', get: (e) => e.total_tokens ?? 0 }, { key: 'occurred_at', label: 'When', get: (e) => e.occurred_at },
  ],
  facets: [
    { key: 'module', label: 'Module', type: 'enum', get: (e) => e.module_key }, { key: 'feature', label: 'Feature', type: 'enum', get: (e) => e.feature_key },
    { key: 'user', label: 'User', type: 'enum', get: (e) => e.username ?? 'System' }, { key: 'model', label: 'Model', type: 'enum', get: (e) => e.model },
    { key: 'status', label: 'Status', type: 'enum', get: (e) => e.status },
  ],
};

export const ATTACHMENTS: ListDef<any> = {
  key: 'attachments', scope: 'evidence attached to this asset',
  fields: [{ key: 'name', label: 'Name', get: (e) => e.name }, { key: 'relationship_type', label: 'Relationship', get: (e) => e.relationship_type }],
  facets: [{ key: 'relationship_type', label: 'Relationship', type: 'enum', get: (e) => e.relationship_type }],
};

export const MAPPED_CONTROLS: ListDef<any> = {
  key: 'controls', scope: 'controls mapped to this asset',
  fields: [{ key: 'code', label: 'Control code', get: (c) => c.code }, { key: 'name', label: 'Control', get: (c) => c.name }, { key: 'category', label: 'Category', get: (c) => c.category }],
  facets: [
    { key: 'kind', label: 'Control library', type: 'enum', options: [{ value: 'internal', label: 'Internal controls' }, { value: 'framework', label: 'Framework controls' }, { value: 'legacy', label: 'Legacy controls' }], get: (c) => c.kind },
    { key: 'status', label: 'Status', type: 'enum', get: (c) => c.status ?? c.implementation_status },
    { key: 'coverage_status', label: 'Coverage', type: 'enum', get: (c) => c.coverage_status },
    { key: 'category', label: 'Category', type: 'enum', get: (c) => c.category },
  ],
};

export const scanRuleName = (r: any): string => r.plugin_title ?? r.plugin_name ?? r.plugin?.title ?? r.plugin_key ?? `#${r.plugin_id}`;
/** Compliance tab › Scan sessions: every rule result of this asset's CIS scans (the sessions only group them). */
export const SCAN_RUNS: ListDef<any> = {
  key: 'scan-runs', scope: 'rule results from this asset’s CIS scans',
  fields: [{ key: 'rule', label: 'Rule', get: scanRuleName }, { key: 'summary', label: 'Result summary', get: (r) => r.result_summary }, { key: 'status', label: 'Result', get: (r) => r.status }],
  facets: [{ key: 'status', label: 'Result', type: 'enum', get: (r) => r.status }, { key: 'day', label: 'Scan day', type: 'enum', get: (r) => String(r.started_at ?? r.created_at ?? '').slice(0, 10) }],
};
/** Compliance tab › Activity: one row per scan session ({ id, when, outcome, passed, failed, error }). */
export const SCAN_ACTIVITY: ListDef<any> = {
  key: 'scan-activity', scope: 'recorded scan activity on this asset',
  fields: [{ key: 'when', label: 'When', get: (s) => s.when }, { key: 'outcome', label: 'Outcome', get: (s) => s.outcome }, { key: 'passed', label: 'Passed', get: (s) => s.passed }, { key: 'failed', label: 'Failed', get: (s) => s.failed }, { key: 'error', label: 'Errored', get: (s) => s.error }],
  facets: [{ key: 'outcome', label: 'Outcome', type: 'enum', get: (s) => s.outcome }, { key: 'has_failed', label: 'Has failed rules', type: 'bool', trueLabel: 'Scans with failed rules', falseLabel: 'Scans with no failed rule', get: (s) => s.failed > 0 }],
};

/** Lifecycle tab › Transition history: one row per lifecycle field change taken from the asset's change journal. */
export const LIFECYCLE_EVENTS: ListDef<any> = {
  key: 'lifecycle', scope: 'lifecycle changes recorded for this asset',
  fields: [{ key: 'field', label: 'What changed', get: (e) => e.field }, { key: 'from', label: 'From', get: (e) => e.from }, { key: 'to', label: 'To', get: (e) => e.to }, { key: 'actor', label: 'By', get: (e) => e.actor }, { key: 'when', label: 'When', get: (e) => e.when }],
  facets: [{ key: 'field', label: 'What changed', type: 'enum', get: (e) => e.field }, { key: 'actor', label: 'By', type: 'enum', get: (e) => e.actor }, { key: 'source', label: 'Source', type: 'enum', get: (e) => e.source }],
};

/** Trajectory tab: the vulnerability nodes of the Asset → Vulnerability → Risk map. */
export const TRAJECTORY_VULNS: ListDef<any> = {
  key: 'trajectory', scope: 'vulnerabilities on this asset’s trajectory map',
  fields: [{ key: 'title', label: 'Title', get: (v) => v.title }, { key: 'cve_id', label: 'CVE', get: (v) => v.cve_id }, { key: 'vuln_id', label: 'Finding ID', get: (v) => v.vuln_id }, { key: 'cwe_id', label: 'CWE', get: (v) => v.cwe_id }],
  facets: [{ key: 'severity', label: 'Severity', type: 'enum', get: (v) => v.severity }, { key: 'status', label: 'Status', type: 'enum', get: (v) => v.status }, { key: 'kev', label: 'Known exploited', type: 'bool', trueLabel: 'Known-exploited vulnerabilities', falseLabel: 'Not known to be exploited', get: (v) => !!v.kev_flag }],
};
