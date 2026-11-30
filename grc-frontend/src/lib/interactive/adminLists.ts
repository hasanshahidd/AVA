/**
 * Search definitions for the administration list pages (users, roles, teams, departments).
 * Each `scope` says in words what its search box looks through; see cardSearch.tsx.
 */
import type { ListDef } from './cardSearch';

/* eslint-disable @typescript-eslint/no-explicit-any */

const daysSince = (iso?: string | null) => { const t = iso ? new Date(iso).getTime() : NaN; return Number.isFinite(t) ? Math.floor((Date.now() - t) / 86400000) : NaN; };
const LAST_LOGIN = [{ value: '..7', label: 'In the last 7 days' }, { value: '..30', label: 'In the last 30 days' }, { value: '31..90', label: '31–90 days ago' }, { value: '91..', label: 'More than 90 days ago' }];

export const ADMIN_USERS: ListDef<any> = {
  key: 'users', scope: 'user accounts',
  fields: [
    { key: 'display_name', label: 'Name', get: (u) => u.display_name }, { key: 'username', label: 'Username', get: (u) => u.username }, { key: 'email', label: 'Email', get: (u) => u.email },
    { key: 'roles', label: 'Role', get: (u) => (u.roles ?? []).map((r: any) => r.name) }, { key: 'department', label: 'Department', get: (u) => u.department },
    { key: 'designation', label: 'Designation', get: (u) => u.designation }, { key: 'group', label: 'Group', get: (u) => u.group }, { key: 'division', label: 'Division', get: (u) => u.division },
  ],
  facets: [
    { key: 'active', label: 'Status', type: 'bool', trueLabel: 'Active users', falseLabel: 'Inactive users', get: (u) => !!u.is_active },
    { key: 'role', label: 'Role (contains)', type: 'text', get: (u) => (u.roles ?? []).map((r: any) => r.name).join(', ') },
    { key: 'department', label: 'Department', type: 'enum', get: (u) => u.department },
    { key: 'never', label: 'Never signed in', type: 'bool', trueLabel: 'Users who never signed in', falseLabel: 'Users who have signed in', get: (u) => !u.last_login },
    { key: 'last_login', label: 'Last sign-in', type: 'range', unit: 'days ago', options: LAST_LOGIN, get: (u) => daysSince(u.last_login) },
    { key: 'no_role', label: 'Has no role', type: 'bool', trueLabel: 'Users with no role', falseLabel: 'Users with a role', get: (u) => !(u.roles ?? []).length },
  ],
};

export const ADMIN_ROLES: ListDef<any> = {
  key: 'roles', scope: 'roles',
  fields: [{ key: 'name', label: 'Role', get: (r) => r.name }, { key: 'description', label: 'Description', get: (r) => r.description }, { key: 'permissions', label: 'Permission', get: (r) => r.permissions }],
  facets: [
    { key: 'system', label: 'Type', type: 'bool', trueLabel: 'System roles', falseLabel: 'Custom roles', get: (r) => !!r.is_system_role },
    { key: 'in_use', label: 'Assigned to users', type: 'bool', trueLabel: 'Roles assigned to at least one user', falseLabel: 'Roles assigned to nobody', get: (r) => (r.user_count ?? 0) > 0 },
    { key: 'user_count', label: 'Users holding the role', type: 'range', unit: 'users', get: (r) => r.user_count ?? 0 },
  ],
};

export const ADMIN_TEAMS: ListDef<any> = {
  key: 'teams', scope: 'teams',
  fields: [{ key: 'name', label: 'Team', get: (t) => t.name }, { key: 'description', label: 'Description', get: (t) => t.description }, { key: 'lead_user_name', label: 'Lead', get: (t) => t.lead_user_name }],
  facets: [
    { key: 'active', label: 'Status', type: 'bool', trueLabel: 'Active teams', falseLabel: 'Inactive teams', get: (t) => !!t.is_active },
    { key: 'has_lead', label: 'Has a lead', type: 'bool', trueLabel: 'Teams with a lead', falseLabel: 'Teams without a lead', get: (t) => !!t.lead_user_id },
    { key: 'member_count', label: 'Members', type: 'range', unit: 'members', options: [{ value: '0..0', label: 'No members' }, { value: '1..', label: 'At least one member' }], get: (t) => t.member_count ?? 0 },
  ],
};

export const ADMIN_DEPARTMENTS: ListDef<any> = {
  key: 'departments', scope: 'departments',
  fields: [{ key: 'name', label: 'Department', get: (d) => d.name }, { key: 'description', label: 'Description', get: (d) => d.description }, { key: 'default_team', label: 'Default team', get: (d) => d.default_team }],
  facets: [
    { key: 'enabled', label: 'Status', type: 'bool', trueLabel: 'Enabled departments', falseLabel: 'Disabled departments', get: (d) => !!d.enabled },
    { key: 'default_team', label: 'Default team', type: 'enum', get: (d) => d.default_team },
    { key: 'routed', label: 'Routes tickets to a team', type: 'bool', trueLabel: 'Departments with a default team', falseLabel: 'Departments without a default team', get: (d) => !!d.default_team_id },
  ],
};

export const TENANT_USERS: ListDef<any> = {
  key: 'people', scope: 'users of this organisation',
  fields: [{ key: 'name', label: 'Name', get: (u) => u.name }, { key: 'email', label: 'Email', get: (u) => u.email }, { key: 'role_name', label: 'Role', get: (u) => u.role_name }, { key: 'department_name', label: 'Department', get: (u) => u.department_name }],
  facets: [
    { key: 'active', label: 'Status', type: 'bool', trueLabel: 'Active users', falseLabel: 'Inactive users', get: (u) => !!u.is_active },
    { key: 'role', label: 'Role', type: 'enum', get: (u) => u.role_name },
    { key: 'department', label: 'Department', type: 'enum', get: (u) => u.department_name },
  ],
};
