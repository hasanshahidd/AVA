/**
 * Filter values and drill targets as plain URL-shaped strings — the one data model of the kit.
 *
 *   Filters = { severity: 'critical,high', age: '8..30', kev: '1', severity: '!info' }
 *     list   'a,b'      several values (OR)          enc.list / dec.list
 *     not    '!a,!b'    excluded values              dec.include / dec.exclude
 *     range  '8..30'    inclusive, either end open   enc.range / dec.range   ('..7', '91..')
 *     bool   '1' | '0'                               enc.bool / dec.bool
 *     text   anything else
 *
 *   Target = { entity, filters, title? }  <->  'findings:age=8..30;severity=critical~Optional title'
 *   (keys sorted, so the string is stable: it is the `data-drill` attribute and the `?drill=` item).
 *
 * Pure, no React. Self-check: node src/lib/interactive/filters.selfcheck.mjs
 */
export type Filters = Record<string, string>;
export type DrillTarget = { entity: string; filters: Filters; title?: string };
export type Range = { min?: number; max?: number };

const num = (s: string) => (s === '' || Number.isNaN(Number(s)) ? undefined : Number(s));

export const enc = {
  list: (items: (string | number)[]) => items.map(String).filter(Boolean).map((s) => s.replace(/,/g, '%2C')).join(','),
  range: (min?: number | null, max?: number | null) => `${min ?? ''}..${max ?? ''}`,
  bool: (b: boolean) => (b ? '1' : '0'),
};

export const dec = {
  list: (s?: string | null) => (s ? s.split(',').filter(Boolean).map((x) => x.replace(/%2C/gi, ',')) : []),
  include: (s?: string | null) => dec.list(s).filter((x) => !x.startsWith('!')),
  exclude: (s?: string | null) => dec.list(s).filter((x) => x.startsWith('!') && x.length > 1).map((x) => x.slice(1)),
  range: (s?: string | null): Range | null => {
    const m = /^(-?[\d.]*)\.\.(-?[\d.]*)$/.exec(s ?? '');
    return m ? { min: num(m[1]), max: num(m[2]) } : null;
  },
  bool: (s?: string | null) => (s == null || s === '' ? null : s === '1' || s === 'true'),
};

/** Drop empty values and sort keys — the canonical form (stable cache keys, stable data-drill). */
export function clean(f: Filters | undefined | null): Filters {
  const out: Filters = {};
  for (const k of Object.keys(f ?? {}).sort()) if (f![k] != null && f![k] !== '') out[k] = String(f![k]);
  return out;
}
/** `over` wins per key. A drill target = page filters overridden by the clicked datum. */
export const merge = (base: Filters, over: Filters): Filters => clean({ ...base, ...over });
export const without = (f: Filters, keys: string[]): Filters => clean(Object.fromEntries(Object.entries(f).filter(([k]) => !keys.includes(k))));
export const sameFilters = (a: Filters, b: Filters) => JSON.stringify(clean(a)) === JSON.stringify(clean(b));

/**
 * Ctrl/Shift+click. Keys in `multiKeys` (enum facets) add/remove the value in the key's list, so several
 * values can be selected; every other key (range, bool, text) is set, or cleared when already set to it.
 */
export function toggle(f: Filters, datum: Filters, multiKeys: string[] = []): Filters {
  const keys = Object.keys(datum);
  // a datum may carry several values of an enum key ('critical,high'): they toggle together
  const allOn = keys.every((k) => (multiKeys.includes(k) ? dec.list(datum[k]).every((v) => dec.include(f[k]).includes(v)) : f[k] === datum[k]));
  const out = { ...f };
  for (const k of keys) {
    if (!multiKeys.includes(k)) { if (allOn) delete out[k]; else out[k] = datum[k]; continue; }
    const vals = dec.list(datum[k]);
    const cur = dec.list(f[k]).filter((x) => !vals.includes(x) && !vals.includes(x.replace(/^!/, '')));
    out[k] = enc.list(allOn ? cur : [...cur, ...vals]);
  }
  return clean(out);
}

