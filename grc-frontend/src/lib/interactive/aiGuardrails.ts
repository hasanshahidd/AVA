/**
 * AI guardrails (Administration): API calls, the audit-record loader and the ONE matcher the activity page
 * and the `aiCalls` entity both count with (applyLocal over GUARD_FACETS), so tile = drawer = register.
 * Labels mirror backend/grc/ai_gateway/catalog.py - keep the two in step.
 */
import apiClient from '@/lib/api';
import { cached } from './localEntity';
import { utc } from './tokens';
import type { Facet } from './entities/types';

export type GuardAction = 'blocked' | 'redacted' | 'warned' | 'logged';
export type GuardHit = { guardrail: string; mode: string; action: GuardAction; detail: string; count: number };
export type GuardEvent = {
  id: number; occurred_at: string; user: string | null; feature: string; endpoint: string | null; callsite: string | null;
  model: string | null; decision: 'allowed' | 'warned' | 'redacted' | 'blocked'; stage: string; status: string;
  error_type: string | null; guardrails: string[]; hits: GuardHit[]; redactions: number; confidence: string | null;
  tokens: number; cost: number | null; latency_ms: number;
};
/** One of the organisation's own rules (backend ai_gateway/own_rules.py): a word or a pattern that hides or stops. */
export type OwnRule = { name: string; kind: 'keyword' | 'regex'; pattern: string; action: 'redact' | 'block' };
export type GuardRow = { key: string; enabled: boolean; mode: string; features: 'all' | string[]; include_network?: boolean;
  llm_self_check?: boolean; tools?: string[]; limits?: { daily_calls: number | null; monthly_tokens: number | null; monthly_cost_usd: number | null };
  rules?: OwnRule[] };
export type GuardSettings = { guardrails: Record<string, Omit<GuardRow, 'key'>> };
export type GuardCatalog = {
  groups: { key: string; label: string; description: string }[];
  guardrails: { key: string; group: string; label: string; description: string; modes: string[]; locked: boolean; powered_by: string }[];
  features: { key: string; label: string }[];
};
export type GuardSettingsResponse = {
  settings: GuardSettings; defaults: GuardSettings; is_custom: boolean; is_bank: boolean; locked: string[];
  can_edit: boolean; can_unlock: boolean; catalog: GuardCatalog;
  engines: { nemo: string | null; presidio: string | null; opa: string };
  usage: { calls_today: number; tokens_month: number; cost_month: number } | null;
};
export type TestResult = {
  decision: string; confidence: string | null;
  input: { decision: string; text: string; hits: GuardHit[] };
  output: { decision: string; text: string; hits: GuardHit[] } | null;
};

export const GUARDRAIL_LABELS: Record<string, string> = {
  pii: 'Hide personal data', secrets: 'Hide passwords and keys', own_rules: 'Your own block rules', injection: 'Stop prompt attacks', topic: 'Stay on security topics',
  fact_check: 'Check facts against CAIVA data', format: "Check the answer's shape", leak: 'Stop leaks in answers',
  confidence: 'Label how sure the answer is', suggest_only: 'AI only suggests', human_approval: 'A person approves changes',
  tool_allowlist: 'Allowed AI tools only', audit: 'Record every AI call and keep within limits',
};
export const GUARDRAIL_ORDER = Object.keys(GUARDRAIL_LABELS);
export const FEATURE_LABELS: Record<string, string> = {
  asset_classification: 'Asset classification (CIA, OS, layout)', asset_import: 'Asset import column mapping',
  discovery_explainer: 'Discovery explanations', exploitability: 'Exploitability and attack story',
  remediation: 'Fix guidance and report analysis', ctem_validation: 'CTEM validation (control matching)',
  complychat: 'ComplyChat assistant', advisories: 'Advisory reading', reports: 'Report and summary text',
  workflows: 'Workflow assistant', grc_drafting: 'GRC drafting (NCA, projects, exceptions, risk)', helpdesk: 'Help Desk assistant',
  guardrail_test: 'Guardrail test (Administration)', guardrail_self_check: 'Guardrail self-check (optional)', other: 'Other AI use',
};
export const DECISIONS = [
  { value: 'blocked', label: 'Blocked', c: '#B91C1C' }, { value: 'redacted', label: 'Hidden', c: '#B45309' },
  { value: 'warned', label: 'Warned', c: '#CA8A04' }, { value: 'allowed', label: 'Passed', c: '#047857' },
];
export const ACTIONS: { value: GuardAction; label: string; c: string }[] = [
  { value: 'blocked', label: 'Blocked', c: '#B91C1C' }, { value: 'redacted', label: 'Hidden', c: '#B45309' },
  { value: 'warned', label: 'Warned', c: '#CA8A04' }, { value: 'logged', label: 'Logged only', c: '#64748B' },
];
export const MODE_LABELS: Record<string, string> = { block: 'Block', redact: 'Hide', warn: 'Warn', log: 'Log only' };

