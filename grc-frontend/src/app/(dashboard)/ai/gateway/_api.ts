/** Customer AI gateway API (/ai-gateway, plan §8.23): types and fetchers for the monitoring page. Private file. */
import apiClient from '@/lib/api';

export type Range = '24h' | '7d' | '30d';
export type SplitBy = 'key' | 'model' | 'app' | 'user';
export type Metric = 'requests' | 'tokens' | 'cost';

export type Totals = {
  requests: number; errors: number; blocked: number; error_rate: number; tokens_in: number; tokens_out: number;
  cost_usd: number; unpriced_requests: number; p50_ms: number | null; p95_ms: number | null;
  rpm_avg?: number; rpm_peak?: number;
};
export type Point = Totals & { t: string };
export type Breakdown = Totals & { id: string | number | null; label: string; provider?: string | null };
export type Overview = {
  range: Range; bucket: 'hour' | 'day'; from: string; to: string; totals: Totals; previous: Totals; timeline: Point[];
  breakdown: Record<SplitBy, Breakdown[]>; slowest: RequestRow[]; recent_errors: RequestRow[];
  split?: { by: SplitBy; metric: 'requests' | 'tokens' | 'cost_usd'; groups: string[]; timeline: Record<string, number | string>[] };
};

export type Hit = { stage: 'prompt' | 'answer'; guardrail: string; mode: string; action: string; would?: string; detail: string; count: number };
export type RequestRow = {
  id: number; request_id: string; created_at: string; endpoint: 'chat' | 'embeddings' | 'models'; key_id: number | null;
  key_name: string | null; app_tag: string | null; user: string | null; route: string | null; provider: string | null;
  model: string | null; upstream_model: string | null; stream: boolean; status_code: number; outcome: 'ok' | 'error' | 'blocked';
  error_class: string | null; tokens_in: number | null; tokens_out: number | null; cost_usd: number | null;
  latency_ms: number | null; ttft_ms: number | null; guardrail_mode: 'enforced' | 'buffered' | 'observed' | null;
  guardrail_decision: string | null; guardrail_count: number; usage_estimated: boolean;
};
export const STEPS = [
  ['input_guardrails', 'Input guardrails'], ['upstream_sent', 'Sent to the provider'], ['first_token', 'First token'],
  ['last_token', 'Last token'], ['output_guardrails', 'Output guardrails'], ['returned', 'Returned to the app'],
] as const;
export type Step = (typeof STEPS)[number][0];
export type ChatMessage = {
  role: string; content?: string | { type?: string; text?: string }[] | null; name?: string; tool_call_id?: string;
  tool_calls?: { id?: string; type?: string; function?: { name?: string; arguments?: string } }[];
};
export type ToolCall = { id: string | null; name: string | null; arguments: string | null };
/** A side is a string only when masking failed (MASKING_FAILED): the text was then not stored. */
export type Content = {
  request: { messages?: ChatMessage[]; tools?: unknown[]; input?: string[] } | string | null;
  reply: { content?: string | null; tool_calls?: ToolCall[]; blocked?: boolean; vectors?: number; dimensions?: number } | string | null;
  request_truncated: boolean; reply_truncated: boolean; pii_masked: boolean; secrets_masked: number;
};
export type RequestDetail = RequestRow & {
  error_message: string | null; connection_id: number | null; guardrail_hits: Hit[]; finish_reason: string | null;
  timings: Partial<Record<Step, number>>; tokens_total: number | null; tokens_per_s: number | null;
  content_deleted_by: string | null; content_deleted_at: string | null;
  content_status: 'available' | 'restricted' | 'deleted' | 'not_captured'; content: Content | null;
};
export type Facets = { keys: { id: number; name: string }[]; apps: string[]; routes: string[]; models: string[]; providers: string[]; error_classes: string[] };
export type RequestPage = {
  items: RequestRow[]; total: number; page: number; page_size: number; facets: Facets | null; capture: boolean; can_read_content: boolean;
};

export type Budget = { pct_tokens: number | null; pct_cost: number | null; pct: number | null; exceeded: boolean };
export type GatewayKey = {
  id: number; name: string; owner: string | null; app_tag: string | null; prefix: string; last4: string;
  status: 'active' | 'revoked' | 'expired'; allowed_routes: string[] | null; budget_tokens: number | null;
  budget_usd: number | null; budget_mode: 'block' | 'alert'; rpm_limit: number | null; tpm_limit: number | null;
  max_concurrent: number | null; max_output_tokens: number | null;
  expires_at: string | null; revoked_at: string | null; last_used_at: string | null; created_at: string; capture: boolean;
  month: { requests: number; tokens: number; cost_usd: number }; budget: Budget;
};
export type KeyBody = {
  name: string; owner: string | null; app_tag: string | null; allowed_routes: string[] | null; budget_tokens: number | null;
  budget_usd: number | null; budget_mode: 'block' | 'alert'; rpm_limit: number | null; tpm_limit: number | null; expires_at: string | null;
  max_concurrent: number | null; max_output_tokens: number | null; capture: boolean;
};

export type Connection = { id: number; name: string; provider: string; provider_label: string; models: string[] };
export type Route = {
  id: number; name: string; connection_id: number; model: string; description: string | null; max_output_tokens: number | null;
  enabled: boolean; created_at: string; updated_at: string; connection: { id: number; name: string; provider: string; provider_label: string } | null;
  last_7d: { requests: number; errors: number; cost_usd: number };
};
export type RouteBody = {
  name: string; connection_id: number; model: string; description: string | null; max_output_tokens: number | null; enabled: boolean;
};
export type TestResult = { ok: boolean; message: string; model: string | null; latency_ms: number | null };

