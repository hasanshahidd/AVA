'use client';

/**
 * PLACEHOLDER for the per-software agent install panel built on branch idash/agents (swapped in at merge; same
 * name and props). Reads GET /agents/software-agents/for-software and shows the install command and steps for
 * this software, or the reason there is none. A missing endpoint (404) degrades to the plain waiting message.
 */
import { useQuery } from '@tanstack/react-query';
import { Loader2 } from 'lucide-react';
import apiClient from '@/lib/api';

type Install = { command?: string; steps?: string[] };
type ForSoftware = {
  available: boolean; reason?: string; level?: string;
  agent?: { key: string; name: string; level?: string; versions?: string[]; os_supported?: string[] };
  install?: { linux?: Install; windows?: Install };
};

export function SoftwareAgentInstall({ softwareKey, hostAssetId, childAssetId, softwareName }: {
  softwareKey: string; hostAssetId: number; childAssetId?: number | null; softwareName?: string;
}) {
  const q = useQuery({
    queryKey: ['software-agent-for', softwareKey, hostAssetId, childAssetId],
    queryFn: async () => (await apiClient.get<ForSoftware>('/agents/software-agents/for-software', {
      params: { software_key: softwareKey, host_asset_id: hostAssetId, ...(childAssetId ? { child_asset_id: childAssetId } : {}) },
    })).data,
    retry: false,
  });
  const name = softwareName || softwareKey;
  const waiting = (
    <p className="m-0 flex items-center gap-2 text-[12.5px] text-[#014A81]" data-agent-waiting>
      <Loader2 className="h-3.5 w-3.5 animate-spin" />Waiting for the agent to report {name}.
    </p>
  );
  if (q.isLoading) return <p className="m-0 text-[12.5px] text-slate-500">Checking for a CAIVA agent for {name}…</p>;
  const d = q.data;
  if (!d || !d.available) {
    return (
      <div className="space-y-1.5 rounded-lg border border-[#C9DCEA] bg-[#EFF5FA] px-3 py-2.5" data-software-agent="none">
        {waiting}
        <p className="m-0 text-[12px] text-slate-600">
          {d?.reason || `No CAIVA agent for ${name} yet; it is tracked from the host's inventory.`}
        </p>
      </div>
    );
  }
  return (
    <div className="space-y-2.5 rounded-lg border border-[#C9DCEA] bg-[#EFF5FA] px-3 py-2.5" data-software-agent={d.agent?.key}>
      <p className="m-0 flex flex-wrap items-center gap-2 text-sm font-semibold text-slate-900">Install the {d.agent?.name ?? `${name} agent`}
        {(d.level || d.agent?.level) && <span className="rounded-full border border-[#C9DCEA] bg-white px-2 py-0.5 text-[11px] font-semibold text-[#014A81]" data-agent-level>{d.level || d.agent?.level}</span>}
      </p>
      {(['windows', 'linux'] as const).map((os) => d.install?.[os]?.command ? (
        <div key={os}>
          <p className="m-0 text-[11px] font-bold uppercase tracking-[.05em] text-slate-500">{os === 'windows' ? 'Windows' : 'Linux'}</p>
          <pre className="m-0 mt-1 whitespace-pre-wrap break-all rounded-md bg-white p-2 text-[11.5px] text-slate-800">{d.install[os]!.command}</pre>
          {(d.install[os]!.steps ?? []).length > 0 && (
            <ol className="m-0 mt-1 list-decimal pl-5 text-[12px] text-slate-600">{d.install[os]!.steps!.map((s, i) => <li key={i}>{s}</li>)}</ol>
          )}
        </div>
      ) : null)}
      {waiting}
    </div>
  );
}
