/** Customer AI gateway API (/ai-gateway, plan §8.23): types and fetchers for the monitoring page. Private file. */
import apiClient from '@/lib/api';
import type { Content, Hit } from '@/components/ai/requestDetail';
import type { HealthRow, HealthStatus, HealthThresholds } from '@/components/ai/health';

export type { HealthRow, HealthStatus, HealthThresholds };

export type Range = '24h' | '7d' | '30d';
export type SplitBy = 'key' | 'model' | 'app' | 'user' | 'account';
export type Metric = 'requests' | 'tokens' | 'cost';
export type GroupBy = SplitBy | 'host';

import type { Breakdown, Point, Totals } from '@/components/ai/charts';

export type { Breakdown, Point, Totals };
export type Overview = {
  range: Range; bucket: 'hour' | 'day'; from: string; to: string; totals: Totals; previous: Totals; timeline: Point[];
  breakdown: Record<SplitBy, Breakdown[]>; by_host: HostRow[];
  /** never added together for a bill: calls on CAIVA's own model and on the organization's own accounts */
  by_account: { caiva: Totals; own: Totals };
  split?: { by: SplitBy; metric: 'requests' | 'tokens' | 'cost_usd'; groups: string[]; timeline: Record<string, number | string>[] };
};

/** Traffic from one calling machine: an inventory asset (id), else "CAIVA server" (loopback) or "Unknown machine",
 *  with its address. */
export type HostRow = {
  key: string; id: number | null; ip: string | null; label: string; requests: number; errors: number; error_rate: number;
  users: number; keys: number; tokens_in: number; tokens_out: number; cost_usd: number; unpriced_requests: number; last_seen: string | null;
};

export type RequestRow = {
  id: number; request_id: string; created_at: string; endpoint: 'chat' | 'embeddings' | 'models'; key_id: number | null;
  key_name: string | null; app_tag: string | null; user: string | null; route: string | null; provider: string | null;
  model: string | null; upstream_model: string | null; stream: boolean; status_code: number; outcome: 'ok' | 'error' | 'blocked';
  error_class: string | null; tokens_in: number | null; tokens_out: number | null; cost_usd: number | null;
  /** whose price the cost used: the tenant's own, or the model's public list price; null = no price set */
  cost_basis: 'list' | 'tenant' | null; provider_label: string | null;
  latency_ms: number | null; ttft_ms: number | null; guardrail_mode: 'enforced' | 'buffered' | 'observed' | null;
  guardrail_decision: string | null; guardrail_count: number; usage_estimated: boolean;
  client_ip: string | null; host: { id: number; name: string | null } | null;
  /** the asset's name, "CAIVA server", "Unknown machine", or null when no address was recorded */
  machine: string | null;
  /** the AI account the call ran on (null: refused before a model was chosen) */
  connection_id: number | null; account: { kind: AccountKind | 'removed'; name: string | null; label: string } | null;
  /** how many targets failed before the one that answered ("If it fails, try"); 0: none */
  failovers: number;
};
/** A target that failed before the next backup was tried. */
export type Attempt = { connection_id: number; provider: string | null; model: string; error_class: string; status: number | null; message: string; ms: number; account: string };
/** 1A: CAIVA's own model (CAIVA's key and bill). 1B: one of the organization's own AI accounts (its key, its bill). */
export type AccountKind = 'caiva' | 'own';
export const STEPS = [
  ['input_guardrails', 'Input guardrails'], ['upstream_sent', 'Sent to the provider'], ['first_token', 'First token'],
  ['last_token', 'Last token'], ['output_guardrails', 'Output guardrails'], ['returned', 'Returned to the app'],
] as const;
export type Step = (typeof STEPS)[number][0];
export type RequestDetail = RequestRow & {
  error_message: string | null; guardrail_hits: Hit[]; finish_reason: string | null;
  timings: Partial<Record<Step, number>>; tokens_total: number | null; tokens_per_s: number | null;
  content_deleted_by: string | null; content_deleted_at: string | null;
  content_status: 'available' | 'restricted' | 'deleted' | 'not_captured'; content: Content | null;
  attempts: Attempt[];
};
export type Facets = { accounts?: { id: number; name: string; kind: AccountKind }[]; keys: { id: number; name: string }[]; apps: string[]; routes: string[]; models: string[]; providers: string[]; error_classes: string[]; hosts: { id: number; name: string }[] };
export type RequestPage = {
  items: RequestRow[]; total: number; page: number; page_size: number; facets: Facets | null; capture: boolean; can_read_content: boolean;
};

