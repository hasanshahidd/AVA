/** Database health client (backend: modules/db_health). Read-only checks on saved database logins. */
import { apiClient } from './api';

export type HealthStatus = 'ok' | 'warn' | 'crit' | 'error' | 'n_a';

export interface HealthCheck {
  key: string; label: string; unit: string; status: HealthStatus; value: number | null;
  thresholds: Record<string, number>; detail: Record<string, unknown>;
}
export interface HealthRun {
  id: number; connection_id: number; asset_id: number | null; engine: string; status: HealthStatus;
  summary: Partial<Record<HealthStatus, number>>; error: string | null; trigger: string;
  started_at: string | null; finished_at: string | null; results?: HealthCheck[];
}
export interface HealthSettings { enabled: boolean; schedule: string; thresholds: Record<string, Record<string, number>>; notify?: Notify; actions_enabled?: boolean; calculated?: Calculated[]; perf_alerts?: PerfAlertRule[] }
export type PerfAlertMetric = 'cpu' | 'memory' | 'active_sessions' | 'blocked' | 'cache_hit' | 'read_latency' | 'tps';
export interface PerfAlertRule { metric: PerfAlertMetric; op: '>' | '<'; value: number; minutes: number }
export interface RunningQuery { session: string; user: string | null; database: string | null; state: string | null; duration_s: number | null;
  wait: string | null; blocked_by: string | null; query: string | null; client: string | null; program: string | null; cpu_ms?: number | null }
export interface HealthConnection {
  id: number; name: string; engine: string; host: string; active: boolean; supported: boolean;
  settings: HealthSettings; last_run: HealthRun | null;
}
export interface HealthTrend {
  days: number; runs: { t: string; status: HealthStatus }[];
  checks: Record<string, { t: string; value: number | null; status: HealthStatus }[]>;
}

export interface PlanNode { id: number; parent: number | null; op: string; object: string | null; rows: number | null; cost: number | null; warnings: string[] }
export interface PlanResult { engine: string; source: string; nodes: PlanNode[]; insights: string[]; raw: unknown }
export interface Deadlock {
  time: string | null; victim: string | null;
  processes: { id: string; login?: string; database?: string; query?: string; waits_for?: string; holds?: string }[];
  resources: { name?: string; mode?: string; held_by?: string | string[]; waited_by?: string | string[] }[];
}
export interface SuggestedAction { action: string; target: string; why: string }
export interface Investigation { problem: string; cause: string; fix: string; evidence: string[]; source: 'ai' | 'rules'; severity_if_persistent: string; suggested_actions?: SuggestedAction[] }
export interface ActionInfo { action: string; label: string; description: string }
export interface ActionLog { at: string; by: string; action: string; target: string; result: string; ok: boolean }
export interface Notify { emails: string[]; webhook: string | null; slack?: string | null; teams?: string | null; in_app_user_ids?: number[]; on: 'crit' | 'warn' }

export type Range = '1h' | '6h' | '24h' | '7d' | '30d';
export interface QueryRow { query_id: string; query: string | null; calls: number; total_ms: number; mean_ms: number | null; share_pct: number; points: { t: string; v: number }[] }
export interface QueryDetail {
  query_id: string; query: string | null; points: { t: string; calls: number; mean_ms: number | null }[];
  compare: { current: { calls: number; total_ms: number; mean_ms: number | null }; previous: { calls: number; total_ms: number; mean_ms: number | null };
    mean_ms_change_pct: number | null; calls_change_pct: number | null };
}
export interface PlanSnapshot { id: number; connection_id: number; query_id: string | null; label: string; created_by: string | null; created_at: string; engine: string; source: string; total_cost: number | null; nodes: number }
export interface PlanCompare {
  a: PlanSnapshot; b: PlanSnapshot; total_cost_a: number | null; total_cost_b: number | null; cost_change_pct: number | null; verdict: 'regressed' | 'improved' | 'same';
  matched: { path: string; op: string; object: string | null; cost_a: number | null; cost_b: number | null; cost_delta: number | null; rows_a: number | null; rows_b: number | null; rows_delta: number | null }[];
  only_in_a: { path: string; op: string; object: string | null; cost: number | null; rows: number | null }[];
  only_in_b: { path: string; op: string; object: string | null; cost: number | null; rows: number | null }[];
  insights: { added: string[]; removed: string[] };
}