const daysAgo = (iso: string) => Math.max(0, Math.floor((Date.now() - (utc(iso)?.getTime() ?? 0)) / 86_400_000));
export const dayOf = (iso: string) => utc(iso)?.toISOString().slice(0, 10) ?? '';

export const GUARD_FACETS: Facet[] = [
  { key: 'days', label: 'When', type: 'range', unit: 'days ago' },
  { key: 'decision', label: 'Result', type: 'enum', options: DECISIONS.map(({ value, label, c }) => ({ value, label, color: c })) },
  { key: 'feature', label: 'AI feature', type: 'enum', options: Object.entries(FEATURE_LABELS).map(([value, label]) => ({ value, label })) },
  { key: 'guardrail', label: 'Guardrail', type: 'enum', options: GUARDRAIL_ORDER.map((value) => ({ value, label: GUARDRAIL_LABELS[value] })) },
  { key: 'action', label: 'Guardrail action', type: 'enum', options: ACTIONS.map(({ value, label, c }) => ({ value, label, color: c })) },
  { key: 'hit', label: 'Guardrail and action', type: 'enum' },
  { key: 'day', label: 'Day', type: 'enum' },
  { key: 'user', label: 'User', type: 'enum' },
  { key: 'confidence', label: 'Confidence', type: 'enum', options: [{ value: 'high', label: 'High' }, { value: 'medium', label: 'Medium' }, { value: 'low', label: 'Low' }] },
  { key: 'has_cost', label: 'Has a cost', type: 'bool', trueLabel: 'Calls with a cost', falseLabel: 'Calls with no cost' },
  { key: 'has_tokens', label: 'Used tokens', type: 'bool', trueLabel: 'Calls that used tokens', falseLabel: 'Calls with no tokens' },
];

export const GUARD_GET = {
  fields: ['feature', 'user', 'detail', 'model'],
  text: (r: GuardEvent, f: string): unknown => (f === 'detail' ? r.hits.map((h) => h.detail).join(' ')
    : f === 'feature' ? `${FEATURE_LABELS[r.feature] ?? r.feature}` : (r as unknown as Record<string, unknown>)[f]),
  value: (r: GuardEvent, k: string): unknown => {
    switch (k) {
      case 'days': return daysAgo(r.occurred_at);
      case 'day': return dayOf(r.occurred_at);
      case 'guardrail': return r.guardrails;
      case 'action': return Array.from(new Set(r.hits.map((h) => h.action)));
      case 'hit': return Array.from(new Set(r.hits.map((h) => `${h.guardrail}:${h.action}`)));
      case 'has_cost': return (r.cost ?? 0) > 0;
      case 'has_tokens': return r.tokens > 0;
      default: return (r as unknown as Record<string, unknown>)[k];
    }
  },
};

const BASE = '/admin/ai-guardrails';
export const WINDOW_DAYS = 90;   // the records the activity page and the entity load (newest first, capped server-side)
export const loadGuardEvents = cached(async (): Promise<GuardEvent[]> =>
  (await apiClient.get(`${BASE}/events`, { params: { days: WINDOW_DAYS } })).data?.items ?? [], 10_000);
export const guardApi = {
  get: () => apiClient.get<GuardSettingsResponse>(`${BASE}/settings`).then((r) => r.data),
  save: (settings: GuardSettings) => apiClient.put(`${BASE}/settings`, { settings }).then((r) => r.data),
  reset: () => apiClient.post(`${BASE}/settings/reset`).then((r) => r.data),
  test: (body: { text: string; output?: string | null; feature: string; settings?: GuardSettings }) =>
    apiClient.post<TestResult>(`${BASE}/test`, body).then((r) => r.data),
};
