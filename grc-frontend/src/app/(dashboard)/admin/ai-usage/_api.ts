/** CAIVA's own AI calls in depth (/admin/ai-usage/calls, plan §8.25): types and fetchers. Private file. */
import apiClient from '@/lib/api';
import type { Breakdown, Point, Totals } from '@/components/ai/charts';
import type { HealthRow, HealthThresholds } from '@/components/ai/health';
import type { Content, ContentStatus, Hit } from '@/components/ai/requestDetail';

export type Range = '24h' | '7d' | '30d';
export type Metric = 'requests' | 'tokens' | 'cost';
export type Outcome = 'ok' | 'error' | 'blocked';
export type DeleteLevel = 'content' | 'request';

export type CallRow = {
  id: number; request_id: string | null; created_at: string; feature: string; feature_label: string; module: string | null;
  user: string | null; model: string | null; outcome: Outcome; error_class: string | null; tokens_in: number;
  tokens_out: number; cost_usd: number | null; latency_ms: number; guardrail_decision: string | null; guardrail_count: number;
};
export type CallDetail = CallRow & {
  callsite: string | null; endpoint: string | null; user_id: number | null; confidence: string | null; redactions: number;
  guardrails: string[]; guardrail_hits: Hit[]; tokens_total: number; tokens_per_s: number | null;
  timings: Record<string, number>; finish_reason: string | null; requested_model: string | null; stream: boolean;
  content_deleted_by: string | null; content_deleted_at: string | null; content_status: ContentStatus; content: Content | null;
};
export type Facets = { features: { key: string; label: string }[]; modules: string[]; models: string[]; users: string[] };
export type CallPage = { items: CallRow[]; total: number; page: number; page_size: number; facets: Facets; capture: boolean; can_read_content: boolean };
export type Dim = 'feature' | 'module' | 'user' | 'model';
export type Overview = {
  range: Range; bucket: 'hour' | 'day'; from: string; to: string; totals: Totals; previous: Totals; timeline: Point[];
  breakdown: Record<Dim, Breakdown[]>; slowest: CallRow[]; recent_errors: CallRow[];
};
export type Health = { as_of: string; thresholds: HealthThresholds; features: HealthRow[]; models: HealthRow[] };
export type CaptureBody = { capture: boolean; pii_mask: boolean; payload_retention_days: number; retention_days: number };
export type CaptureSettings = CaptureBody & {
  can_edit: boolean;
  fixed: {
    payload_retention_min_days: number; payload_retention_max_days: number; payload_cap_kb: number;
    retention_min_days: number; retention_max_days: number;
    secrets_always_masked: boolean; health: HealthThresholds; not_captured: string[];
  };
};

/** The timeline steps of one call (ms since the gateway received it), in display order. */
export const STEPS = [
  ['input_guardrails', 'Input guardrails'], ['upstream_sent', 'Sent to the model'], ['last_token', 'Reply received'],
  ['output_guardrails', 'Output guardrails'], ['blocked', 'Stopped by a guardrail'], ['failed', 'Model call failed'],
  ['returned', 'Returned to the feature'],
] as const;

export const QK = {
  calls: (p: Record<string, unknown>) => ['ai-calls', 'list', p] as const,
  call: (id: number) => ['ai-calls', 'call', id] as const,
  overview: (r: Range, m: Metric) => ['ai-calls', 'overview', r, m] as const,
  health: ['ai-calls', 'health'] as const,
  settings: ['ai-calls', 'settings'] as const,
};

const BASE = '/admin/ai-usage/calls';
export const getCalls = async (params: Record<string, unknown>) => (await apiClient.get<CallPage>(BASE, { params })).data;
export const getCall = async (id: number) => (await apiClient.get<CallDetail>(`${BASE}/${id}`)).data;
export const getOverview = async (range: Range, metric: Metric) =>
  (await apiClient.get<Overview>(`${BASE}/overview`, { params: { range, metric } })).data;
export const getHealth = async () => (await apiClient.get<Health>(`${BASE}/health`)).data;
export const getSettings = async () => (await apiClient.get<CaptureSettings>(`${BASE}/settings`)).data;
export const putSettings = async (body: CaptureBody) => (await apiClient.put<CaptureSettings>(`${BASE}/settings`, body)).data;
export const deleteCall = async (id: number, level: DeleteLevel) =>
  (await apiClient.delete<{ deleted: number }>(`${BASE}/${id}`, { params: { level } })).data;
export const deleteCalls = async (level: DeleteLevel, target: { ids: number[] } | { filter: Record<string, unknown>; expected: number }) =>
  (await apiClient.post<{ deleted: number }>(`${BASE}/delete`, { level, ...target })).data;
