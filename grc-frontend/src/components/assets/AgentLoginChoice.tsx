'use client';

/**
 * "Does the agent need a login?" for a database agent (shown only where it needs one: databases on Windows, Linux
 * without peer / socket auth). Two answers, switchable at any time (PUT /agents/software-agents/login/{asset}):
 *   A. Enter it on the server (default): the install command asks for it there and writes local.json on that server;
 *      the password never reaches CAIVA.
 *   B. Use a saved login from CAIVA: pick a saved login of the same engine, or save a new one with the connection
 *      wizard; it is bound to this software asset and its agent fetches it once over its own authenticated channel.
 */
import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { KeyRound, Loader2, Server } from 'lucide-react';
import ConnectWizardPage from '@/app/(dashboard)/admin/integrations/connect/page';
import { discoveryApi } from '@/lib/api';
import { softwareAgentsApi, type AgentLoginMode } from '@/lib/interactive/softwareAgents';

export const LOGIN_ENGINE: Record<string, 'postgres' | 'mysql' | 'mssql'> = { postgresql: 'postgres', mysql: 'mysql', mariadb: 'mysql', mssql: 'mssql' };

export function AgentLoginChoice({ childAssetId, agentKey, softwareName, hostIp, value, onChange }: {
  childAssetId: number; agentKey: string; softwareName: string; hostIp?: string | null;
  value: AgentLoginMode | null; onChange: (mode: AgentLoginMode, label?: string | null) => void;
}) {
  const engine = LOGIN_ENGINE[agentKey];
  const [tab, setTab] = useState<'prompt' | 'saved'>(value === 'saved' ? 'saved' : 'prompt');
  const [pick, setPick] = useState<string>('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const saved = useQuery({
    queryKey: ['agent-login-saved', engine, hostIp ?? ''],
    queryFn: async () => (await discoveryApi.applicableCredentials(hostIp || '127.0.0.1', engine)).data.credentials,
    enabled: tab === 'saved' && !!engine,
  });
  const set = async (body: { mode: AgentLoginMode; credential_id?: number; connection_id?: number }) => {
    setBusy(true); setError(null);
    try { const r = await softwareAgentsApi.setLogin(childAssetId, body); onChange(body.mode, r.label); }
    catch (e: unknown) { setError((e as { response?: { data?: { detail?: string } } })?.response?.data?.detail || 'Could not save the choice.'); }
    finally { setBusy(false); }
  };
  const CARD = (on: boolean) => `flex w-full cursor-pointer gap-2.5 rounded-lg border px-3 py-2 text-left ${on ? 'border-[#005B96] bg-[#EFF5FA]' : 'border-slate-200 bg-white hover:bg-slate-50'}`;
  const BTN = 'inline-flex items-center gap-1.5 rounded-md bg-[#005B96] px-3 py-1.5 text-[12px] font-semibold text-white hover:bg-[#014A81] disabled:opacity-60';
  const rows = saved.data ?? [];

  return (
    <div className="space-y-2" data-agent-login-choice={value ?? 'unset'}>
      <p className="m-0 text-sm font-semibold text-slate-900">Does the agent need a login?</p>
      <p className="m-0 text-[12px] leading-snug text-slate-600">{softwareName} on this server has no OS sign-in the agent can use, so it reads the database with a read-only login. Pick where that login comes from; you can change it later on the asset.</p>
      <div className="grid grid-cols-2 gap-2">
        <button type="button" className={CARD(tab === 'prompt')} data-agent-login="prompt"
          onClick={() => { setTab('prompt'); void set({ mode: 'prompt' }); }}>
          <Server className="mt-0.5 h-4 w-4 shrink-0 text-[#005B96]" />
          <span className="min-w-0"><span className="block text-[13px] font-semibold text-slate-900">Enter it on the server</span>
            <span className="mt-0.5 block text-[11.5px] leading-snug text-slate-600">The command asks for it there. The password never reaches CAIVA. Best for banks.</span></span>
        </button>
        <button type="button" className={CARD(tab === 'saved')} data-agent-login="saved" onClick={() => { setTab('saved'); setError(null); }}>
          <KeyRound className="mt-0.5 h-4 w-4 shrink-0 text-[#005B96]" />
          <span className="min-w-0"><span className="block text-[13px] font-semibold text-slate-900">Use a saved login from CAIVA</span>
            <span className="mt-0.5 block text-[11.5px] leading-snug text-slate-600">Bound to this asset; its agent fetches it once over its own channel.</span></span>
        </button>
      </div>
      {tab === 'saved' && (
        <div className="space-y-1.5" data-agent-login-saved>
          {saved.isLoading && <p className="m-0 flex items-center gap-1.5 text-[12px] text-slate-500"><Loader2 className="h-3.5 w-3.5 animate-spin" />Loading saved logins…</p>}
          {rows.map((l) => (
            <label key={l.id} className={CARD(pick === `cp:${l.id}`)} data-agent-login-pick={l.id}>
              <input type="radio" name="agent-login" className="mt-1 accent-[#005B96]" checked={pick === `cp:${l.id}`} onChange={() => setPick(`cp:${l.id}`)} />
              <span className="min-w-0"><span className="block text-[13px] font-semibold text-slate-900">{l.name}</span>
                <span className="block text-[11.5px] text-slate-600">Saved login · {l.username}</span></span>
            </label>
          ))}
          <label className={CARD(pick === 'wizard')} data-agent-login-pick="wizard">
            <input type="radio" name="agent-login" className="mt-1 accent-[#005B96]" checked={pick === 'wizard'} onChange={() => setPick('wizard')} />
            <span className="min-w-0"><span className="block text-[13px] font-semibold text-slate-900">{rows.length ? 'Save a new login' : 'No saved login fits: save a new one'}</span>
              <span className="block text-[11.5px] text-slate-600">The connection wizard opens here; the login is tested and saved for this asset only.</span></span>
          </label>
          {pick.startsWith('cp:') && (
            <button type="button" disabled={busy} className={BTN} data-agent-login-go
              onClick={() => void set({ mode: 'saved', credential_id: Number(pick.slice(3)) })}>
              {busy && <Loader2 className="h-3.5 w-3.5 animate-spin" />}Use this login
            </button>
          )}
          {pick === 'wizard' && (
            <div className="rounded-lg border border-slate-200" data-agent-login-wizard>
              <ConnectWizardPage embedded assetIdFor={() => childAssetId} prefill={{ hostname: hostIp || '', label: softwareName }}
                onConnected={(c) => { if (c.connection_id) void set({ mode: 'saved', connection_id: c.connection_id }); }} />
            </div>
          )}
        </div>
      )}
      {error && <p className="m-0 rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-[12px] text-rose-900" data-agent-login-error>{error}</p>}
    </div>
  );
}
