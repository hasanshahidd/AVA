/** Pure helpers for editing the connector data config: connector bars (one per group) and the shares inside a connector, each adding up to 100. */
import type { TelConfig, TelField, TelGroup, TelItemCfg, TelSourceCfg, TelType } from '@/lib/interactive/telemetry';

export const num = 'w-[58px] rounded border border-slate-300 px-1.5 py-0.5 text-right text-[11.5px] tabular-nums disabled:bg-slate-50 disabled:text-slate-400';
export const clamp = (v: string, lo: number, hi: number) => Math.min(hi, Math.max(lo, Math.round(Number(v) || 0)));
/** The share a check or field starts with when ticked: the total then shows how much to rebalance. */
export const DEFAULT_TICK_SHARE = 10;

export const isHundred = (t: number) => Math.abs(t - 100) < 0.5;
const total = (vals: number[]) => Math.round(vals.reduce((s, v) => s + v, 0) * 100) / 100;

export const sourceCfg = (cfg: TelConfig, ck: string, src: string): TelSourceCfg => cfg.categories[ck]?.sources?.[src] ?? { share: 0, external_share: 0, items: {} };
/** Level 2: the ticked shares of one connector. */
export const sourceTotal = (cfg: TelConfig, ck: string, src: string) =>
  total(Object.values(sourceCfg(cfg, ck, src).items).filter((e) => e.enabled).map((e) => e.share));
export const GROUP_LABEL = { internal: 'internal assets', external: 'websites' } as const;
/** The bar a connector has for each group. */
export const SHARE_KEY = { internal: 'share', external: 'external_share' } as const;
const scoring = (types: TelType[], group: TelGroup) =>
  types.filter((t) => t.groups.includes(group)).flatMap((t) => t.sources.filter((s) => s.connected && s.scores !== false).map((s) => ({ t, s })));
/** Level 1: the bars of the connected connectors of one group. */
export const groupTotal = (cfg: TelConfig, types: TelType[], group: TelGroup) =>
  total(scoring(types, group).map(({ t, s }) => sourceCfg(cfg, t.key, s.key)[SHARE_KEY[group]] ?? 0));
export const groupConnected = (types: TelType[], group: TelGroup) => scoring(types, group).length > 0;

/** What blocks Save: each group's connected bars must be 100 (or all 0); a connector must be 100 unless nothing in it is counted (0). */
export function telProblems(cfg: TelConfig, types: TelType[]): string[] {
  const out: string[] = [];
  for (const g of ['internal', 'external'] as const) {
    const t = groupTotal(cfg, types, g);
    if (groupConnected(types, g) && t > 0 && !isHundred(t)) out.push(`Connector bars for ${GROUP_LABEL[g]} add up to ${t}%, not 100%`);
  }
  for (const ty of types) {
    for (const s of ty.sources.filter((x) => x.connected)) {
      const st = sourceTotal(cfg, ty.key, s.key);
      if (st > 0 && !isHundred(st)) out.push(`${ty.label} › ${s.label} adds up to ${st}%, not 100%`);
    }
  }
  return out;
}

/** One connector's bar for one group. */
export function withShare(cfg: TelConfig, ck: string, src: string, group: TelGroup, share: number): TelConfig {
  const cc = cfg.categories[ck];
  return { ...cfg, categories: { ...cfg.categories, [ck]: { ...cc, sources: { ...cc.sources, [src]: { ...sourceCfg(cfg, ck, src), [SHARE_KEY[group]]: share } } } } };
}

function withItems(cfg: TelConfig, ck: string, src: string, edit: (items: Record<string, TelItemCfg>) => void): TelConfig {
  const cc = cfg.categories[ck];
  const items = { ...sourceCfg(cfg, ck, src).items };
  edit(items);
  return { ...cfg, categories: { ...cfg.categories, [ck]: { ...cc, sources: { ...cc.sources, [src]: { ...sourceCfg(cfg, ck, src), items } } } } };
}

/** One check or field changed; a newly ticked one with no share gets DEFAULT_TICK_SHARE. */
export function withItem(cfg: TelConfig, ck: string, src: string, key: string, patch: Partial<TelItemCfg>): TelConfig {
  return withItems(cfg, ck, src, (items) => {
    const next = { ...(items[key] ?? { enabled: false, share: 0 }), ...patch };
    if (patch.enabled && !next.share) next.share = DEFAULT_TICK_SHARE;
    items[key] = next;
  });
}

/** These fields ticked (or unticked). An unticked field with no built-in rule and no rule set is dropped from the config. */
export function withTicks(cfg: TelConfig, ck: string, src: string, fields: TelField[], on: boolean): TelConfig {
  return withItems(cfg, ck, src, (items) => {
    for (const f of fields) {
      const cur = items[f.factor];
      if (on) {
        const next: TelItemCfg = { ...(cur ?? { share: 0 }), enabled: true, share: cur?.share || DEFAULT_TICK_SHARE };
        if (!f.builtin_rule) next.rule = cur?.rule ?? null;
        items[f.factor] = next;
      } else if (!f.builtin_rule && !cur?.rule) delete items[f.factor];
      else if (cur) items[f.factor] = { ...cur, enabled: false };
    }
  });
}

/** Every ticked check / field of one connector gets an equal whole-number share, adding up to exactly 100. */
export function splitEvenly(cfg: TelConfig, ck: string, src: string): TelConfig {
  return withItems(cfg, ck, src, (items) => {
    const on = Object.keys(items).filter((k) => items[k].enabled).sort();
    on.forEach((k, i) => { items[k] = { ...items[k], share: Math.floor(100 / on.length) + (i < 100 % on.length ? 1 : 0) }; });
  });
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
