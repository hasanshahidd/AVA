'use client';

/**
 * SoftwareAgentInstall — the install command + steps for the CAIVA agent of one
 * software product, with live "Waiting for the agent… / Connected" status.
 *
 * Drop-in for the Track-as-asset drawer and the agent library:
 *   <SoftwareAgentInstall softwareKey="postgresql-18" hostAssetId={12} childAssetId={57} />
 * softwareKey may be a software_key or a product name ("Google Chrome"); the backend maps it
 * to the library card. With childAssetId the token is bound to that software asset; without
 * it the agent attaches to the software on the host it runs on (matched by host name / IP,
 * never a duplicate host). Works for agentless hosts too. Contract: docs/agents/SOFTWARE-AGENTS.md.
 */
import { useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { CheckCircle2, Copy, Loader2, RefreshCw, AlertTriangle } from 'lucide-react';
import { softwareAgentsApi, type AgentLoginMode, type SwAgentStatus } from '@/lib/interactive/softwareAgents';

export async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) { await navigator.clipboard.writeText(text); return true; }
  } catch { /* insecure context: fall back */ }
  try {
    const ta = document.createElement('textarea');
    ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
    document.body.appendChild(ta); ta.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(ta);
    return ok;
  } catch { return false; }
}

function ago(iso?: string | null): string {
  if (!iso) return 'never';
  const t = new Date(/[zZ]$|[+-]\d{2}:?\d{2}$/.test(iso) ? iso : `${iso}Z`).getTime();
  const s = Math.max(0, Math.floor((Date.now() - t) / 1000));
  return s < 60 ? `${s}s ago` : s < 3600 ? `${Math.floor(s / 60)}m ago` : s < 86400 ? `${Math.floor(s / 3600)}h ago` : `${Math.floor(s / 86400)}d ago`;
}

export function SoftwareAgentStatus({ st }: { st: SwAgentStatus | undefined }) {
  if (!st) return null;
  if (st.reported) {
    return (
      <div className="flex items-start gap-2 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-800" data-sw-status="reported">
        <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" />
        <div>
          <div className="font-semibold">Connected{st.hostname ? ` on ${st.hostname}` : ''}</div>
          <div>{st.product ? `${st.product} ${st.version ?? ''}`.trim() : 'Report received'} · last report {ago(st.last_result_at)}
            {st.asset_id != null && <> · <a className="font-semibold underline" href={`/assets/${st.asset_id}`}>Open {st.asset_name ?? 'the asset'}</a></>}
          </div>
        </div>
      </div>
    );
  }
  if (st.connected) {
    return <div className="flex items-center gap-2 rounded-lg border border-sky-200 bg-sky-50 px-3 py-2 text-xs text-sky-800" data-sw-status="connected"><Loader2 className="h-4 w-4 animate-spin" />Connected{st.hostname ? ` on ${st.hostname}` : ''}: collecting the first report…</div>;
  }
  if (st.status === 'expired' || st.status === 'revoked') {
    return <div className="flex items-center gap-2 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs text-slate-600" data-sw-status={st.status}><AlertTriangle className="h-4 w-4" />This command has {st.status === 'expired' ? 'expired' : 'been revoked'}. Get a new command.</div>;
  }
  return <div className="flex items-center gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800" data-sw-status="waiting"><span className="h-2 w-2 animate-pulse rounded-full bg-amber-500" />Waiting for the agent… run the command on that machine.</div>;
}

