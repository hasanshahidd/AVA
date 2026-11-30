/**
 * users — user accounts, as GET /admin/users returns them (needs admin:users:view).
 *
 * Filter keys: active (bool) · department (list) · role (text, contains) · never (bool: never signed in).
 * shortcut: the whole list is loaded once (cached 30 s) and filtered here, GET /admin/users has no
 * search or paging params. Move server-side past a few thousand accounts.
 */
import apiClient from '@/lib/api';
import { dec, type Filters } from '../filters';
import { Mark, matches } from '../mark';
import { registerUrl } from './describe';
import type { EntityDef, Facet, GroupCount } from './types';

export type UserRow = {
  id: number; username: string; email: string; display_name: string; department?: string | null; designation?: string | null;
  is_active: boolean; last_login: string | null; roles: { id: number; name: string }[];
};

let cache: { at: number; rows: Promise<UserRow[]> } | null = null;
function loadAll(): Promise<UserRow[]> {
  if (!cache || Date.now() - cache.at > 30_000) {
    const rows = apiClient.get('/admin/users').then((r) => (r.data ?? []) as UserRow[]);
    rows.catch(() => { cache = null; });
    cache = { at: Date.now(), rows };
  }
  return cache.rows;
}

const FACETS: Facet[] = [
  { key: 'active', label: 'Status', type: 'bool', trueLabel: 'Active users', falseLabel: 'Inactive users' },
  { key: 'department', label: 'Department', type: 'enum' },
  { key: 'role', label: 'Role (contains)', type: 'text', free: true },
  { key: 'never', label: 'Never signed in', type: 'bool', trueLabel: 'Users who never signed in', falseLabel: 'Users who have signed in' },
];
const roleText = (u: UserRow) => (u.roles ?? []).map((r) => r.name).join(', ');
const FIELDS: Record<string, (u: UserRow) => string> = { display_name: (u) => u.display_name, username: (u) => u.username, email: (u) => u.email, roles: roleText, department: (u) => u.department ?? '' };

function apply(rows: UserRow[], f: Filters, q?: string, matchOn?: string[]): UserRow[] {
  const active = dec.bool(f.active), never = dec.bool(f.never);
  const dep = dec.include(f.department).map((x) => x.toLowerCase());
  const fields = matchOn?.length ? matchOn : Object.keys(FIELDS);
  return rows.filter((u) =>
    (active == null || !!u.is_active === active) && (never == null || !u.last_login === never) &&
    (!dep.length || dep.includes(String(u.department ?? '').toLowerCase())) && matches(f.role ?? '', roleText(u)) &&
    matches(q ?? '', ...fields.map((k) => FIELDS[k]?.(u))));
}
const SORTS: Record<string, (a: UserRow, b: UserRow) => number> = {
  display_name: (a, b) => (a.display_name || '').localeCompare(b.display_name || ''),
  last_login: (a, b) => (a.last_login ?? '').localeCompare(b.last_login ?? ''),
  department: (a, b) => (a.department ?? '').localeCompare(b.department ?? ''),
};

const users: EntityDef<UserRow> = {
  key: 'users', label: 'user', plural: 'users', implemented: true,
  registerPath: '/admin/users',
  // the register reads its own namespace (c.users.*), so the filters are written there
  toRegisterUrl: (f, o) => registerUrl('/admin/users', f, o).replace(/([?&])f\./g, '$1c.users.'),
  fetch: async (f, o) => {
    let rows = apply(await loadAll(), f, o.q, o.matchOn);
    const key = (o.sort ?? 'display_name').replace(/^-/, ''), desc = (o.sort ?? '').startsWith('-');
    if (SORTS[key]) rows = [...rows].sort((a, b) => SORTS[key](a, b) * (desc ? -1 : 1) || a.id - b.id);
    return { rows: rows.slice(o.skip, o.skip + o.limit), total: rows.length };
  },
  groups: async (f, by, o) => {
    const out = new Map<string, GroupCount>();
    for (const u of apply(await loadAll(), f, o?.q, o?.matchOn)) {
      const [key, label] = by === 'active' ? [u.is_active ? '1' : '0', u.is_active ? 'Active' : 'Inactive'] : [u.department ?? '', u.department || 'No department'];
      if (key === '') continue;   // "no department" cannot be selected by the department filter
      out.set(key, { key, label, count: (out.get(key)?.count ?? 0) + 1 });
    }
    return Array.from(out.values()).sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
  },
  rowKey: (u) => u.id,
  rowHref: () => '/admin/users',
  defaultSort: 'display_name',
  facets: FACETS,
  groupBys: [{ key: 'active', label: 'Status' }, { key: 'department', label: 'Department' }],
  searchFields: [{ key: 'display_name', label: 'Name' }, { key: 'username', label: 'Username' }, { key: 'email', label: 'Email' }, { key: 'roles', label: 'Role' }, { key: 'department', label: 'Department' }],
  columns: [
    {
      key: 'display_name', label: 'User', sort: 'display_name', text: (u) => u.display_name,
      render: (u, { q }) => (
        <span className="block min-w-0">
          <span className="block truncate font-medium text-[#0F172A]"><Mark text={u.display_name || u.username} q={q} /></span>
          <span className="block truncate text-[10.5px] text-[#94A3B8]"><Mark text={u.email} q={q} /></span>
        </span>
      ),
    },
    { key: 'roles', label: 'Roles', width: 150, text: roleText, render: (u, { q }) => <span className="block truncate text-[#334155]" title={roleText(u)}><Mark text={roleText(u) || '—'} q={q} /></span> },
    { key: 'department', label: 'Department', width: 110, sort: 'department', text: (u) => u.department ?? '', render: (u, { q }) => <span className="text-[#334155]"><Mark text={u.department || '—'} q={q} /></span> },
    { key: 'status', label: 'Status', width: 76, text: (u) => (u.is_active ? 'Active' : 'Inactive'), render: (u) => <span className={u.is_active ? 'font-semibold text-[#1F7A54]' : 'text-[#94A3B8]'}>{u.is_active ? 'Active' : 'Inactive'}</span> },
    { key: 'last_login', label: 'Last sign-in', width: 96, sort: 'last_login', text: (u) => u.last_login ?? '', render: (u) => <span className="tabular-nums text-[#334155]">{u.last_login ? String(u.last_login).slice(0, 10) : 'Never'}</span> },
  ],
};
export default users;
