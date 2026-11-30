/**
 * localEntity — build an EntityDef for a SMALL list that is loaded whole and filtered / sorted / grouped /
 * paged in the browser (pentest runs, advisories, agents, connectors, saved reports).
 *
 * One function decides which rows match (`applyLocal`), and the pages that show tiles import the same
 * function, so a tile number, its drawer total and its register total cannot drift apart.
 *
 * Facet semantics: enum = csv list, `!` excludes, case-insensitive, empty value is `none`;
 * bool = 1/0; range = inclusive `min..max` on a number (a row with no value never matches a range);
 * text = substring.
 *
 * shortcut: everything is in memory, fine up to a few thousand rows; move server-side beyond that.
 */
import { dec, type Filters } from './filters';
import { matches } from './mark';
import { registerUrl } from './entities/describe';
import type { Column, EntityDef, EntityKey, Facet, GroupBy, GroupCount } from './entities/types';

export type LocalGet<Row> = {
  /** value of a row for a facet / group key: string for enum, boolean for bool, number for range */
  value: (row: Row, key: string) => unknown;
  /** text of a row for a search field */
  text: (row: Row, field: string) => unknown;
  fields: string[];
};

const norm = (v: unknown) => String(v ?? '').toLowerCase() || 'none';

export function applyLocal<Row>(rows: Row[], filters: Filters, facets: Facet[], get: LocalGet<Row>, q = '', matchOn: string[] = []): Row[] {
  // the page search (?pf.q / ?pf.match) rides in the filters: tiles and their drawers count it the same way
  if (!q && filters.q) { q = filters.q; if (!matchOn.length) matchOn = dec.list(filters.match); }
  const fields = matchOn.length ? matchOn : get.fields;
  const tests = Object.entries(filters).map(([key, raw]) => {
    const type = facets.find((f) => f.key === key)?.type;
    // a key this entity has no facet for cannot be applied: it is ignored here and the register says so
    if (!type) return () => true;
    if (type === 'bool') { const want = dec.bool(raw); return (r: Row) => want == null || !!get.value(r, key) === want; }
    if (type === 'range') {
      const g = dec.range(raw);
      return (r: Row) => { const v = get.value(r, key); return !g || (v != null && (g.min == null || Number(v) >= g.min) && (g.max == null || Number(v) <= g.max)); };
    }
    if (type === 'enum') {
      const inc = dec.include(raw).map((x) => x.toLowerCase()), exc = dec.exclude(raw).map((x) => x.toLowerCase());
      // a row may carry several values for one key (e.g. the CVEs of an advisory): any-of semantics
      return (r: Row) => { const v = get.value(r, key); const xs = Array.isArray(v) ? v.map(norm) : [norm(v)]; return (!inc.length || xs.some((x) => inc.includes(x))) && !xs.some((x) => exc.includes(x)); };
    }
    // several values picked in the "+ Filter" list are OR-ed
    const f = facets.find((x) => x.key === key);
    const parts = raw.includes(f?.sep ?? ',') && !f?.free ? raw.split(f?.sep ?? ',').map((x) => x.trim()).filter(Boolean) : [raw];
    return (r: Row) => parts.some((p) => matches(p, String(get.value(r, key) ?? '')));
  });
  return rows.filter((r) => tests.every((t) => t(r)) && matches(q, ...fields.map((f) => String(get.text(r, f) ?? ''))));
}