export type Budget = { pct_tokens: number | null; pct_cost: number | null; pct: number | null; exceeded: boolean };
export type OwnerType = 'person' | 'team' | 'app';
export type GatewayKey = {
  id: number; name: string; owner: string | null; owner_type: OwnerType | null; owner_email: string | null; owner_user_id?: number | null; owner_team: string | null; app_tag: string | null; prefix: string; last4: string;
  status: 'active' | 'revoked' | 'expired'; allowed_routes: string[] | null; budget_tokens: number | null;
  budget_usd: number | null; budget_mode: 'block' | 'alert'; rpm_limit: number | null; tpm_limit: number | null;
  max_concurrent: number | null; max_output_tokens: number | null;
  expires_at: string | null; revoked_at: string | null; last_used_at: string | null; created_at: string; capture: boolean;
  month: { requests: number; tokens: number; cost_usd: number; unpriced?: number }; budget: Budget;
  /** refused calls with this key (revoked, expired, or from a blocked PC) over the last `days` days */
  refused: { count: number; days: number; last_at: string | null; last_from: string | null } | null;
  /** the one account its calls go to; "mixed": an older key not bound to one (it can reach both: pick one) */
  account_kind: AccountKind | 'mixed'; connection_id: number | null; connection_name: string | null; provider_label: string | null;
};

export type RefusalReason = 'invalid_key' | 'unknown_key' | 'key_revoked' | 'key_expired' | 'pc_blocked' | 'mcp_server' | 'mcp_tool';
/** Calls refused before a route, one row per PC, key prefix and reason per minute (never the key itself). */
export type Refusal = {
  id: number; first_at: string; last_at: string; count: number; reason: RefusalReason; reason_label: string;
  key_prefix: string | null; key_id: number | null; key_name: string | null; endpoint: string | null; client_ip: string | null;
  host: { id: number; name: string | null } | null; machine: string | null; blocked: boolean;
};
export type RefusalPage = {
  items: Refusal[]; total: number; attempts: number; page: number; page_size: number; reasons: Record<RefusalReason, string>; can_edit: boolean;
};
export type BlockedPc = {
  id: number; client_ip: string | null; host: { id: number; name: string | null } | null; machine: string | null; note: string | null;
  blocked_by: string | null; blocked_at: string; refused_30d: number;
};
export type KeyBody = {
  name: string; owner: string | null; owner_type: OwnerType | null; owner_email: string | null; owner_user_id?: number | null; owner_team: string | null; app_tag: string | null; allowed_routes: string[] | null; budget_tokens: number | null;
  budget_usd: number | null; budget_mode: 'block' | 'alert'; rpm_limit: number | null; tpm_limit: number | null; expires_at: string | null;
  max_concurrent: number | null; max_output_tokens: number | null; capture: boolean; connection_id: number | null;
};

export type Owner = { name: string; email: string | null; team: string | null; owner_type: OwnerType };
export type BulkBody = Omit<KeyBody, 'name' | 'owner' | 'owner_type' | 'owner_email' | 'owner_team'> & { owners: Owner[] };
export type Issued = GatewayKey & { key: string };

export type BypassRow = {
  host_id: number; host_name: string | null; host_ip: string | null; service: string; service_name: string; user: string | null;
  process: string | null; process_path: string | null; first_seen: string; last_seen: string; minutes: number; connections: number; origin: string;
};
export type Bypass = {
  range: Range; from: string; to: string; services: { key: string; name: string }[]; network_watch: boolean; pcs: number;
  programs: number; advice: string; rows: BypassRow[]; can_edit: boolean;
};