/** "Exclude this": enum -> add '!value'; bool -> the opposite value. */
export function exclude(f: Filters, key: string, value: string, isBool = false): Filters {
  if (isBool) return clean({ ...f, [key]: value === '1' ? '0' : '1' });
  const cur = dec.list(f[key]).filter((x) => x !== value && x !== `!${value}`);
  return clean({ ...f, [key]: enc.list([...cur, `!${value}`]) });
}

/**
 * How a datum relates to the active filters: 'selected' (every one of its keys is filtered to it),
 * 'dimmed' (one of its keys is filtered to something else), or null (untouched, or only partly pinned —
 * e.g. the cells of a selected grid row).
 */
export function selection(f: Filters, datum: Filters, multiKeys: string[] = []): 'selected' | 'dimmed' | null {
  const all = Object.keys(datum);
  const keys = all.filter((k) => f[k] != null);
  if (!keys.length) return null;
  const on = (k: string) => {
    if (!multiKeys.includes(k)) return f[k] === datum[k];
    const inc = dec.include(f[k]), vals = dec.list(datum[k]);
    return inc.length ? vals.every((v) => inc.includes(v)) : !vals.some((v) => dec.exclude(f[k]).includes(v));
  };
  if (!keys.every(on)) return 'dimmed';
  // an exclude-only filter ("not Info") selects nothing in particular
  const pinned = keys.every((k) => !multiKeys.includes(k) || dec.include(f[k]).length > 0);
  return keys.length === all.length && pinned ? 'selected' : null;
}

// Only the target separators ('~' ';' '|' '=') and '%' are escaped here; the query string does the rest,
// so a title reads `Open+findings+on+web-01` in the address bar instead of a double-escaped blob.
const escV = (v: string) => v.replace(/[%~;|=]/g, (c) => `%${c.charCodeAt(0).toString(16).toUpperCase()}`);
const unV = (v: string) => { try { return decodeURIComponent(v); } catch { return v; } };

export function encodeTarget(t: DrillTarget): string {
  const f = clean(t.filters);
  const body = Object.keys(f).map((k) => `${escV(k)}=${escV(f[k])}`).join(';');
  return `${t.entity}:${body}${t.title ? `~${escV(t.title)}` : ''}`;
}
export function parseTarget(s: string): DrillTarget | null {
  const m = /^([A-Za-z][\w-]*):([^~]*)(?:~(.*))?$/.exec(s);
  if (!m) return null;
  const filters: Filters = {};
  for (const pair of m[2].split(';')) {
    const i = pair.indexOf('=');
    if (i > 0) filters[unV(pair.slice(0, i))] = unV(pair.slice(i + 1));
  }
  return { entity: m[1], filters: clean(filters), ...(m[3] ? { title: unV(m[3]) } : {}) };
}
export const encodeStack = (stack: DrillTarget[]) => stack.map(encodeTarget).join('|');
export const parseStack = (s?: string | null): DrillTarget[] =>
  (s ? s.split('|').map(parseTarget).filter((t): t is DrillTarget => !!t) : []);

/** Read / write one namespace of filters in a query string: `?pf.severity=critical&pf.age=8..30`. */
export function readNs(params: URLSearchParams, ns: string): Filters {
  const out: Filters = {};
  const p = `${ns}.`;
  params.forEach((v, k) => { if (k.startsWith(p) && v !== '') out[k.slice(p.length)] = v; });
  return clean(out);
}
export function writeNs(params: URLSearchParams, ns: string, filters: Filters): URLSearchParams {
  const p = `${ns}.`;
  Array.from(params.keys()).filter((k) => k.startsWith(p)).forEach((k) => params.delete(k));
  const f = clean(filters);
  for (const k of Object.keys(f)) params.set(p + k, f[k]);
  return params;
}
/** URLSearchParams -> '?a=1' with ',', '!', ':' and ';' left readable ('' when empty). */
export const qs = (params: URLSearchParams) => {
  const s = params.toString().replace(/%2C/g, ',').replace(/%21/g, '!').replace(/%3A/g, ':').replace(/%3B/g, ';').replace(/%7C/g, '|');
  return s ? `?${s}` : '';
};
