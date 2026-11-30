'use client';

/**
 * Edit a saved database login (PUT /discovery/credentials/{id}): host, port, user, password, database.
 * The new values are tested live before anything is saved (the setup's own preflight); a failed test saves nothing
 * and says why. The password is write-only: blank keeps the stored one, and it is never shown back.
 * The software asset's CIS-scan connection is updated with it and keeps its asset binding.
 * Used by Asset Discovery -> Connections -> Saved logins and by a software asset's Saved logins card.
 */
import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Loader2 } from 'lucide-react';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { discoveryApi } from '@/lib/api';

export type DbLogin = { id: number; name: string; kind: string; username?: string | null; port?: number | null; host?: string | null; database?: string | null };
export const DB_LOGIN_KINDS = ['postgres', 'mysql', 'mssql', 'oracle'];
const ENGINE: Record<string, string> = { postgres: 'PostgreSQL', mysql: 'MySQL', mssql: 'SQL Server', oracle: 'Oracle' };

const inp = 'w-full rounded-[8px] border border-[#D5DBE3] bg-white px-2.5 py-1.5 text-[12.5px] text-[#0F172A] focus:border-[#005B96] focus:outline-none';
const lbl = 'mb-1 block text-[11.5px] font-semibold text-[#475569]';

export function EditDbLogin({ login, onClose }: { login: DbLogin; onClose: () => void }) {
  const qc = useQueryClient();
  const [f, setF] = useState({ host: login.host ?? '', port: login.port ? String(login.port) : '', username: login.username ?? '', password: '', database: login.database ?? '' });
  const set = (k: keyof typeof f, v: string) => setF((p) => ({ ...p, [k]: v }));
  const save = useMutation({
    mutationFn: async () => (await discoveryApi.updateCredential(login.id, {
      host: f.host.trim() || undefined, port: f.port ? Number(f.port) : undefined, username: f.username.trim() || undefined,
      password: f.password || undefined, database: f.database.trim() || undefined,
    })).data,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['disc-creds'] });
      qc.invalidateQueries({ queryKey: ['asset-scan-logins'] });
    },
  });
  const err = save.error as { response?: { data?: { detail?: unknown } } } | null;
  const detail = err?.response?.data?.detail;
  const why = typeof detail === 'string' ? detail : (detail as { message?: string; hint?: string } | undefined)?.message;
  const done = save.data as { connections_updated?: number } | undefined;
  return (
    <RightSlidePanel isOpen onClose={onClose} title={`Edit ${login.name}`} subtitle={`${ENGINE[login.kind] ?? login.kind} login · tested before it is saved`} width="w-full max-w-md">
      <form className="flex flex-col gap-3" data-edit-db-login={login.id} onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
        <div className="grid grid-cols-[1fr_96px] gap-2">
          <label><span className={lbl}>Host</span><input className={inp} value={f.host} onChange={(e) => set('host', e.target.value)} placeholder="db.example.local or 10.0.0.5" autoComplete="off" /></label>
          <label><span className={lbl}>Port</span><input className={inp} value={f.port} onChange={(e) => set('port', e.target.value.replace(/\D/g, ''))} inputMode="numeric" placeholder="default" /></label>
        </div>
        <label><span className={lbl}>Username</span><input className={inp} value={f.username} onChange={(e) => set('username', e.target.value)} autoComplete="off" /></label>
        <label><span className={lbl}>Password</span>
          <input className={inp} type="password" value={f.password} onChange={(e) => set('password', e.target.value)} placeholder="unchanged (stored encrypted, never shown)" autoComplete="new-password" />
        </label>
        <label><span className={lbl}>Database</span><input className={inp} value={f.database} onChange={(e) => set('database', e.target.value)} placeholder="default" autoComplete="off" /></label>
        {save.isError && <p className="m-0 rounded-[8px] border border-[#F2C6C6] bg-[#FDF3F3] px-3 py-2 text-[12px] text-[#B23A3A]" role="alert" data-edit-db-login-error>
          The login test failed, so nothing was saved{why ? `: ${why}` : '.'}</p>}
        {save.isSuccess && <p className="m-0 rounded-[8px] border border-[#CDEBDD] bg-[#F1FAF5] px-3 py-2 text-[12px] text-[#1F7A54]" role="status" data-edit-db-login-ok>
          Login tested and saved{done?.connections_updated ? `; the CIS scan connection of ${done.connections_updated} software asset${done.connections_updated === 1 ? '' : 's'} uses it now` : ''}.</p>}
        <div className="flex items-center justify-end gap-2">
          <button type="button" onClick={onClose} className="cursor-pointer rounded-[8px] border border-[#D5DBE3] bg-white px-3 py-1.5 text-[12px] font-semibold text-[#334155] hover:bg-[#F8FAFC]">{save.isSuccess ? 'Close' : 'Cancel'}</button>
          <button type="submit" disabled={save.isPending} className="inline-flex cursor-pointer items-center gap-1.5 rounded-[8px] border-0 bg-[#005B96] px-3 py-1.5 text-[12px] font-semibold text-white hover:bg-[#014A81] disabled:opacity-60">
            {save.isPending && <Loader2 className="h-3.5 w-3.5 animate-spin" />}{save.isPending ? 'Testing the login…' : 'Test and save'}
          </button>
        </div>
      </form>
    </RightSlidePanel>
  );
}