export type HealthThresholds = {
  window_minutes: number; degraded_error_rate: number; down_error_rate: number; p95_vs_7d_median: number;
  last_calls: number; baseline_days: number; min_calls: number;
};
export type HealthStatus = 'healthy' | 'degraded' | 'down' | 'low_traffic' | 'idle';
export type HealthRow = {
  id: string | number | null; label: string; provider?: string | null; status: HealthStatus; requests: number;
  counted: number; successes: number; errors: number; error_rate: number; errors_by_class: Record<string, number>;
  p50_ms: number | null; p95_ms: number | null; p99_ms: number | null; ttft_p50_ms: number | null;
  tokens_per_s: number | null; baseline_p50_ms: number | null; last_success: string | null; last_error: string | null;
};
export type Health = { as_of: string; thresholds: HealthThresholds; routes: HealthRow[]; connections: HealthRow[]; models: HealthRow[] };

export type SettingsBody = { capture: boolean; pii_mask: boolean; retention_days: number; payload_retention_days: number };
export type Settings = SettingsBody & {
  can_edit: boolean;
  fixed: {
    retention_min_days: number; retention_max_days: number; payload_retention_min_days: number;
    payload_retention_max_days: number; payload_cap_kb: number; secrets_always_masked: boolean; health: HealthThresholds;
    budget_alert_thresholds: number[]; budget_period: string; guardrail_feature: string;
    error_spike: { min_requests: number; error_rate: number; window_minutes: number; cooldown_minutes: number };
  };
};

export const QK = {
  overview: (r: Range, by: SplitBy, m: Metric) => ['ai-gateway', 'overview', r, by, m] as const,
  requests: (p: Record<string, unknown>) => ['ai-gateway', 'requests', p] as const,
  keys: ['ai-gateway', 'keys'] as const,
  routes: ['ai-gateway', 'routes'] as const,
  settings: ['ai-gateway', 'settings'] as const,
  health: ['ai-gateway', 'health'] as const,
  request: (id: number) => ['ai-gateway', 'request', id] as const,
};

export const getOverview = async (range: Range, by: SplitBy, metric: Metric) =>
  (await apiClient.get<Overview>('/ai-gateway/overview', { params: { range, by, metric } })).data;
export const getRequests = async (params: Record<string, unknown>) =>
  (await apiClient.get<RequestPage>('/ai-gateway/requests', { params })).data;
export const getRequest = async (id: number) => (await apiClient.get<RequestDetail>(`/ai-gateway/requests/${id}`)).data;
export const getKeys = async () => (await apiClient.get<{ keys: GatewayKey[]; can_edit: boolean }>('/ai-gateway/keys')).data;
export const getRoutes = async () =>
  (await apiClient.get<{ routes: Route[]; connections: Connection[]; can_edit: boolean }>('/ai-gateway/routes')).data;
export const getSettings = async () => (await apiClient.get<Settings>('/ai-gateway/settings')).data;
export const getHealth = async () => (await apiClient.get<Health>('/ai-gateway/health')).data;

export type DeleteLevel = 'content' | 'request';
export const deleteRequest = async (id: number, level: DeleteLevel) =>
  (await apiClient.delete<{ deleted: number }>(`/ai-gateway/requests/${id}`, { params: { level } })).data;
export const deleteRequests = async (level: DeleteLevel, target: { ids: number[] } | { filter: Record<string, unknown>; expected: number }) =>
  (await apiClient.post<{ deleted: number }>('/ai-gateway/requests/delete', { level, ...target })).data;

/** The address apps call: the API base this page itself uses, made absolute (production: https://<host>/api). */
export function gatewayBaseUrl(): string {
  const base = (apiClient.defaults.baseURL || '/api').replace(/\/+$/, '');
  const abs = /^https?:\/\//i.test(base) ? base : typeof window !== 'undefined' ? `${window.location.origin}${base}` : base;
  return `${abs}/ai-gateway/v1`;
}

/** A readable error from an API failure (FastAPI `detail`), with the action named for a 403. */
export function errText(e: unknown, what = 'save'): string {
  const r = (e as { response?: { status?: number; data?: { detail?: unknown } } })?.response;
  if (r?.status === 403) return `You need the permission to ${what} this.`;
  const d = r?.data?.detail;
  if (typeof d === 'string') return d;
  if (Array.isArray(d) && d[0] && typeof d[0] === 'object' && 'msg' in d[0]) return String((d[0] as { msg: unknown }).msg);
  return `Could not ${what}. Please try again.`;
}

export const ERROR_LABEL: Record<string, string> = {
  invalid_api_key: 'Invalid key', key_revoked: 'Key revoked', key_expired: 'Key expired', route_not_found: 'Unknown route',
  route_not_allowed: 'Route not allowed', route_misconfigured: 'Route misconfigured', budget_exceeded: 'Budget used up',
  rate_limited: 'Rate limited', guardrail_blocked: 'Guardrail blocked', bad_request: 'Bad request',
  request_too_large: 'Too large', invalid_json: 'Invalid JSON', client_closed: 'Client closed',
  upstream_rate_limited: 'Provider rate limit', upstream_auth: 'Provider refused key', upstream_forbidden: 'Provider refused',
  upstream_not_found: 'Provider: not found', upstream_bad_request: 'Provider: bad request', upstream_timeout: 'Provider timeout',
  upstream_network: 'Provider unreachable', upstream_refused: 'Address refused', upstream_upstream: 'Provider error',
  upstream_bad_response: 'Bad provider answer', upstream_unsupported: 'Not supported',
  concurrency_limited: 'Too many in flight', answer_too_large: 'Answer too large', internal_error: 'Gateway error',
};
export const errorLabel = (c?: string | null) => (c ? ERROR_LABEL[c] ?? c : '');
