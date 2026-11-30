/**
 * The plain-language Filters of global search and Explore (GET /search/filters).
 *
 * The user picks record types and filter values; this file turns the picks into D's query language
 * (qualifiers for the palette, tree conditions for Explore) and back. The parser and the whitelist stay
 * the only judge of a query: nothing here is trusted by the backend.
 *
 *   picks = { types: ['findings'], f: { sev: 'critical,high', dept: 'Finance', kev: 'yes', age: '0..30' } }
 *   qualifiers(picks.f, cat)            -> 'sev:critical,high dept="Finance" kev:yes age>=0 age<=30'
 *   fromTree(tree, cat) / withFilter()  -> the same picks read from / written to an Explore tree
 *
 * Values: multi 'a,b' · single 'text' · bool 'yes' | 'no' · days 'lo..hi' (days ago, either end open).
 * Self-check: node src/lib/interactive/searchFilters.selfcheck.mjs
 */
import type { Cond, QTree } from './search-api';

export type FilterOption = { value: string; label: string; count: number };
export type FilterDef = {
  key: string; field: string; label: string; kind: 'multi' | 'single' | 'bool' | 'days'; prefix: string; home: string;
  counts: string;                         // what an option count counts, in words: "open findings"
  options: FilterOption[]; applies: string[]; reach: Record<string, string>;
};
export type TypeDef = { key: string; name: string; heading: string; meaning: string; total: number | null };
export type FilterCatalogue = { types: TypeDef[]; filters: FilterDef[] };
export type Picks = { types: string[]; f: Record<string, string> };
export const NO_PICKS: Picks = { types: [], f: {} };

const quote = (v: string) => `"${v.replace(/(["\\])/g, '\\$1')}"`;
export const days = (v: string): [string, string] => { const [lo = '', hi = ''] = v.split('..'); return [lo, hi]; };

/** The picked filters as qualifier text (what the palette appends to the typed words). */
export function qualifiers(f: Record<string, string>, cat: FilterCatalogue | undefined, only?: (d: FilterDef) => boolean): string {
  const out: string[] = [];
  for (const d of cat?.filters ?? []) {
    const v = f[d.key];
    if (!v || (only && !only(d))) continue;
    if (d.kind === 'days') { const [lo, hi] = days(v); if (lo) out.push(`${d.key}>=${lo}`); if (hi) out.push(`${d.key}<=${hi}`); continue; }
    if (d.prefix) out.push(d.prefix);
    out.push(d.kind === 'single' ? `${d.key}=${quote(v)}` : `${d.key}:${v}`);
  }
  return out.join(' ');
}

/** Does the filter apply to at least one of the picked types (no type picked = all types)? */
export const applies = (d: FilterDef, types: string[]) => !types.length || types.some((t) => d.applies.includes(t));
/** The picked (or all) types a filter cannot reach: they are left out of the results while it is set. */
export const leftOut = (d: FilterDef, cat: FilterCatalogue, types: string[]) =>
  cat.types.filter((t) => (!types.length || types.includes(t.key)) && !d.applies.includes(t.key));

const label = (d: FilterDef, v: string) => d.options.find((o) => o.value === v)?.label ?? v;
export const DAY_PRESETS: [string, string][] = [['0..7', 'Last 7 days'], ['0..30', 'Last 30 days'], ['0..90', 'Last 90 days'], ['91..', 'More than 90 days ago']];
/** A filter value in words: "Critical, High" · "Last 30 days" · "12 to 40 days ago". */
export function valueWords(d: FilterDef, v: string): string {
  if (d.kind === 'days') {
    const preset = DAY_PRESETS.find(([p]) => p === v);
    const [lo, hi] = days(v);
    return preset ? preset[1] : lo && hi ? `${lo} to ${hi} days ago` : lo ? `${lo} or more days ago` : `within ${hi} days`;
  }
  return (d.kind === 'multi' ? v.split(',') : [v]).map((x) => label(d, x)).join(', ');
}

// ---------------------------------------------------------------- Explore: picks <-> query tree

type Where = { where: Cond[] };
/** Where a filter lives in a tree of `entity`: the conditions list it reads/writes and the field name there. */
function place(tree: QTree, d: FilterDef): { own: boolean; rel?: string; field: string } | null {
  const reach = d.reach[tree.entity];
  if (!reach) return null;
  const target = reach === 'own' ? tree.entity : reach;
  return { own: reach === 'own', rel: reach === 'own' ? undefined : reach, field: target === d.home ? d.field : d.key };
}
const listOf = (tree: QTree, p: { own: boolean; rel?: string }): Where | undefined =>
  p.own ? tree : tree.relations.find((r) => r.rel === p.rel && r.mode === 'have');

/** The filter picks an Explore tree carries (only what the Filters panel itself can write). */
export function fromTree(tree: QTree, cat: FilterCatalogue): Record<string, string> {
  const out: Record<string, string> = {};
  for (const d of cat.filters) {
    const p = place(tree, d);
    const conds = (p && listOf(tree, p)?.where.filter((c) => c.field === p.field && !c.not)) || [];
    if (!conds.length) continue;
    if (d.kind === 'days') {
      const lo = conds.find((c) => c.op === 'gte')?.value, hi = conds.find((c) => c.op === 'lte')?.value;
      if (lo != null || hi != null) out[d.key] = `${lo ?? ''}..${hi ?? ''}`;
    } else {
      const c = conds.find((x) => x.op === 'eq');
      if (c) out[d.key] = d.kind === 'bool' ? (c.value ? 'yes' : 'no') : String(c.value);
    }
  }
  return out;
}

