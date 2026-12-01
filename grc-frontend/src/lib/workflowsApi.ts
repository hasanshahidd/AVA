/**
 * CAIVA Workflows API (backend: grc/modules/workflows, mounted at /workflows).
 */
import apiClient from './api';

export type TriggerType = 'event' | 'schedule' | 'manual' | 'webhook';
export type NodeType = 'trigger' | 'condition' | 'switch' | 'action' | 'wait' | 'approval' | 'for_each' | 'end'
  | 'parallel' | 'wait_until' | 'subflow' | 'set_vars' | 'business_hours' | 'note';
export interface WfIssue { message: string; node_ids: string[] }
export interface BusinessHours { days: number[]; start: string; end: string; holidays?: string[]; schedule_only?: boolean }
export type Op = 'eq' | 'ne' | 'gt' | 'gte' | 'lt' | 'lte' | 'in' | 'not_in' | 'contains' | 'not_contains' | 'exists' | 'not_exists';

export interface Rule { field: string; op: Op; value?: unknown }
export interface RuleSet { match?: 'all' | 'any'; rules: Rule[] }

export interface WfNode {
  id: string;
  type: NodeType;
  label?: string;
  config: Record<string, unknown>;
  position?: { x: number; y: number };
}
export interface WfEdge { source: string; target: string; label?: string }
/** direction: how the builder draws the flow. TB = top to bottom (default), LR = left to right. */
export type FlowDirection = 'TB' | 'LR';
export interface WfGraph { nodes: WfNode[]; edges: WfEdge[]; direction?: FlowDirection }

export interface Workflow {
  id: number;
  name: string;
  description: string | null;
  enabled: boolean;
  system: boolean;
  trigger_type: TriggerType;
  trigger_event: string | null;
  trigger_filter: RuleSet | Record<string, never>;
  schedule_cron: string | null;
  next_run_at: string | null;
  has_webhook_secret: boolean;
  version: number;
  max_concurrent_runs?: number | null;
  timezone?: string;
  business_hours?: BusinessHours | null;
  access?: WfAccess;
  created_by_id?: number | null;
  can_edit?: boolean;
  can_run?: boolean;
  last_run_at: string | null;
  last_run_status: string | null;
  updated_at: string | null;
  graph?: WfGraph;
}

export interface TriggerDef { event: string; module: string; label: string; fields: string[] }
export interface ParamDef {
  key: string; label: string; required: boolean; help?: string; default?: unknown; options?: string[];
  type: 'string' | 'text' | 'number' | 'bool' | 'select' | 'user' | 'users' | 'emails';
}
export interface ActionDef { key: string; label: string; module: string; description: string; params: ParamDef[]; outputs: string[] }
export interface Catalog { triggers: TriggerDef[]; actions: ActionDef[]; node_types: NodeType[]; operators: Op[] }
export interface WfUser { id: number; name: string; email: string }

export interface Run {
  id: number; workflow_id: number; workflow_name: string | null; status: string; trigger_type: string;
  event_name: string | null; error: string | null; current_node_id: string | null; parent_run_id: number | null;
  created_at: string | null; finished_at: string | null; resume_at: string | null; dry_run?: boolean;
}
export interface WfAccess { editors: number[]; runners: number[] }
export interface AuditEntry {
  id: number; at: string | null; action: string; workflow_id: number | null; workflow_name: string | null;
  run_id: number | null; user_id: number | null; user_name: string; detail: Record<string, unknown>;
}
export interface WfStats {
  days: number; total_runs: number; simulations: number; completed: number; failed: number; in_progress: number;
  cancelled: number; success_rate: number | null; avg_duration_seconds: number | null; pending_approvals: number;
  enabled_workflows: number; minutes_saved_estimate: number;
  per_day: { date: string; completed: number; failed: number; other: number }[];
  most_failing: { workflow_id: number; name: string; runs: number; failed: number; success_rate: number | null }[];
  most_run: { workflow_id: number; name: string; runs: number; failed: number; success_rate: number | null }[];
}
export interface WfVersion {
  version: number; name: string; created_by_id: number | null; created_at: string | null; trigger_type: TriggerType;
  trigger_event: string | null; schedule_cron: string | null; steps: number;
  description?: string | null; trigger_filter?: RuleSet; graph?: WfGraph;
}
export interface Step {
  id: number; node_id: string; node_type: string; label: string | null; status: string; edge: string | null;
  output: unknown; error: string | null; started_at: string | null; finished_at: string | null;
}
export interface Approval {
  id: number; run_id: number; node_id: string; title: string; message: string | null; approver_user_ids: number[];
  status: string; due_at: string | null; decided_by_id: number | null; decided_at: string | null; comment: string | null;
  created_at: string | null;
}
export interface RunDetail extends Run { payload: Record<string, unknown>; vars: Record<string, unknown>; graph: WfGraph; steps: Step[]; approvals: Approval[] }

