'use client';

/**
 * Track as asset -> Agent. Before the software asset exists (no childAssetId) this is a PREVIEW of the library card:
 * which CAIVA agent covers the software, its level and what it reads; no token is minted. Once the drawer has
 * created the asset, it is the real install panel (components/agents/SoftwareAgentInstall): commands bound to that
 * asset, steps, and live "Waiting for the agent… / Connected" status.
 */
import { useQuery } from '@tanstack/react-query';
import { Loader2 } from 'lucide-react';
import AgentInstall from '@/components/agents/SoftwareAgentInstall';
import { softwareAgentsApi, LEVEL_LABEL } from '@/lib/interactive/softwareAgents';

export function SoftwareAgentInstall({ softwareKey, hostAssetId, childAssetId, softwareName, onReported, onConnected }: {
  softwareKey: string; hostAssetId: number; childAssetId?: number | null; softwareName?: string; onReported?: () => void; onConnected?: () => void;
}) {
  const name = softwareName || softwareKey;
  const q = useQuery({
    queryKey: ['software-agent-preview', softwareKey, softwareName ?? null],
    queryFn: () => softwareAgentsApi.forSoftware({ software_key: softwareKey, name: softwareName, issue: false }),
    enabled: !childAssetId, retry: false, staleTime: 60000,
  });
  if (childAssetId) {
    return (
      <div className="space-y-2 rounded-lg border border-[#C9DCEA] bg-[#EFF5FA] px-3 py-2.5" data-software-agent-install>
        <p className="m-0 text-sm font-semibold text-slate-900">Install its CAIVA agent on the server</p>
        <AgentInstall softwareKey={softwareKey} softwareName={softwareName} hostAssetId={hostAssetId} childAssetId={childAssetId} onReported={onReported} onConnected={onConnected} />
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