export type Connection = { id: number; name: string; provider: string; provider_label: string; models: string[]; source?: string | null };
export type Route = {
  id: number; name: string; connection_id: number; model: string; description: string | null; max_output_tokens: number | null;
  enabled: boolean; created_at: string; updated_at: string;
  /** "If it fails, try", in order: an account + model of another route on the same side */
  fallbacks: Fallback[];
  /** Spread calls over this model and its backups: off, take turns, or the quickest lately */
  balance: Balance;
  connection: { id: number; name: string; provider: string; provider_label: string } | null;
  price_basis: 'list' | 'tenant' | null;
  last_7d: { requests: number; errors: number; cost_usd: number };
};

export type Fallback = { connection_id: number; model: string };
export type Balance = 'off' | 'even' | 'fastest';
export const putFallbacks = async (routeId: number, targets: Fallback[], balance?: Balance) =>
  (await apiClient.put<Route>(`/ai-gateway/routes/${routeId}/fallbacks`, { targets, balance })).data;

export type Health = { as_of: string; thresholds: HealthThresholds; routes: HealthRow[]; connections: HealthRow[]; models: HealthRow[] };

export type SettingsBody = { capture: boolean; pii_mask: boolean; retention_days: number; payload_retention_days: number };
export type AlertRules = { budget_pcts: number[]; spike_min_calls: number; spike_error_pct: number; spike_window_min: number;
  health_degraded_pct: number; health_down_pct: number };
export type Settings = SettingsBody & {
  can_edit: boolean; alerts: AlertRules; alert_defaults: AlertRules;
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
  bypass: (r: Range) => ['ai-gateway', 'bypass', r] as const,
  request: (id: number) => ['ai-gateway', 'request', id] as const,
  refusals: (p: Record<string, unknown>) => ['ai-gateway', 'refusals', p] as const,
  blocked: ['ai-gateway', 'blocked-pcs'] as const,
  ownUsage: (r: Range) => ['ai-gateway', 'own-usage', r] as const,
};

/** Your own AI accounts: calls, tokens and cost per account and per CAIVA key on it, from the request log. */
export type UsageFigures = { requests: number; errors: number; tokens_in: number; tokens_out: number; cost_usd: number; unpriced_requests: number };
export type OwnUsage = {
  range: Range; from: string; to: string; totals: UsageFigures;
  accounts: (UsageFigures & { connection_id: number; name: string; provider_label: string | null;
    keys: (UsageFigures & { key_id: number | null; name: string })[] })[];
};
export const getOwnUsage = async (range: Range) => (await apiClient.get<OwnUsage>('/ai-gateway/own-usage', { params: { range } })).data;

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
export const getBypass = async (range: Range) => (await apiClient.get<Bypass>('/ai-gateway/bypass', { params: { range } })).data;
export const raiseBypassFindings = async (range: Range) =>
  (await apiClient.post<{ findings: number; pcs: number }>('/ai-gateway/bypass/findings', { range })).data;
export const issueKeys = async (body: BulkBody) =>
  (await apiClient.post<{ keys: Issued[]; count: number }>('/ai-gateway/keys/bulk', body)).data;

export const getRefusals = async (params: Record<string, unknown>) =>
  (await apiClient.get<RefusalPage>('/ai-gateway/refusals', { params })).data;
export const getBlocked = async () => (await apiClient.get<{ items: BlockedPc[]; can_edit: boolean }>('/ai-gateway/blocked-pcs')).data;
export const blockPc = async (body: { client_ip?: string | null; host_id?: number | null; note?: string | null }) =>
  (await apiClient.post<{ id: number }>('/ai-gateway/blocked-pcs', body)).data;
export const unblockPc = async (id: number) => (await apiClient.delete(`/ai-gateway/blocked-pcs/${id}`)).data;

/** Where a tenant sets its own model prices: the gateway Settings panel ("Prices for models CAIVA has no price for"). */
export const PRICES_HREF = '/ai/gateway?tab=providers';   // each model's price is edited in its connection's form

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

export { errText } from '@/components/ai/ui';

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
  pc_blocked: 'PC blocked', route_other_account: 'Model on another account',
};
export const errorLabel = (c?: string | null) => (c ? ERROR_LABEL[c] ?? c : '');