export function localEntity<Row>(cfg: {
  key: EntityKey; label: string; plural: string; registerPath: string; registerExtra?: Record<string, string>;
  load: () => Promise<Row[]>;
  facets: Facet[]; get: LocalGet<Row>;
  columns: Column<Row>[]; rowKey: EntityDef<Row>['rowKey']; rowHref?: EntityDef<Row>['rowHref']; rowDrill?: EntityDef<Row>['rowDrill'];
  groupBys: GroupBy[]; searchFields: { key: string; label: string }[];
  sorts: Record<string, (a: Row, b: Row) => number>; defaultSort?: string;
  groupLabel?: (key: string, groupBy: string) => string;
  title?: EntityDef<Row>['title'];
}): EntityDef<Row> {
  const label = (key: string, by: string) => {
    if (cfg.groupLabel) return cfg.groupLabel(key, by);
    const f = cfg.facets.find((x) => x.key === by);
    if (f?.type === 'bool') return key === '1' ? (f.trueLabel ?? f.label) : (f.falseLabel ?? `Not ${f.label.toLowerCase()}`);
    return f?.options?.find((o) => o.value === key)?.label ?? (key === 'none' ? 'Not set' : key.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase()));
  };
  return {
    key: cfg.key, label: cfg.label, plural: cfg.plural, implemented: true,
    registerPath: cfg.registerPath,
    toRegisterUrl: (f, o) => registerUrl(cfg.registerPath, f, o, cfg.registerExtra),
    fetch: async (f, o) => {
      let rows = applyLocal(await cfg.load(), f, cfg.facets, cfg.get, o.q, o.matchOn);
      const s = o.sort ?? cfg.defaultSort ?? '';
      const cmp = cfg.sorts[s.replace(/^-/, '')];
      if (cmp) rows = [...rows].sort((a, b) => cmp(a, b) * (s.startsWith('-') ? -1 : 1));
      return { rows: rows.slice(o.skip, o.skip + o.limit), total: rows.length };
    },
    groups: async (f, by, o) => {
      const facet = cfg.facets.find((x) => x.key === by);
      const out = new Map<string, GroupCount>();
      for (const r of applyLocal(await cfg.load(), f, cfg.facets, cfg.get, o?.q, o?.matchOn)) {
        const v = cfg.get.value(r, by);
        for (const key of facet?.type === 'bool' ? [v ? '1' : '0'] : Array.isArray(v) ? v.map(norm) : [norm(v)]) {
          out.set(key, { key, label: label(key, by), count: (out.get(key)?.count ?? 0) + 1 });
        }
      }
      return Array.from(out.values()).sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
    },
    columns: cfg.columns, rowKey: cfg.rowKey, rowHref: cfg.rowHref, rowDrill: cfg.rowDrill,
    facets: cfg.facets, groupBys: cfg.groupBys, searchFields: cfg.searchFields, defaultSort: cfg.defaultSort, title: cfg.title,
  };
}

/** A promise cache with a short life, so several tiles and the drawer share one request. */
export function cached<T>(load: () => Promise<T>, ms = 15_000): () => Promise<T> {
  let hit: { at: number; p: Promise<T> } | null = null;
  return () => {
    if (!hit || Date.now() - hit.at > ms) {
      const p = load();
      p.catch(() => { hit = null; });
      hit = { at: Date.now(), p };
    }
    return hit.p;
  };
}

/** The "+ Filter" picker's value counts over rows already in memory, with applyLocal's own test (count = rows after picking). */
export function localCounterOf<Row>(id: string, rows: Row[], s: { q: string; matchOn: string[] }, facets: Facet[], get: LocalGet<Row>) {
  return {
    id: `${id}|${rows.length}|${s.q}|${s.matchOn.join(',')}`,
    total: async (f: Filters) => applyLocal(rows, f, facets, get, s.q, s.matchOn).length,
    values: async (k: string, f: Filters): Promise<GroupCount[]> => {
      const facet = facets.find((x) => x.key === k);
      const out = new Map<string, GroupCount>();
      for (const r of applyLocal(rows, f, facets, get, s.q, s.matchOn)) {
        const v = get.value(r, k);
        for (const key of facet?.type === 'bool' ? [v ? '1' : '0'] : Array.isArray(v) ? v.map(norm) : [norm(v)]) {
          const label = facet?.type === 'bool' ? (key === '1' ? facet.trueLabel ?? 'Yes' : facet.falseLabel ?? 'No') : facet?.options?.find((o) => o.value.toLowerCase() === key)?.label ?? (key === 'none' ? 'Not set' : key);
          out.set(key, { key, label, count: (out.get(key)?.count ?? 0) + 1 });
        }
      }
      return Array.from(out.values()).sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
    },
  };
}