/** The tree with one filter set to `value` ('' removes it). Null when the filter cannot apply to the tree's type. */
export function withFilter(tree: QTree, d: FilterDef, value: string): QTree | null {
  const p = place(tree, d);
  if (!p) return null;
  const add: Cond[] = [];
  if (value && d.kind === 'days') {
    const [lo, hi] = days(value);
    if (lo) add.push({ field: p.field, op: 'gte', value: Number(lo), not: false });
    if (hi) add.push({ field: p.field, op: 'lte', value: Number(hi), not: false });
  } else if (value) {
    if (d.prefix) { const [k, v] = d.prefix.split(':'); add.push({ field: k, op: 'eq', value: v, not: false }); }
    add.push({ field: p.field, op: 'eq', value: d.kind === 'bool' ? value === 'yes' : value, not: false });
  }
  const drop = [p.field, ...(d.prefix ? [d.prefix.split(':')[0]] : [])];
  const next = (w: Cond[]) => [...w.filter((c) => !drop.includes(c.field)), ...add];
  if (p.own) return { ...tree, where: next(tree.where) };
  const has = tree.relations.some((r) => r.rel === p.rel && r.mode === 'have');
  const relations = (has ? tree.relations : [...tree.relations, { rel: p.rel!, mode: 'have' as const, where: [], q: '', relations: [] }])
    .map((r) => (r.rel === p.rel && r.mode === 'have' ? { ...r, where: next(r.where) } : r))
    .filter((r) => r.where.length || r.q || r.relations.length);
  return { ...tree, relations };
}

// ---------------------------------------------------------------- cross-level: a bar <-> global search

/** Register facet -> the global filter that means the same thing (findings and assets registers only). */
const yesNo = (v: string) => (v === '1' ? 'yes' : v === '0' ? 'no' : '');
const plain = (v: string) => (v.includes('!') ? '' : v);
// [global key, register value -> global value, optional global value -> register value (default: yes/no -> 1/0)]
type Carry = [string, (v: string) => string, ((v: string) => string)?];
const sideOf = (v: string) => (v === 'external' ? 'yes' : v === 'internal' ? 'no' : '');
const CARRY: Record<string, Record<string, Carry>> = {
  findings: { severity: ['sev', plain], kev: ['kev', yesNo], has_exploit: ['exploit', yesNo], age: ['age', (v) => (/^\d*\.\.\d*$/.test(v) ? v : '')], status: ['finding_status', plain], department: ['dept', plain], internet_facing: ['exposed', yesNo] },
  assets: { criticality: ['crit', plain], asset_type: ['assettype', plain], department: ['dept', plain], owner: ['owner', plain], internet_facing: ['exposed', yesNo] },
  // Risk Posture's page filter (entities/riskAssets): side external|internal, department lower-cased
  riskAssets: { criticality: ['crit', plain, (v) => v.toLowerCase()], side: ['exposed', sideOf, (v) => (v === 'yes' ? 'external' : v === 'no' ? 'internal' : '')], department: ['dept', plain, (v) => v.toLowerCase()] },
};
/** The register / page keys a bar's Filters can write for `entity` (what a dashboard bar owns in ?pf.*). */
export const carriedKeys = (entity: string) => Object.keys(CARRY[entity] ?? {});
/** The global filter keys that reach `entity` (the rest are listed as not available on that page). */
export const reachingKeys = (entity: string) => Object.values(CARRY[entity] ?? {}).map(([g]) => g);
/** A bar's filters as global-search picks; what has no global equivalent is named in `dropped`, never lost silently. */
export function carry(entity: string | undefined, filters: Record<string, string>, labelOf: (key: string) => string): { f: Record<string, string>; dropped: string[] } {
  const f: Record<string, string> = {}, dropped: string[] = [];
  for (const [k, v] of Object.entries(filters)) {
    const hit = entity ? CARRY[entity]?.[k] : undefined;
    const out = hit ? hit[1](v) : '';
    if (hit && out) f[hit[0]] = out; else dropped.push(labelOf(k));
  }
  return { f, dropped };
}
/** The reverse: global picks as the filters of the findings / assets register (`f.*`); the rest is `dropped`. */
export function registerFilters(entity: string, picks: Record<string, string>, cat: FilterCatalogue | undefined): { filters: Record<string, string>; dropped: string[] } {
  const filters: Record<string, string> = {}, dropped: string[] = [];
  const back = Object.entries(CARRY[entity] ?? {});
  for (const [k, v] of Object.entries(picks)) {
    const hit = back.find(([, [g]]) => g === k);
    if (!hit) { dropped.push(cat?.filters.find((d) => d.key === k)?.label ?? k); continue; }
    const conv = hit[1][2];
    filters[hit[0]] = conv ? conv(v) : v === 'yes' ? '1' : v === 'no' ? '0' : entity === 'assets' && (k === 'dept' || k === 'owner') ? v.toLowerCase() : v;
  }
  if (entity === 'assets') filters.scope = 'all';   // search counts every inventory row; the register hides sweep-only hosts unless asked
  return { filters, dropped };
}

export type EverywhereDetail = { q?: string; scope?: string; picks?: Picks; dropped?: string[]; from?: string };
/** Open the global palette with text, picks and the name of the bar it came from. */
export const openEverywhere = (detail: EverywhereDetail) => { window.dispatchEvent(new CustomEvent('idash:global-search', { cancelable: true, detail })); };
