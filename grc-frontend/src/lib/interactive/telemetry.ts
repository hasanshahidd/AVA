/**
 * Connector telemetry in the risk score: API calls and the shapes of /risk-posture/telemetry/*
 * (backend/grc/modules/risk_posture/telemetry.py; docs/interactive/RISK-TELEMETRY.md).
 */
import apiClient from '@/lib/api';

export type TelState = 'measured' | 'stale' | 'not_measured';
export const TEL_STATES: TelState[] = ['measured', 'stale', 'not_measured'];
export const TEL_STATE: Record<TelState, { label: string; c: string; ink: string; bg: string }> = {
  measured: { label: 'Measured', c: '#047857', ink: '#047857', bg: '#E7F5EE' },
  stale: { label: 'Stale', c: '#F59E0B', ink: '#92400E', bg: '#FEF4E4' },
  not_measured: { label: 'Not measured', c: '#94A3B8', ink: '#475569', bg: '#F1F5F9' },
};

/** An admin-ticked connector field's rule (backend risk_posture/custom_fields.py): each gives risk 0 or 1. */
export type TelRule = { when: boolean } | { values: string[]; mode: 'in' | 'not_in' } | { empty: true } | { above: number } | { below: number } | { older_than_days: number } | { past: true };
/** One check or field of one connector: ticked or not, its share of that connector (the ticked shares add up to 100),
    and for a field without a built-in rule the admin's own `rule` (no rule = not counted yet). */
export type TelItemCfg = { enabled: boolean; share: number; rule?: TelRule | null };
/** `share`: this connector's one bar. It counts on any asset the connector reports; the connected connectors' bars add up to 100. */
export type TelSourceCfg = { share: number; items: Record<string, TelItemCfg> };
/** `sources`: per connector key (a provider). */
export type TelCategoryCfg = { fresh_days: number; sources: Record<string, TelSourceCfg> };
/** `weight`: the most connector data can add, as a % of the gap between the main score and 100. */
/** weight = how much connector data can add to an internal asset (% of the gap to 100); external_weight = the same for websites */
/** The four parent bars: internal_weight (Internal assets), easm_weight (EASM websites), weight (Connector data), ai_weight (AI governance). */
export type TelConfig = { version: number; enabled: boolean; weight: number; internal_weight: number; easm_weight: number; ai_weight: number; categories: Record<string, TelCategoryCfg> };
export type TelCheck = { key: string; label: string; points: string; source: string; default_enabled: boolean };
/** A box on the admin page: every connector of a type; only a connected one can be opened and set. */
/** scores false = the connector puts nothing on an asset (transcription, a ticketing tool without asset fields): listed, never a bar */
/** builtin = CAIVA's own reading (AI usage), not a connector to add */
export type TelSource = { key: string; label: string; added: boolean; connected: boolean; checks: TelCheck[]; scores?: false; builtin?: boolean };
export type TelType = { key: string; label: string; fresh_days: number; sources: TelSource[]; scores?: false };
export type TelCatalog = Record<string, { label: string; providers?: { provider: string; label: string }[]; factors: Record<string, { label: string; source: string; points: string }> }>;

/** One factor on one asset, as GET /risk-posture/asset/{id} returns it in `telemetry.factors`. */
export type TelFactor = {
  key: string; category: string; category_label: string; factor: string; label: string; source: string; rule: string;
  fresh_days: number; enabled: boolean; state: TelState; score: number | null; value: string | null; count: number | null;
  providers: string[]; provider_labels: string[]; connections: string[]; last_seen: string | null; telemetry_points: number; points: number;
  /** the connector this row belongs to, its share inside that connector and the connector's own share (its bar) */
  connector: string; connector_label: string; share: number; connector_share: number;
};
export type AssetTelemetryData = {
  score: number; known: boolean; state: TelState; by_category: Record<string, TelState>; factors: TelFactor[];
  enabled: boolean; weight: number; label: string; counted: boolean;
  /** final = base_score + uplift; uplift = (100 - base_score) x rate, rate = (C x connector_score + A x ai_score) / (M + C + A)
   *  over the blocks with data here (the four weights of Risk scoring); factors[].points sum to the uplift */
  base_score: number | null; uplift: number;
  rate?: number; connector_score?: number; ai_score?: number; main_weight?: number; connector_weight?: number; ai_weight?: number;
};

