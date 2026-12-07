'use client';

/**
 * Track as asset -> Agent. Before the software asset exists (no childAssetId) this is a PREVIEW of the library card:
 * which CAIVA agent covers the software, its level and what it reads; no token is minted. Once the drawer has
 * created the asset, it is the real install panel (components/agents/SoftwareAgentInstall): commands bound to that
 * asset, steps, and live "Waiting for the agent… / Connected" status.
 */
import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Loader2 } from 'lucide-react';
import AgentInstall from '@/components/agents/SoftwareAgentInstall';
import { softwareAgentsApi, LEVEL_LABEL, type AgentLoginMode } from '@/lib/interactive/softwareAgents';
import { AgentLoginChoice } from './AgentLoginChoice';

export function SoftwareAgentInstall({ softwareKey, hostAssetId, childAssetId, softwareName, hostIp, initialLogin, dbPort, changeLogin, onReported, onConnected }: {
  softwareKey: string; hostAssetId: number; childAssetId?: number | null; softwareName?: string; onReported?: () => void; onConnected?: () => void;
  /** the host's address: saved logins that fit it are offered first */
  hostIp?: string | null;
  /** the asset's current agent login choice (asset page: "Change the agent's login") */
  initialLogin?: AgentLoginMode | null;
  /** the port the agent reported for its database (a new saved login's default) */
  dbPort?: number | null;
  /** asset page, the agent already runs: no install command until "Enter it on the server" -> New command */
  changeLogin?: boolean;
}) {
  const [wantCommand, setWantCommand] = useState(false);
  const name = softwareName || softwareKey;
  const [login, setLogin] = useState<AgentLoginMode>(initialLogin === 'saved' ? 'saved' : 'prompt');
  const q = useQuery({
    queryKey: ['software-agent-preview', softwareKey, softwareName ?? null],
    queryFn: () => softwareAgentsApi.forSoftware({ software_key: softwareKey, name: softwareName, issue: false }),
    retry: false, staleTime: 60000,
  });
  if (childAssetId) {
    const ln = q.data?.agent?.login_needed;
    const needs = !!(ln && (ln.windows || ln.linux));   // databases only; never apps or web servers
    if (q.isLoading) return <p className="m-0 flex items-center gap-2 text-[12.5px] text-slate-500"><Loader2 className="h-3.5 w-3.5 animate-spin" />Preparing its agent…</p>;
    return (
      <div className="space-y-2.5 rounded-lg border border-[#C9DCEA] bg-[#EFF5FA] px-3 py-2.5" data-software-agent-install>
        {needs && q.data?.agent && (
          <AgentLoginChoice childAssetId={childAssetId} agentKey={q.data.agent.key} softwareName={name} hostIp={hostIp}
            port={dbPort} value={login} onChange={(m) => setLogin(m)} />
        )}
        {changeLogin && !(login === 'prompt' && wantCommand) ? (
          login === 'prompt' && (
            <p className="m-0 flex flex-wrap items-center gap-2 text-[12px] text-slate-600" data-agent-login-command="none">
              The running agent keeps its login. To enter a new one on the server, re-run a new install command there.
              <button type="button" className="inline-flex items-center gap-1 rounded-md border border-[#005B96] bg-white px-2 py-1 text-[12px] font-semibold text-[#005B96] hover:bg-[#EFF5FA]"
                onClick={() => setWantCommand(true)} data-agent-login-new-command>New command</button>
            </p>
          )
        ) : (
          <>
            <p className="m-0 text-sm font-semibold text-slate-900">Install its CAIVA agent on the machine it runs on</p>
            <AgentInstall softwareKey={softwareKey} softwareName={softwareName} hostAssetId={hostAssetId} childAssetId={childAssetId}
              login={needs ? login : null} onReported={onReported} onConnected={onConnected} />
          </>
        )}
      </div>
    );
  }
  if (q.isLoading) return <p className="m-0 flex items-center gap-2 text-[12.5px] text-slate-500"><Loader2 className="h-3.5 w-3.5 animate-spin" />Checking for a CAIVA agent for {name}…</p>;
  const d = q.data;
  if (!d?.available || !d.agent) {
    return (
      <div className="rounded-lg border border-[#C9DCEA] bg-[#EFF5FA] px-3 py-2.5 text-[12px] text-slate-600" data-software-agent="none">
        {d?.reason || `No CAIVA agent covers ${name} yet.`} It can still be tracked; it stays on {'"'}Waiting for the agent{'"'} until one reports.
      </div>
    );
  }
  const a = d.agent;
  return (
    <div className="space-y-1.5 rounded-lg border border-[#C9DCEA] bg-[#EFF5FA] px-3 py-2.5" data-software-agent={a.key}>
      <p className="m-0 flex flex-wrap items-center gap-2 text-sm font-semibold text-slate-900">CAIVA {a.name} agent
        {a.level && <span className="rounded-full border border-[#C9DCEA] bg-white px-2 py-0.5 text-[11px] font-semibold text-[#014A81]" data-agent-level>{LEVEL_LABEL[a.level]}</span>}
        <span className="text-[11px] font-normal text-slate-500">{a.os_supported.map((o) => (o === 'linux' ? 'Linux' : o === 'windows' ? 'Windows' : o)).join(' · ')}</span>
      </p>
      <ul className="m-0 list-disc pl-5 text-[12px] text-slate-600">{a.collects.map((c) => <li key={c}>{c}</li>)}</ul>
      <p className="m-0 text-[11.5px] text-slate-500">Track it first: the install command is then issued for that asset, so the agent reports straight into it.</p>
    </div>
  );
}
