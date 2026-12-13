/** Pure helpers for editing the connector telemetry config (moved from the old Tune risk weights popup). */
import type { TelConfig, TelField } from '@/lib/interactive/telemetry';

export const num = 'w-[58px] rounded border border-slate-300 px-1.5 py-0.5 text-right text-[11.5px] tabular-nums disabled:bg-slate-50 disabled:text-slate-400';
export const clamp = (v: string, lo: number, hi: number) => Math.min(hi, Math.max(lo, Math.round(Number(v) || 0)));
export const DEFAULT_FIELD_WEIGHT = 20;
export const FULL_CONNECTOR_WEIGHT = 100;

/** The config with these fields ticked (or unticked) in one category. */
export function withTicks(cfg: TelConfig, ck: string, fields: TelField[], on: boolean): TelConfig {
  const cc = cfg.categories[ck];
  const factors = { ...cc.factors };
  const custom = { ...(cc.custom_factors ?? {}) };
  for (const f of fields) {
    if (f.builtin_rule) {
      if (factors[f.factor]) factors[f.factor] = { ...factors[f.factor], enabled: on };
      continue;
    }
    const cur = custom[f.factor];
    if (on) custom[f.factor] = { ...cur, enabled: true, weight: cur?.weight ?? DEFAULT_FIELD_WEIGHT, rule: cur?.rule ?? null };
    else if (cur?.rule) custom[f.factor] = { ...cur, enabled: false };
    else delete custom[f.factor];   // nothing to keep: an unticked field with no rule is simply not listed
  }
  return { ...cfg, categories: { ...cfg.categories, [ck]: { ...cc, factors, custom_factors: custom } } };
}

export const connectorWeight = (cfg: TelConfig, ck: string, provider: string) =>
  cfg.categories[ck]?.connectors?.[provider]?.weight ?? FULL_CONNECTOR_WEIGHT;

/** The config with one connector's weight set; 100 (the default) is written as "not in the map". */
export function withConnectorWeight(cfg: TelConfig, ck: string, provider: string, weight: number): TelConfig {
  const cc = cfg.categories[ck];
  const connectors = { ...(cc.connectors ?? {}) };
  if (weight === FULL_CONNECTOR_WEIGHT) delete connectors[provider];
  else connectors[provider] = { weight };
  // keep the saved shape (no map) when nothing is set, so an edit undone reads as no change
  const next = { ...cc, connectors: Object.keys(connectors).length || cc.connectors ? connectors : undefined };
  return { ...cfg, categories: { ...cfg.categories, [ck]: next } };
}

/** How many leaf values differ between two JSON-like values (the "N unsaved changes" count). */
export function countDiff(a: unknown, b: unknown): number {
  const obj = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v);
  if (obj(a) && obj(b)) {
    const keys = new Set([...Object.keys(a), ...Object.keys(b)]);
    let n = 0;
    keys.forEach((k) => { n += countDiff(a[k], b[k]); });
    return n;
  }
  if (a === undefined && b === undefined) return 0;
  return JSON.stringify(a) === JSON.stringify(b) ? 0 : 1;
}

/** The server's error detail, or a fallback sentence. */
export const errText = (e: unknown, fallback: string) => {
  const r = (e as { response?: { status?: number; data?: { detail?: unknown } } })?.response;
  if (r?.status === 403) return 'You need Administration rights to change risk scoring.';
  return typeof r?.data?.detail === 'string' ? r.data.detail : fallback;
};