export interface Slo {
  id: number; connection_id: number; name: string; kind: 'availability' | 'latency'; check_key: string | null; target_pct: number;
  threshold: number | null; window_days: number; status: HealthStatus; achieved_pct: number | null; budget_remaining_pct: number | null;
  burn_rate: { '1h': number | null; '6h': number | null; '3d': number | null }; points?: { t: string; good: number; total: number; achieved_pct: number }[];
}
export interface Template { id: number; name: string; engine: string; settings: Record<string, unknown>; created_by: string | null; created_at: string | null }
export interface Calculated { key: string; label: string; expr: string; unit?: string; warn?: number | null; crit?: number | null; low_is_bad?: boolean }
export interface ImportResult { dry_run: boolean; created: number; failed: number; items: { row: number; ok: boolean; error: string | null; connection_id: number | null }[] }

/* Phase 5: performance samples, fleet overview, alert history / rules, custom views. */
export type PerfRange = '1h' | '6h' | '24h' | '7d';
export interface PerfPoint {
  t: string; cpu_sql: number | null; cpu_other: number | null; mem_used_pct: number | null; mem_used_mb: number | null;
  mem_total_mb: number | null; active_sessions: number | null; total_sessions: number | null; threads_used: number | null;
  threads_max: number | null; read_mb_s: number | null; write_mb_s: number | null; read_lat_ms: number | null;
  write_lat_ms: number | null; iops: number | null; tps: number | null;
  /** extra metrics: blocked sessions now, deadlocks per minute, buffer pool MB, cache hit %, execution ms per second, host CPU % */
  blocked: number | null; blocked_wait_s: number | null; deadlocks_min: number | null; bp_mb: number | null;
  cache_hit_pct: number | null; exec_ms_s: number | null; cpu_host: number | null;
}
export interface PerfSupported { cpu: boolean; memory: boolean; waits: boolean; io: boolean; sessions: boolean }
export interface PerfSeries {
  range: PerfRange; supported: PerfSupported; points: PerfPoint[];
  /** where host CPU / memory came from (engines without them over SQL), null when none */
  host_source?: string | null;
  /** Postgres reports "sessions waiting" counts per type instead of ms per second. */
  waits: { types: string[]; units?: string; points: ({ t: string } & Record<string, number | string | null>)[] };
  blocking: { t: string; v: number | null }[];
  query_ms: { t: string; v: number | null }[];
}
export type FleetItemStatus = 'ok' | 'warn' | 'crit' | 'error' | 'n_a' | 'none';
export interface FleetItem {
  id: number; name: string; engine: string; host: string; status: FleetItemStatus; online: boolean; last_check: string | null; paused: boolean;
  tiles: {
    cpu: { value: number | null; sql: number | null; other: number | null; status: FleetItemStatus; source?: 'engine' | 'host' | null };
    threads: { free: number | null; used: number | null; max: number | null; status: FleetItemStatus };
    memory: { used_mb: number | null; total_mb: number | null; pct: number | null; bp_mb?: number | null; cache_hit_pct?: number | null; status: FleetItemStatus };
    sessions: { active: number | null; total: number | null; status: FleetItemStatus };
    blocking: { value: number | null; max_wait_s: number | null; now?: number | null; status: FleetItemStatus };
    deadlocks: { value: number | null; per_hr: number | null; status: FleetItemStatus };
    collectors: { healthy: number; failing: number; status: FleetItemStatus };
    execution?: { exec_ms_s: number | null; tps: number | null; iops: number | null; read_mb_s: number | null; write_mb_s: number | null; read_lat_ms: number | null };
    sampled_at?: string | null;
  };
}
export interface Fleet {
  tiles: { servers: number; healthy: number; warning: number; critical: number; offline: number; blocking: number; deadlocks: number };
  attention: { id: number; name: string; engine: string; status: FleetItemStatus; summary: string }[];
  items: FleetItem[];
}
export type AlertChannel = 'email' | 'slack' | 'teams' | 'webhook' | 'in_app';
export interface AlertHistoryItem {
  id: number; ts: string; connection_id: number; connection_name: string; engine: string; event: 'alert' | 'recovered'; status: HealthStatus;
  subject: string; checks: { key: string; label: string; status: HealthStatus; value: number | string | null }[];
  channels: { channel: AlertChannel; ok: boolean; count: number; error: string | null }[];
}
export interface AlertRule {
  connection_id: number; name: string; engine: string; enabled: boolean; on: 'crit' | 'warn';
  channels: { email: number; slack: boolean; teams: boolean; webhook: boolean; in_app: number };
  thresholds: { key: string; label: string; warn: number | null; crit: number | null; custom: boolean }[];
}
export type PerfMetric = 'cpu' | 'memory' | 'sessions' | 'waits' | 'io_mb' | 'io_latency' | 'blocking' | 'query_ms' | 'exec' | 'deadlocks' | 'cache';
export interface ViewPanel { connection_id: number; metric: PerfMetric | `check:${string}`; title: string | null }
export interface CustomView { id: number; name: string; created_by: string | null; created_at: string; panels: ViewPanel[] }
export type QueryOrder = 'time' | 'io' | 'reads';
/** Query row with the Phase 5 I/O columns (window deltas; null when the engine has no figure). */
export type QueryRowIo = QueryRow & { io_ms: number | null; reads: number | null };

