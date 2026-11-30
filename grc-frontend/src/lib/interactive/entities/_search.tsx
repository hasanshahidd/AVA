/**
 * searchEntity — an entity answered by the search engine (POST /search/explore): installed packages, services.
 *
 * Filter keys: `query` = the Explore query that lists the records (what a relation chip carries, so the
 * drawer total IS the chip's count: same query, same engine) · `asset` = installed on / running on these
 * asset ids. "Open in register" opens the same query in Explore (these records have no register page).
 */
import { explore, exploreHref, type Hit, type SchemaEntity } from '../search-api';
import type { Filters } from '../filters';
import { Num, Two } from './_cShared';
import type { EntityDef, EntityKey } from './types';

/** the drawer's search box adds plain words; query syntax characters are dropped so it can never break the parse */
const plain = (q?: string) => (q ?? '').replace(/[():"<>=\\]/g, ' ').trim();

export function searchEntity(cfg: { key: EntityKey; type: string; label: string; plural: string; second: string }): EntityDef<Hit> {
  const text = (f: Filters, q?: string) => [
    f.query || `type:${cfg.type}`,
    ...(f.asset ? f.asset.split(',').filter((x) => /^\d+$/.test(x)).map((id) => `has:assets(id=${id})`) : []),
    plain(q),
  ].filter(Boolean).join(' ');
  const assets = (r: Hit) => r.relations.find((x) => x.rel === 'assets')?.count ?? 0;
  return {
    key: cfg.key, label: cfg.label, plural: cfg.plural, implemented: true,
    registerPath: '/search',
    toRegisterUrl: (f, o) => exploreHref(text(f, o?.q)),
    fetch: async (f, o) => {
      const r = await explore({ q: text(f, o.q), skip: o.skip, limit: o.limit, sort: o.sort, extras: false });
      return { rows: r.rows, total: r.total };
    },
    rowKey: (r) => String(r.id),
    rowHref: (r) => r.href,
    columns: [
      { key: 'title', label: cfg.label.replace(/^./, (c) => c.toUpperCase()), sort: 'title', text: (r) => r.title, render: (r, { q }) => <Two a={r.title} b={r.subtitle} q={q} /> },
      { key: 'second', label: cfg.second, width: 150, text: (r) => r.subtitle, render: (r) => <span className="text-[#334155]">{r.subtitle || '—'}</span> },
      { key: 'assets', label: 'Assets', width: 60, align: 'right', sort: 'assets', text: (r) => String(assets(r)), render: (r) => <Num n={assets(r)} /> },
    ],
    facets: [{ key: 'query', label: 'Search', type: 'text', pick: false }, { key: 'asset', label: 'Asset', type: 'enum' }],
    groupBys: [], searchFields: [],
    title: (f) => `${cfg.plural.replace(/^./, (c) => c.toUpperCase())}${f.asset ? ` · asset #${f.asset}` : ''}`,
  };
}

/**
 * The records of an Explore query as an entity (filters = { query }), so the Explore page downloads and
 * prints through the kit like every tile: every matching row, the header block, the progress toast.
 * Columns = what the result table shows: name, detail, the entity's columns, the relation counts.
 */
export function exploreEntity(ent: SchemaEntity, sort?: string): EntityDef<Hit> {
  const rel = (r: Hit, k: string) => r.relations.find((x) => x.rel === k)?.count ?? 0;
  const cell = (r: Hit, k: string) => String(r.cells?.[k] ?? '');
  return {
    ...searchEntity({ key: 'packages', type: ent.key, label: ent.label, plural: ent.plural, second: 'Detail' }),
    defaultSort: sort || undefined,
    title: () => ent.plural.replace(/^./, (c) => c.toUpperCase()),
    columns: [
      { key: 'title', label: 'Name', text: (r) => r.title, render: (r) => r.title },
      { key: 'detail', label: 'Detail', text: (r) => r.subtitle, render: (r) => r.subtitle },
      ...ent.columns.map((c) => ({ key: c.key, label: c.label, text: (r: Hit) => cell(r, c.key), render: (r: Hit) => cell(r, c.key) })),
      ...ent.relations.map((c) => ({ key: `rel_${c.key}`, label: c.label.replace(/^./, (x) => x.toUpperCase()), align: 'right' as const, text: (r: Hit) => String(rel(r, c.key)), render: (r: Hit) => rel(r, c.key) })),
    ],
  };
}
