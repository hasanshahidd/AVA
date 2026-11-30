'use client';

import { useState, useEffect, useMemo } from 'react';
import Link from 'next/link';
import { DataTable, IfPermission, PageLoader } from '@/components/ui';
import { BarChart3, Edit2, KeyRound, Plus, Trash2 } from 'lucide-react';
import apiClient, { adminApi, AdminUser, AdminRole } from '@/lib/api';
import { authedFetch } from '@/lib/auth-fetch';
import { ListBar, ListEmpty, useListSearch } from '@/lib/interactive/cardSearch';
import { ADMIN_USERS } from '@/lib/interactive/adminLists';

async function ensureTenantContext(): Promise<boolean> {
  if (typeof window === 'undefined') return false;

  const existingSlug = localStorage.getItem('tenant_slug');
  if (existingSlug) return true;

  try {
    const response = await authedFetch('/api/auth/me');
    if (!response.ok) return false;
    
    const data = await response.json();
    if (data.authenticated && data.tenant) {
      localStorage.setItem('tenant_slug', data.tenant.slug || '');
      localStorage.setItem('tenant_name', data.tenant.name || '');
      localStorage.setItem('tenant_id', String(data.tenant.id || ''));
      return true;
    }
  } catch {
    return false;
  }
  return false;
}