export default function SoftwareAgentInstall({ softwareKey, softwareName, hostAssetId, childAssetId, defaultOs, reachability = 'public', login, onReported, onConnected }: {
  softwareKey: string; softwareName?: string; hostAssetId?: number | null; childAssetId?: number | null; defaultOs?: 'linux' | 'windows';
  reachability?: 'public' | 'private';
  /** a database agent's login: 'prompt' makes the command ask for it on the server; 'saved' = the agent fetches it */
  login?: AgentLoginMode | null;
  onReported?: () => void; onConnected?: () => void;
}) {
  const [nonce, setNonce] = useState(0);
  const [os, setOs] = useState<'linux' | 'windows' | null>(null);
  const [copied, setCopied] = useState<string | null>(null);
  const q = useQuery({
    queryKey: ['sw-agent-install', softwareKey, softwareName ?? null, hostAssetId ?? null, childAssetId ?? null, reachability, login ?? null, nonce],
    queryFn: () => softwareAgentsApi.forSoftware({ software_key: softwareKey, name: softwareName, host_asset_id: hostAssetId, child_asset_id: childAssetId, reachability, login }),
    staleTime: Infinity, gcTime: 0, refetchOnWindowFocus: false, retry: false,
  });
  const agentId = q.data?.agent_id;
  const st = useQuery({
    queryKey: ['sw-agent-status', agentId],
    queryFn: () => softwareAgentsApi.status(agentId as number),
    enabled: !!agentId,
    refetchInterval: (query) => (query.state.data?.reported ? 30000 : 4000),
  });
  const reported = !!st.data?.reported;
  useEffect(() => { if (reported) onReported?.(); }, [reported]); // eslint-disable-line react-hooks/exhaustive-deps
  const live = !!(st.data?.connected || st.data?.reported);
  useEffect(() => { if (live) onConnected?.(); }, [live]); // eslint-disable-line react-hooks/exhaustive-deps

  if (q.isLoading) return <div className="flex items-center gap-2 text-xs text-slate-500" data-sw-install="loading"><Loader2 className="h-4 w-4 animate-spin" />Preparing a one-time install command…</div>;
  if (q.isError) {
    const detail = (q.error as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
    return <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800" data-sw-install="error">Could not prepare the command{detail ? `: ${detail}` : '.'} <button className="font-semibold underline" onClick={() => q.refetch()}>Retry</button></div>;
  }
  const d = q.data;
  if (!d?.available || !d.install) {
    return <div className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs text-slate-600" data-sw-install="unavailable">{d?.reason ?? 'No agent for this software.'}</div>;
  }
  const all = (['linux', 'windows'] as const).filter((o) => d.install?.[o]);
  // the host's OS is known: only its command, no Linux tab on a Windows PC
  const oses = d.host_os && d.install[d.host_os] ? [d.host_os] : all;
  const pref = defaultOs ?? d.host_os ?? 'linux';   // the server's own OS when known; Linux only when it is not
  const cur = os && d.install[os] ? os : (d.install[pref] ? pref : oses[0]);
  const inst = d.install[cur]!;
  const doCopy = async (text: string, what: string) => { if (await copyText(text)) { setCopied(what); setTimeout(() => setCopied(null), 1500); } };

  return (
    <div className="space-y-2.5" data-sw-install="ready" data-sw-agent-id={agentId} data-sw-login={login ?? undefined}>
      {oses.length > 1 && <div className="flex items-center gap-1 rounded-lg border border-slate-200 p-0.5" role="tablist" aria-label="Operating system">
        {oses.map((o) => (
          <button key={o} type="button" role="tab" aria-selected={o === cur} onClick={() => setOs(o)} data-sw-os={o}
            className={`flex-1 rounded-md px-2 py-1 text-xs font-semibold transition ${o === cur ? 'bg-[#005B96] text-white' : 'text-slate-600 hover:bg-slate-100'}`}>
            {o === 'linux' ? 'Linux' : 'Windows'}
          </button>
        ))}
      </div>}
      <ol className="space-y-1.5 text-xs text-slate-700">
        {inst.steps.map((s, i) => (
          <li key={i} className="flex gap-2"><span className="grid h-4 w-4 shrink-0 place-items-center rounded-full bg-slate-100 text-[10px] font-bold text-slate-700">{i + 1}</span><span>{s}</span></li>
        ))}
      </ol>
      <div className="flex items-stretch gap-1.5">
        <code className="flex-1 select-all overflow-x-auto whitespace-nowrap rounded-md bg-slate-900 px-2.5 py-2 font-mono text-[10.5px] leading-5 text-slate-100" data-sw-command={cur}>{inst.command}</code>
        <button type="button" onClick={() => doCopy(inst.command, cur)} aria-label="Copy the install command"
          className="inline-flex shrink-0 items-center gap-1 rounded-md bg-[#005B96] px-2.5 text-xs font-semibold text-white hover:bg-[#004a7a]">
          <Copy className="h-3.5 w-3.5" />{copied === cur ? 'Copied' : 'Copy'}
        </button>
      </div>
      <SoftwareAgentStatus st={st.data} />
      <p className="flex items-center gap-1 text-[10.5px] text-slate-500">
        One-time token, valid 24 h{d.bound_asset_id ? ', bound to this software asset' : ', attaches to the software on the machine it runs on'}. ·
        <button type="button" className="inline-flex items-center gap-0.5 font-semibold text-[#005B96] hover:underline" onClick={() => { setNonce((n) => n + 1); }}><RefreshCw className="h-3 w-3" />New command</button>
      </p>
    </div>
  );
}
