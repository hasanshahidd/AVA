/**
 * Explore query -> the module register with the same filters ("Open in register", cross-page rule:
 * a filter chosen in search travels to the page it opens as ?f.*, where it shows as a chip).
 *
 * Only what the register can apply is translated; everything else is returned in `dropped` and the
 * button says so — a filter is never lost silently. When `dropped` is empty the register shows the
 * same records as Explore (checked on screen by idash-tools/flows/d-open.mjs).
 */
import { getEntity } from '@/components/interactive';
import type { Filters } from '@/lib/interactive/filters';
import type { Cond, QTree, SchemaEntity } from '@/lib/interactive/search-api';

type To = (c: Cond) => [string, string] | null;          // -> [register facet key, value] or null = cannot apply
const bool = (key: string): To => (c) => [key, (c.value === true) !== !!c.not ? '1' : '0'];
const list = (key: string): To => (c) => (c.op === 'eq' ? [key, String(c.value).split(',').map((v) => (c.not ? `!${v}` : v)).join(',')] : null);
const exact = (key: string): To => (c) => (c.op === 'eq' && !c.not ? [key, String(c.value)] : null);
/** an exact name -> the register's enum value (lower case); a value the list syntax would misread is not translated */
const name = (key: string): To => (c) => (c.op === 'eq' && !c.not && !/[,!]/.test(String(c.value)) ? [key, String(c.value).trim().toLowerCase()] : null);
/** whole-number comparisons -> the kit's inclusive range "min..max" */
const range = (key: string): To => (c) => {
  const n = Number(c.value);
  if (c.not || !Number.isInteger(n)) return null;
  const v = { eq: `${n}..${n}`, gte: `${n}..`, gt: `${n + 1}..`, lte: `..${n}`, lt: `..${n - 1}` }[c.op];
  return v ? [key, v] : null;
};

const MAP: Record<string, Record<string, To>> = {
  findings: {
    sev: list('severity'), kev: bool('kev'), exploit: bool('has_exploit'), age: range('age'), source: exact('source'), status: exact('status'),
    is: (c) => (c.not ? null : c.value === 'closed' ? ['state', 'closed'] : c.value === 'any' ? ['state', 'all'] : ['state', '']),   // open = the register default
  },
  assets: {
    crit: list('criticality'), kind: exact('asset_type'), scan: list('scan_mode'), exposed: bool('internet_facing'), id: exact('id'),
    dept: name('department'), team: name('team'), owner: name('owner'), location: name('location'), env: name('environment'),
  },
};

export type RegisterLink = { href: string; dropped: string[]; entity: string; filters: Filters };

export function registerLink(tree: QTree, ent: SchemaEntity): RegisterLink | null {
  const kit = ent.kit ? getEntity(ent.kit) : undefined;
  const map = MAP[ent.key];
  if (!kit?.implemented || !map) return null;
  const filters: Filters = {};
  const dropped: string[] = [];
  const label = (c: Cond) => ent.fields.find((f) => f.key === c.field)?.label ?? c.field;
  for (const c of tree.where) {
    const hit = map[c.field]?.(c);
    if (!hit || hit[0] in filters) dropped.push(label(c));
    else if (hit[1]) filters[hit[0]] = hit[1];
    else filters[hit[0]] = '';
  }
  for (const r of tree.relations) dropped.push(`${r.mode === 'have' ? 'has' : 'has no'} ${r.rel.replace(/_/g, ' ')}`);
  const clean: Filters = Object.fromEntries(Object.entries(filters).filter(([, v]) => v));
  // search counts every inventory row; the register defaults to managed hosts (sweep-only hosts hidden), so ask for all
  if (ent.key === 'assets') clean.scope = 'all';
  return { href: kit.toRegisterUrl(clean, { q: tree.q || undefined }), dropped, entity: kit.key, filters: clean };
}