export default function UsersManagementPage() {
  const [users, setUsers] = useState<AdminUser[]>([]);
  const [roles, setRoles] = useState<AdminRole[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [showModal, setShowModal] = useState(false);
  const [editingUser, setEditingUser] = useState<AdminUser | null>(null);
  const [formData, setFormData] = useState({
    username: '',
    email: '',
    password: '',
    display_name: '',
    department: '',
    group: '',
    division: '',
    designation: '',
    role_ids: [] as number[],
  });
  const [saving, setSaving] = useState(false);
  // Department is picked from Administration → Departments; the user keeps storing its name, as before
  const [departments, setDepartments] = useState<string[]>([]);
  const [resetUser, setResetUser] = useState<AdminUser | null>(null);
  const [newPassword, setNewPassword] = useState('');
  const [resetting, setResetting] = useState(false);

  useEffect(() => {
    const init = async () => {
      const ready = await ensureTenantContext();
      if (ready) {
        fetchData();
      } else {
        setLoading(false);
        setError('No organization context found. Please log out and log in with your organization credentials.');
      }
    };
    init();
  }, []);

  const fetchData = async () => {
    try {
      setLoading(true);
      const [usersRes, rolesRes] = await Promise.all([
        adminApi.getUsers(),
        adminApi.getRoles(),
      ]);
      setUsers(usersRes.data);
      setRoles(rolesRes.data);
      apiClient.get('/helpdesk/departments')
        .then((r) => setDepartments(((r.data?.departments || []) as { name: string; enabled?: boolean }[])
          .filter((d) => d.enabled !== false).map((d) => d.name)))
        .catch(() => setDepartments([])); // no departments readable: the picker offers only the current value
    } catch (err: any) {
      setError(err.response?.data?.detail || 'Failed to load users');
    } finally {
      setLoading(false);
    }
  };

  const handleCreate = () => {
    setEditingUser(null);
    setFormData({
      username: '',
      email: '',
      password: '',
      display_name: '',
      department: '',
      group: '',
      division: '',
      designation: '',
      role_ids: [],
    });
    setShowModal(true);
  };

  const handleEdit = (user: AdminUser) => {
    setEditingUser(user);
    setFormData({
      username: user.username,
      email: user.email,
      password: '',
      display_name: user.display_name,
      department: user.department || '',
      group: user.group || '',
      division: user.division || '',
      designation: user.designation || '',
      role_ids: user.roles.map((r) => r.id),
    });
    setShowModal(true);
  };

  const handleDelete = async (user: AdminUser) => {
    if (!confirm(`Are you sure you want to delete user "${user.display_name}"?`)) {
      return;
    }
    try {
      await adminApi.deleteUser(user.id);
      fetchData();
    } catch (err: any) {
      setError(err.response?.data?.detail || 'Failed to delete user');
    }
  };

  const handleResetPassword = async () => {
    if (!resetUser) return;
    try {
      setResetting(true);
      await adminApi.updateUser(resetUser.id, { password: newPassword });
      setResetUser(null);
      setNewPassword('');
    } catch (err: any) {
      setError(err.response?.data?.detail || 'Failed to reset password');
    } finally {
      setResetting(false);
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      setSaving(true);
      if (editingUser) {
        await adminApi.updateUser(editingUser.id, {
          display_name: formData.display_name,
          email: formData.email,
          department: formData.department,
          group: formData.group,
          division: formData.division,
          designation: formData.designation,
          role_ids: formData.role_ids,
        });
      } else {
        await adminApi.createUser({
          username: formData.username,
          email: formData.email,
          password: formData.password,
          display_name: formData.display_name,
          department: formData.department,
          group: formData.group,
          division: formData.division,
          designation: formData.designation,
          role_ids: formData.role_ids,
        });
      }
      setShowModal(false);
      fetchData();
    } catch (err: any) {
      setError(err.response?.data?.detail || 'Failed to save user');
    } finally {
      setSaving(false);
    }
  };

  const toggleRole = (roleId: number) => {
    setFormData((prev) => ({
      ...prev,
      role_ids: prev.role_ids.includes(roleId)
        ? prev.role_ids.filter((id) => id !== roleId)
        : [...prev.role_ids, roleId],
    }));
  };

  const columns = [
    {
      id: 'user',
      header: 'User',
      accessor: (user: AdminUser) => (
        <div>
          <div className="font-medium text-slate-900">{user.display_name}</div>
          <div className="text-sm text-slate-600">@{user.username}</div>
        </div>
      ),
    },
    {
      id: 'email',
      header: 'Email',
      accessor: (user: AdminUser) => <span className="text-slate-600">{user.email}</span>,
    },
    {
      id: 'roles',
      header: 'Roles',
      accessor: (user: AdminUser) => (
        <div className="flex flex-wrap gap-1">
          {user.roles.map((role) => (
            <span
              key={role.id}
              className="px-2 py-0.5 bg-primary-50 text-primary-700 rounded text-xs"
            >
              {role.name}
            </span>
          ))}
        </div>
      ),
    },
    {
      id: 'status',
      header: 'Status',
      accessor: (user: AdminUser) => (
        <span
          className={`px-2 py-1 rounded text-xs ${
            user.is_active
              ? 'bg-emerald-50 text-emerald-700'
              : 'bg-rose-50 text-rose-700'
          }`}
        >
          {user.is_active ? 'Active' : 'Inactive'}
        </span>
      ),
    },
    {
      id: 'last-login',
      header: 'Last Login',
      accessor: (user: AdminUser) => (
        <span className="text-slate-600 text-sm">
          {user.last_login
            ? new Date(user.last_login).toLocaleDateString()
            : 'Never'}
        </span>
      ),
    },
    {
      id: 'actions',
      header: 'Actions',
      accessor: (user: AdminUser) => (
        <div className="flex items-center gap-1">
          <IfPermission required="admin:users:view">
            <Link
              href={`/admin/users/${user.id}/usage`}
              className="rounded p-1.5 text-slate-500 hover:bg-slate-100 hover:text-primary-600 transition-colors"
              title="View AI usage"
              aria-label="View AI usage"
            >
              <BarChart3 className="h-4 w-4" />
            </Link>
          </IfPermission>
          <IfPermission required="admin:users:edit">
            <button
              onClick={() => handleEdit(user)}
              className="rounded p-1.5 text-slate-500 hover:bg-slate-100 hover:text-primary-600 transition-colors"
              title="Edit user"
              aria-label="Edit user"
            >
              <Edit2 size={16} />
            </button>
          </IfPermission>
          <IfPermission required="admin:users:edit">
            <button
              onClick={() => { setResetUser(user); setNewPassword(''); }}
              className="rounded p-1.5 text-slate-500 hover:bg-slate-100 hover:text-primary-600 transition-colors"
              title="Reset password"
              aria-label="Reset password"
            >
              <KeyRound size={16} />
            </button>
          </IfPermission>
          <IfPermission required="admin:users:delete">
            <button
              onClick={() => handleDelete(user)}
              className="rounded p-1.5 text-slate-500 hover:bg-rose-50 hover:text-rose-600 transition-colors"
              title="Delete user"
              aria-label="Delete user"
            >
              <Trash2 size={16} />
            </button>
          </IfPermission>
        </div>
      ),
    },
  ];

  // Search + filters over the loaded user accounts, in the URL (?c.users.q= &c.users.active= ...).
  const list = useListSearch(ADMIN_USERS, users);
  const filteredUsers = list.rows;

  if (loading) {
    return (
      <PageLoader className="h-64" />
    );
  }

  return (
    <div className="flex flex-col gap-3 h-[calc(100vh-80px)] min-h-0 overflow-hidden" data-one-window>
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div className="min-w-0">
          <h1 className="text-lg sm:text-xl font-semibold text-slate-900 tracking-tight">User Management</h1>
          <p className="mt-1 text-sm text-slate-600">Create and manage user accounts</p>
        </div>
        <IfPermission required="admin:users:create">
          <button
            onClick={handleCreate}
            className="cw-btn-primary flex items-center gap-1.5 rounded-lg px-3 sm:px-4 py-2 text-sm font-medium flex-shrink-0"
          >
            <Plus size={16} />
            <span className="hidden sm:inline">Create User</span>
            <span className="sm:hidden">New</span>
          </button>
        </IfPermission>
      </div>

      {error && (
        <div className="bg-rose-50 border border-rose-200 rounded-lg p-4 text-rose-700">
          {error}
          <button onClick={() => setError(null)} className="ml-4 underline">
            Dismiss
          </button>
        </div>
      )}

      <ListBar def={ADMIN_USERS} list={list} slash />

      <div className="bg-white border border-slate-200 rounded-lg overflow-auto flex-1 min-h-0" ref={list.box}>
        {list.active && !filteredUsers.length ? <ListEmpty def={ADMIN_USERS} list={list} /> : <DataTable data={filteredUsers} columns={columns} />}
      </div>

      {showModal && (
        <>
          <div className="fixed inset-0 bg-black/40 z-40" onClick={() => setShowModal(false)} />
          <div className="fixed inset-y-0 right-0 z-50 flex w-[520px] flex-col bg-white shadow-2xl border-l border-slate-200">
            <div className="flex items-center justify-between border-b border-slate-200 px-6 py-4 flex-shrink-0">
              <h2 className="text-sm font-semibold text-slate-900">
                {editingUser ? 'Edit User' : 'Create User'}
              </h2>
              <button type="button" onClick={() => setShowModal(false)} className="text-slate-400 hover:text-slate-600">
                <svg className="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" /></svg>
              </button>
            </div>
            <form onSubmit={handleSubmit} className="flex flex-col flex-1 min-h-0">
              <div className="flex-1 overflow-y-auto px-5 py-4 space-y-3">
                {!editingUser && (
                  <div>
                    <label className="block text-xs font-medium text-slate-600 mb-0.5">
                      Username
                    </label>
                    <input
                      type="text"
                      value={formData.username}
                      onChange={(e) =>
                        setFormData((prev) => ({ ...prev, username: e.target.value }))
                      }
                      className="w-full rounded border border-slate-200 bg-white px-3 py-1.5 text-sm text-slate-900 focus:outline-none focus:border-primary-500"
                      required
                    />
                  </div>
                )}

                <div>
                  <label className="block text-xs font-medium text-slate-600 mb-0.5">
                    Email
                  </label>
                  <input
                    type="email"
                    value={formData.email}
                    onChange={(e) =>
                      setFormData((prev) => ({ ...prev, email: e.target.value }))
                    }
                    className="w-full rounded border border-slate-200 bg-white px-3 py-1.5 text-sm text-slate-900 focus:outline-none focus:border-primary-500"
                    required
                  />
                </div>

                {!editingUser && (
                  <div>
                    <label className="block text-xs font-medium text-slate-600 mb-0.5">
                      Password
                    </label>
                    <input
                      type="password"
                      value={formData.password}
                      onChange={(e) =>
                        setFormData((prev) => ({ ...prev, password: e.target.value }))
                      }
                      className="w-full rounded border border-slate-200 bg-white px-3 py-1.5 text-sm text-slate-900 focus:outline-none focus:border-primary-500"
                      required
                    />
                  </div>
                )}

                <div>
                  <label className="block text-xs font-medium text-slate-600 mb-0.5">
                    Display Name
                  </label>
                  <input
                    type="text"
                    value={formData.display_name}
                    onChange={(e) =>
                      setFormData((prev) => ({ ...prev, display_name: e.target.value }))
                    }
                    className="w-full rounded border border-slate-200 bg-white px-3 py-1.5 text-sm text-slate-900 focus:outline-none focus:border-primary-500"
                  />
                </div>

                <div className="grid grid-cols-2 gap-x-4 gap-y-3">
                  <div>
                    <label className="block text-xs font-medium text-slate-600 mb-0.5">
                      Department
                    </label>
                    <select
                      value={formData.department}
                      onChange={(e) =>
                        setFormData((prev) => ({ ...prev, department: e.target.value }))
                      }
                      className="w-full rounded border border-slate-200 bg-white px-3 py-1.5 text-sm text-slate-900 focus:outline-none focus:border-primary-500"
                    >
                      <option value="">No department</option>
                      {departments.map((d) => <option key={d} value={d}>{d}</option>)}
                      {formData.department && !departments.includes(formData.department) && (
                        <option value={formData.department}>{formData.department} (not in Departments)</option>
                      )}
                    </select>
                    <Link href="/admin/departments" className="mt-1 inline-block text-xs font-medium text-[var(--color-base)] hover:underline">
                      Manage departments
                    </Link>
                  </div>

                  <div>
                    <label className="block text-xs font-medium text-slate-600 mb-0.5">
                      Group
                    </label>
                    <input
                      type="text"
                      value={formData.group}
                      onChange={(e) =>
                        setFormData((prev) => ({ ...prev, group: e.target.value }))
                      }
                      placeholder="e.g., Engineering, Operations"
                      className="w-full rounded border border-slate-200 bg-white px-3 py-1.5 text-sm text-slate-900 focus:outline-none focus:border-primary-500"
                    />
                  </div>

                  <div>
                    <label className="block text-xs font-medium text-slate-600 mb-0.5">
                      Division
                    </label>
                    <input
                      type="text"
                      value={formData.division}
                      onChange={(e) =>
                        setFormData((prev) => ({ ...prev, division: e.target.value }))
                      }
                      placeholder="e.g., North America, EMEA"
                      className="w-full rounded border border-slate-200 bg-white px-3 py-1.5 text-sm text-slate-900 focus:outline-none focus:border-primary-500"
                    />
                  </div>

                  <div>
                    <label className="block text-xs font-medium text-slate-600 mb-0.5">
                      Designation
                    </label>
                    <input
                      type="text"
                      value={formData.designation}
                      onChange={(e) =>
                        setFormData((prev) => ({ ...prev, designation: e.target.value }))
                      }
                      placeholder="e.g., Senior Manager, Director"
                      className="w-full rounded border border-slate-200 bg-white px-3 py-1.5 text-sm text-slate-900 focus:outline-none focus:border-primary-500"
                    />
                  </div>
                </div>

                <div>
                  <label className="block text-xs font-medium text-slate-600 mb-0.5">
                    Assign Roles
                  </label>
                  <div className="space-y-1.5 max-h-48 overflow-y-auto mt-1">
                    {roles.map((role) => (
                      <label
                        key={role.id}
                        className="flex items-center space-x-3 p-2 bg-slate-50 rounded cursor-pointer hover:bg-slate-100"
                      >
                        <input
                          type="checkbox"
                          checked={formData.role_ids.includes(role.id)}
                          onChange={() => toggleRole(role.id)}
                          className="w-4 h-4 rounded border-slate-300 bg-slate-50 text-primary-600 focus:ring-primary-500"
                        />
                        <div>
                          <span className="text-sm text-slate-900">{role.name}</span>
                          {role.description && (
                            <p className="text-xs text-slate-500">{role.description}</p>
                          )}
                        </div>
                      </label>
                    ))}
                  </div>
                </div>
              </div>

              <div className="border-t border-slate-200 px-6 py-4 flex justify-end gap-3 flex-shrink-0">
                <button
                  type="button"
                  onClick={() => setShowModal(false)}
                  className="px-3 py-1.5 border border-slate-200 bg-white hover:bg-slate-50 text-slate-700 rounded text-sm"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={saving}
                  className="px-3 py-1.5 bg-primary-600 hover:bg-primary-700 text-[color:var(--color-on-base,#0a0a0a)] rounded text-sm disabled:opacity-50"
                >
                  {saving ? 'Saving...' : editingUser ? 'Update User' : 'Create User'}
                </button>
              </div>
            </form>
          </div>
        </>
      )}

      {resetUser && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" onClick={() => setResetUser(null)}>
          <div className="w-full max-w-sm rounded-lg bg-white p-5 shadow-xl" onClick={(e) => e.stopPropagation()}>
            <h3 className="text-sm font-semibold text-slate-900">Reset password</h3>
            <p className="mt-0.5 text-xs text-slate-500">
              Set a new password for <span className="font-medium text-slate-700">{resetUser.display_name}</span> (@{resetUser.username}).
            </p>
            <input
              type="password"
              autoFocus
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
              placeholder="New password"
              className="mt-3 w-full rounded border border-slate-200 bg-white px-3 py-1.5 text-sm text-slate-900 focus:outline-none focus:border-primary-500"
            />
            <div className="mt-4 flex justify-end gap-2">
              <button type="button" onClick={() => setResetUser(null)} className="px-3 py-1.5 border border-slate-200 bg-white hover:bg-slate-50 text-slate-700 rounded text-sm">Cancel</button>
              <button
                type="button"
                disabled={resetting || newPassword.length < 1}
                onClick={handleResetPassword}
                className="px-3 py-1.5 bg-primary-600 hover:bg-primary-700 text-[color:var(--color-on-base,#0a0a0a)] rounded text-sm disabled:opacity-50"
              >
                {resetting ? 'Saving...' : 'Reset password'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