export interface Template {
  key: string; name: string; module: string; description: string; trigger_type: TriggerType;
  trigger_event: string | null; schedule_cron: string | null; setup: string[]; steps: number;
  custom: boolean; id?: number; created_at?: string | null;  // custom = saved by a user in this workspace
}

export interface WfConnection { id: number; name: string; provider: string; provider_label: string; category: 'collab' | 'ticketing' }
export interface WfSettings { http_allowed_hosts: string[]; secrets: string[]; connections: WfConnection[]; can_manage: boolean }

export interface RunExplanation {
  headline: string; why: string; steps: string[]; error: string; can_retry: boolean; ai_used: boolean;
  failed_step: { node_id: string; label: string | null; type: string; action: string | null } | null;
}

export const workflowsApi = {
  explainRun: (runId: number) => apiClient.get<RunExplanation>(`/workflows/runs/${runId}/explain`).then((r) => r.data),
  settings: () => apiClient.get<WfSettings>('/workflows/settings').then((r) => r.data),
  setAllowedHosts: (hosts: string[]) => apiClient.put<WfSettings>('/workflows/settings/allowed-hosts', { hosts }).then((r) => r.data),
  setSecret: (name: string, value: string) =>
    apiClient.put<WfSettings>(`/workflows/settings/secrets/${encodeURIComponent(name)}`, { value }).then((r) => r.data),
  deleteSecret: (name: string) => apiClient.delete<WfSettings>(`/workflows/settings/secrets/${encodeURIComponent(name)}`).then((r) => r.data),
  templates: () => apiClient.get<Template[]>('/workflows/templates').then((r) => r.data),
  useTemplate: (key: string) => apiClient.post<Workflow>(`/workflows/templates/${encodeURIComponent(key)}/use`).then((r) => r.data),
  saveAsTemplate: (id: number, body: { name: string; description?: string; category?: string }) =>
    apiClient.post<{ key: string; id: number; name: string; category: string }>(`/workflows/${id}/save-as-template`, body).then((r) => r.data),
  deleteTemplate: (templateId: number) => apiClient.delete(`/workflows/templates/custom/${templateId}`).then((r) => r.data),
  duplicate: (id: number) => apiClient.post<Workflow>(`/workflows/${id}/duplicate`).then((r) => r.data),
  catalog: () => apiClient.get<Catalog>('/workflows/catalog').then((r) => r.data),
  users: () => apiClient.get<WfUser[]>('/workflows/users').then((r) => r.data),
  list: () => apiClient.get<Workflow[]>('/workflows').then((r) => r.data),
  get: (id: number) => apiClient.get<Workflow>(`/workflows/${id}`).then((r) => r.data),
  create: (body: Partial<Workflow>) => apiClient.post<Workflow>('/workflows', body).then((r) => r.data),
  update: (id: number, body: Partial<Workflow>) => apiClient.put<Workflow>(`/workflows/${id}`, body).then((r) => r.data),
  remove: (id: number) => apiClient.delete(`/workflows/${id}`).then((r) => r.data),
  validate: (id: number) => apiClient.post<{ errors: string[]; issues: WfIssue[] }>(`/workflows/${id}/validate`).then((r) => r.data),
  sampleEvents: (id: number) =>
    apiClient.get<{ id: number; created_at: string | null; payload: Record<string, unknown> }[]>(`/workflows/${id}/sample-events`).then((r) => r.data),
  run: (id: number, payload: Record<string, unknown>, dryRun = false) =>
    apiClient.post<Run>(`/workflows/${id}/run`, { payload, dry_run: dryRun }).then((r) => r.data),
  resumeRun: (runId: number, skip = false) => apiClient.post<Run>(`/workflows/runs/${runId}/resume`, { skip }).then((r) => r.data),
  stats: (days = 30) => apiClient.get<WfStats>('/workflows/stats', { params: { days } }).then((r) => r.data),
  audit: (workflowId?: number, limit = 100) =>
    apiClient.get<AuditEntry[]>('/workflows/audit', { params: { workflow_id: workflowId, limit } }).then((r) => r.data),
  exportWorkflow: (id: number) => apiClient.get<Record<string, unknown>>(`/workflows/${id}/export`).then((r) => r.data),
  importWorkflow: (doc: unknown) =>
    apiClient.post<Workflow & { warnings: string[]; errors: string[] }>('/workflows/import', doc).then((r) => r.data),
  versions: (id: number) => apiClient.get<WfVersion[]>(`/workflows/${id}/versions`).then((r) => r.data),
  version: (id: number, v: number) => apiClient.get<WfVersion>(`/workflows/${id}/versions/${v}`).then((r) => r.data),
  restoreVersion: (id: number, v: number) =>
    apiClient.post<Workflow & { restored_from: number; disabled: boolean }>(`/workflows/${id}/versions/${v}/restore`).then((r) => r.data),
  rotateSecret: (id: number) =>
    apiClient.post<{ secret: string; path: string; headers: Record<string, string> }>(`/workflows/${id}/webhook-secret`).then((r) => r.data),
  runs: (params?: { workflow_id?: number; status?: string }) => apiClient.get<Run[]>('/workflows/runs', { params }).then((r) => r.data),
  runDetail: (id: number) => apiClient.get<RunDetail>(`/workflows/runs/${id}`).then((r) => r.data),
  cancelRun: (id: number) => apiClient.post<Run>(`/workflows/runs/${id}/cancel`).then((r) => r.data),
  approvals: (status = 'pending', mine = true) =>
    apiClient.get<Approval[]>('/workflows/approvals', { params: { status, mine } }).then((r) => r.data),
  decide: (id: number, decision: 'approve' | 'reject', comment?: string) =>
    apiClient.post(`/workflows/approvals/${id}/decide`, { decision, comment }).then((r) => r.data),
};