export type TelAssetRow = {
  id: number; name: string; host_name?: string | null; asset_type?: string | null; criticality?: string | null; is_external: boolean;
  state: TelState; known: boolean; score: number | null; by_category: Record<string, TelState>; last_seen: string | null;
  factors: Pick<TelFactor, 'key' | 'category' | 'factor' | 'label' | 'state' | 'enabled' | 'score' | 'value' | 'count' | 'telemetry_points' | 'providers' | 'provider_labels' | 'last_seen'>[];
};
export type TelRecord = {
  key: string; category: string; category_label: string; provider: string; provider_label: string; connection: string; kind: string;
  title: string; severity: string | null; host: string | null; user: string | null; asset_id: number | null; asset_name: string | null;
  matched: boolean; scored: boolean; fresh: boolean; observed_at: string | null; factors: string[];
};
export type TelCategory = {
  key: string; label: string; enabled: boolean; share: number; fresh_days: number; providers: { provider: string; label: string }[];
  connections: { id: number; name: string; provider: string; status: string; is_active: boolean; last_sync_at: string | null }[];
  records: number; records_matched: number; measured: number; stale: number; not_measured: number;
};
export type TelSummary = {
  config: TelConfig; catalog: TelCatalog; totals: { assets: number; measured: number; stale: number; not_measured: number };
  categories: TelCategory[]; drivers: { key: string; category: string; category_label: string; factor: string; label: string; assets: number; avg_points: number }[];
  assets: TelAssetRow[]; records: TelRecord[];
};
/** GET /risk-posture/telemetry/fields: every connector the tenant added, with all its template fields. */
export type TelField = { key: string; label: string; type: string; builtin_rule: boolean; factor: string; rule_words: string | null; weight: number; seen_values: string[]; assets_with_value?: number;
  /** an asset carrying this field, to open its value on */ example_asset?: TelAssetRef | null };
export type TelAssetRef = { id: number; name: string };
export type TelFieldProvider = { provider: string; label: string; category: string; connected: boolean; fields: TelField[]; assets_reported?: number; category_label?: string; example_assets?: TelAssetRef[] };
export type TelCountedFactor = Pick<TelFactor, 'key' | 'label' | 'category_label' | 'connector_label' | 'provider_labels' | 'value' | 'score' | 'points' | 'share' | 'connector_share'>;

/** Factors grouped by the connector (or source) they come from, with each group's subtotal in points. */
export function groupByConnector<T extends Pick<TelFactor, 'label' | 'category_label' | 'provider_labels' | 'points'>>(factors: T[]) {
  const groups = new Map<string, { label: string; points: number; factors: (T & { short: string })[] }>();
  for (const f of factors) {
    const label = f.provider_labels.join(', ') || f.category_label;
    const g = groups.get(label) ?? { label, points: 0, factors: [] };
    g.points = Math.round((g.points + (f.points || 0)) * 10) / 10;
    g.factors.push({ ...f, short: f.label.startsWith(label + ': ') ? f.label.slice(label.length + 2) : f.label });
    groups.set(label, g);
  }
  return Array.from(groups.values());
}

export type TelPreviewRow = {
  id: number; name: string; base_score: number | null; telemetry_state: TelState; is_external: boolean;
  current: { score: number | null; band: string | null; telemetry_points: number | null };
  /** connector_score: the asset's connector score 0-100 (null = no connector reports it) */
  proposed: { score: number | null; band: string | null; telemetry_points: number | null; factors?: TelCountedFactor[]; connector_score?: number | null };
  delta: number | null;
};

let cache: { at: number; data: Promise<TelSummary> } | null = null;
/** One shared 30 s copy: the card's numbers and both entities' drawers read the same rows. */
export function loadTelemetry(): Promise<TelSummary> {
  if (!cache || Date.now() - cache.at > 30_000) {
    const data = apiClient.get('/risk-posture/telemetry/summary').then((r) => r.data as TelSummary);
    data.catch(() => { cache = null; });
    cache = { at: Date.now(), data };
  }
  return cache.data;
}
export const bustTelemetry = () => { cache = null; };

export const telemetryApi = {
  config: () => apiClient.get('/risk-posture/telemetry/config').then((r) => r.data as { config: TelConfig; defaults: TelConfig; is_custom: boolean; migrated: boolean; can_edit: boolean; types: TelType[] }),
  save: (config: TelConfig) => apiClient.put('/risk-posture/telemetry/config', { config }).then((r) => r.data as { config: TelConfig }),
  fields: () => apiClient.get('/risk-posture/telemetry/fields').then((r) => r.data as { providers: TelFieldProvider[] }),
  preview: (config: TelConfig, assetIds?: number[]) => apiClient.post('/risk-posture/telemetry/preview', { config, asset_ids: assetIds }).then((r) => r.data as { assets: TelPreviewRow[] }),
};
