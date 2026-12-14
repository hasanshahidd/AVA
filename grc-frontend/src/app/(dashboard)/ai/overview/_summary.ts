/** The AI Overview's own reads: GET /ai-observability/summary (usage, one range), the open findings behind
 *  "Needs your attention" (GET /ai-observability/evidence). */
import apiClient from '@/lib/api';
import type { Range, RuleHit, RuleKey } from '../observability/_api';

/** Usage from turns and the rule hits in the range; counts of distinct sessions, people (the PC account, else the
 *  app's hashed user), PCs and apps. Gateway traffic is not in it. */
export type UsageCounts = { sessions: number; people: number; pcs: number; apps: number; turns: number; tokens: number;
  cost_usd: number; unpriced_turns: number; rule_hits: number; last_day: string | null };
export type UsageSummary = {
  range: Range; from: string; to: string; totals: UsageCounts; previous: UsageCounts;
  apps: (UsageCounts & { key: string; name: string })[];
  people: (UsageCounts & { person: string })[]; people_total: number; sessions_without_person: number;
  pcs: (UsageCounts & { host_asset_id: number; host_name: string | null })[]; pcs_total: number;
  rules: { rule: RuleKey; severity: string; count: number }[];
  days: { day: string; turns: number; tokens: number; cost_usd: number; rule_hits: number;
    by_app: Record<string, { turns: number; tokens: number; cost_usd: number }> }[];
  models: { model: string | null; turns: number; tokens: number; cost_usd: number; unpriced_turns: number }[];
  open_findings: { total: number; by_rule: Partial<Record<RuleKey, number>> };
};
export const getSummary = async (range: Range) => (await apiClient.get<UsageSummary>('/ai-observability/summary', { params: { range } })).data;
export const summaryKey = (r: Range) => ['ai-obs', 'summary', r] as const;

/** Rule hits with their finding (metadata only, never captured text); the drawer folds them per finding. */
export type Evidence = { rows: RuleHit[]; total: number; by_rule: Record<string, number> };
export const EVIDENCE_RANGE = '90d';      // the longest the evidence endpoint reads
export const getEvidence = async (rule?: RuleKey) =>
  (await apiClient.get<Evidence>('/ai-observability/evidence', { params: { range: EVIDENCE_RANGE, rule } })).data;