/** Readable error, including the backend's {message, errors[]} validation shape. */
export function wfError(e: unknown, fallback = 'Something went wrong - please try again.'): string {
  const detail = (e as { response?: { data?: { detail?: unknown } } } | null)?.response?.data?.detail;
  if (typeof detail === 'string' && detail) return detail;
  if (detail && typeof detail === 'object' && 'errors' in (detail as object)) {
    const d = detail as { message?: string; errors?: string[] };
    return `${d.message ?? 'Invalid'}: ${(d.errors ?? []).join('; ')}`;
  }
  if (Array.isArray(detail)) return detail.map((d) => (d as { msg?: string }).msg ?? String(d)).join('; ');
  return fallback;
}

export const STATUS_TONE: Record<string, string> = {
  completed: 'var(--color-success)', running: 'var(--color-base)', queued: 'var(--color-muted)',
  waiting: 'var(--color-warning)', failed: 'var(--color-danger)', cancelled: 'var(--color-muted)',
  pending: 'var(--color-warning)', approved: 'var(--color-success)', rejected: 'var(--color-danger)',
  expired: 'var(--color-muted)',
};

/** Save a workflow export as a .json file in the browser. */
export function downloadJson(doc: unknown, name: string) {
  const blob = new Blob([JSON.stringify(doc, null, 2)], { type: 'application/json' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `${name.replace(/[^\w.-]+/g, '_').slice(0, 80) || 'workflow'}.caiva-workflow.json`;
  a.click();
  URL.revokeObjectURL(url);
}