export const dbHealthApi = {
  running: (id: number) => apiClient.get<{ at: string; items: RunningQuery[] }>(`/db-health/connections/${id}/running`),
  queriesAt: (id: number, start: string, end: string) =>
    apiClient.get<{ from: string; to: string; total_ms: number; items: QueryRow[] }>(`/db-health/connections/${id}/queries`, { params: { start, end, limit: 10 } }),
  report: (p: { connection_id?: number; status?: string; engine?: string }) =>
    apiClient.get<Blob>('/db-health/report.xlsx', { params: p, responseType: 'blob' }),
  perfSample: (id: number) => apiClient.post<PerfPoint>(`/db-health/connections/${id}/perf/sample`),
  perf: (id: number, range: PerfRange) => apiClient.get<PerfSeries>(`/db-health/connections/${id}/perf`, { params: { range } }),
  fleet: () => apiClient.get<Fleet>('/db-health/fleet'),
  alertHistory: (p: { connection_id?: number; event?: 'alert' | 'recovered'; limit?: number; before_id?: number }) =>
    apiClient.get<{ items: AlertHistoryItem[]; next_before_id: number | null }>('/db-health/alerts/history', { params: p }),
  alertRules: () => apiClient.get<{ items: AlertRule[] }>('/db-health/alert-rules'),
  views: () => apiClient.get<{ items: CustomView[] }>('/db-health/views'),
  addView: (body: { name: string; panels: ViewPanel[] }) => apiClient.post<CustomView>('/db-health/views', body),
  saveView: (id: number, body: { name?: string; panels?: ViewPanel[] }) => apiClient.put<CustomView>(`/db-health/views/${id}`, body),
  deleteView: (id: number) => apiClient.delete(`/db-health/views/${id}`),
  queriesBy: (id: number, range: Range, order: QueryOrder) =>
    apiClient.get<{ total_ms: number; items: QueryRowIo[] }>(`/db-health/connections/${id}/queries`, { params: { range, order } }),
  slos: (connectionId?: number) => apiClient.get<{ items: Slo[] }>('/db-health/slos', { params: connectionId ? { connection_id: connectionId } : {} }),
  slo: (id: number) => apiClient.get<Slo>(`/db-health/slos/${id}`),
  addSlo: (body: { connection_id: number; name: string; kind: string; check_key?: string; target_pct: number; threshold?: number; window_days: number }) => apiClient.post<Slo>('/db-health/slos', body),
  deleteSlo: (id: number) => apiClient.delete(`/db-health/slos/${id}`),
  templates: () => apiClient.get<{ items: Template[] }>('/db-health/templates'),
  saveTemplate: (body: { name: string; from_connection_id: number }) => apiClient.post<Template>('/db-health/templates', body),
  deleteTemplate: (id: number) => apiClient.delete(`/db-health/templates/${id}`),
  applyTemplate: (id: number, connection_ids: number[]) => apiClient.post<{ applied: number; items: { connection_id: number; ok: boolean; error: string | null }[] }>(`/db-health/templates/${id}/apply`, { connection_ids }),
  importChecks: (csv: string, dry_run: boolean) => apiClient.post<ImportResult>('/db-health/import', { csv, dry_run }),
  metrics: (id: number, key: string, range: Range) => apiClient.get<{ key: string; points: { t: string; v: number }[] }>(`/db-health/connections/${id}/metrics`, { params: { key, range } }),
  queries: (id: number, range: Range) => apiClient.get<{ total_ms: number; items: QueryRow[] }>(`/db-health/connections/${id}/queries`, { params: { range } }),
  query: (id: number, qid: string, range: Range) => apiClient.get<QueryDetail>(`/db-health/connections/${id}/queries/${encodeURIComponent(qid)}`, { params: { range } }),
  savePlan: (id: number, body: { label: string; query_id?: string; query?: string }) => apiClient.post<PlanSnapshot>(`/db-health/connections/${id}/plans`, body),
  plans: (id: number) => apiClient.get<{ items: PlanSnapshot[] }>(`/db-health/connections/${id}/plans`),
  comparePlans: (a: number, b: number) => apiClient.get<PlanCompare>(`/db-health/plans/${a}/compare/${b}`),
  plan: (id: number, body: { query_id?: string; query?: string }) => apiClient.post<PlanResult>(`/db-health/connections/${id}/plan`, body),
  investigate: (runId: number, key: string) => apiClient.post<Investigation>(`/db-health/runs/${runId}/investigate`, { key }),
  addEndpoint: (body: { name: string; kind: string; target: string; port?: number; extra?: Record<string, unknown>; ipmi_user?: string; ipmi_pass?: string }) => apiClient.post<HealthRun>('/db-health/endpoints', body),
  deleteEndpoint: (id: number) => apiClient.delete(`/db-health/endpoints/${id}`),
  actions: (id: number) => apiClient.get<{ enabled: boolean; available: ActionInfo[]; log: ActionLog[] }>(`/db-health/connections/${id}/actions`),
  runAction: (id: number, body: { action: string; target: string; confirm: string }) => apiClient.post<ActionLog>(`/db-health/connections/${id}/actions`, body),
  connections: () => apiClient.get<{ items: HealthConnection[] }>('/db-health/connections'),
  runs: (id: number, limit = 20) => apiClient.get<{ items: HealthRun[] }>(`/db-health/connections/${id}/runs`, { params: { limit } }),
  trend: (id: number, days = 7) => apiClient.get<HealthTrend>(`/db-health/connections/${id}/trend`, { params: { days } }),
  catalogue: (engine: string) =>
    apiClient.get<{ items: { key: string; label: string; unit: string; thresholds: Record<string, number> }[] }>(`/db-health/checks/${engine}`),
  runNow: (id: number) => apiClient.post<HealthRun>(`/db-health/connections/${id}/run`),
  saveSettings: (id: number, body: Partial<HealthSettings>) =>
    apiClient.put<{ id: number; settings: HealthSettings }>(`/db-health/connections/${id}/settings`, body),
  forAsset: (assetId: number) =>
    apiClient.get<{ items: { connection: { id: number; name: string; engine: string }; run: HealthRun }[] }>(`/db-health/assets/${assetId}`),
};

export const ENGINE_LABEL: Record<string, string> = {
  postgres_sql: 'PostgreSQL', mysql_sql: 'MySQL', mssql_sql: 'SQL Server', oracle_sql: 'Oracle', snmp_v2c: 'SNMP device', k8s_api: 'Kubernetes', proxysql_db: 'ProxySQL',
  mongodb_db: 'MongoDB', redis_db: 'Redis', endpoint_check: 'Endpoint',
};
