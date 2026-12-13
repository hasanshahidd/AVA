'use client';

/**
 * The Agents page body (app/(dashboard)/agents): one view per tab. Installed = the fleet and the table; Install = the
 * agent library; Host = what the host agent reads with no agent of its own. Was one long page at /admin/agents.
 */
import { useMemo, useState } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { RefreshCw } from 'lucide-react';
import { agentsApi } from '@/lib/api';
import { useToast } from '@/components/ui/ToastProvider';
import { usePermissions } from '@/hooks/usePermissions';
import { Drill, FilterChips, LegendRows, StackBar, SmartSearch, TileMenu, usePageFilters, useUrlSmartSearch, merge, type Datum } from '@/components/interactive';
import { applyLocal } from '@/lib/interactive/localEntity';
import { toAgentRows } from '@/lib/interactive/cData';
import { AGENT_FACETS, AGENT_GET, agentStateLabel } from '@/lib/interactive/entities/agents';
import AgentLibrary from './_library';

type Agent = {
  id: number;
  agent_name: string;
  mode: 'collector' | 'endpoint';
  os_family?: string | null;
  hostname?: string | null;
  ip_address?: string | null;
  asset_id?: number | null;
  status: 'pending' | 'active' | 'stale' | 'revoked' | 'expired' | 'fleet';
  agent_version?: string | null;
  last_heartbeat_at?: string | null;
  last_result_at?: string | null;
  enrolled_at?: string | null;
  created_at?: string | null;
  kind?: string | null;
  spawned_from_agent_id?: number | null;
};

const STATUS_COLORS: Record<string, string> = {
  active: 'bg-emerald-50 text-emerald-700 border-emerald-200',
  pending: 'bg-amber-50 text-amber-700 border-amber-200',
  stale: 'bg-amber-50 text-amber-700 border-amber-200',
  revoked: 'bg-slate-100 text-slate-600 border-slate-300',
  expired: 'bg-slate-100 text-slate-500 border-slate-300',
  fleet: 'bg-indigo-50 text-indigo-700 border-indigo-200',
};

function fmtAgo(iso?: string | null): string {
  if (!iso) return 'never';
  const utc = /[zZ]$|[+-]\d{2}:?\d{2}$/.test(iso) ? iso : `${iso}Z`;
  const ms = Date.now() - new Date(utc).getTime();
  const s = Math.floor(ms / 1000);
  if (s < 60) return `${s}s ago`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ago`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h}h ago`;
  return `${Math.floor(h / 24)}d ago`;
}

const STALE_THRESHOLD_MS = 5 * 60 * 1000; // 5 minutes without heartbeat → stale

/** Derive effective status — active agents that haven't pinged in >5min
 * are visually flagged as stale even if backend still says 'active'. */
function effectiveStatus(a: { status: string; last_heartbeat_at?: string | null }): string {
  if (a.status !== 'active') return a.status;
  if (!a.last_heartbeat_at) return 'pending';
  const utc = /[zZ]$|[+-]\d{2}:?\d{2}$/.test(a.last_heartbeat_at)
    ? a.last_heartbeat_at : `${a.last_heartbeat_at}Z`;
  const ms = Date.now() - new Date(utc).getTime();
  return ms > STALE_THRESHOLD_MS ? 'stale' : 'active';
}

export type AgentsView = 'installed' | 'install' | 'host';
// retired: revoked on purpose, or an enrolment token that expired unused; hidden from the table until asked for
const RETIRED = new Set(['revoked', 'expired']);

export default function AgentsWorkspace({ view }: { view: AgentsView }) {
  const qc = useQueryClient();
  const toast = useToast();
  const { hasPermission, isLoading: permsLoading } = usePermissions();
  const canManageAgents = hasPermission('compliance:agents:manage');
  // Custom revoke modal state — replaces browser prompt+confirm
  const [revokeTarget, setRevokeTarget] = useState<Agent | null>(null);
  const [revokeReason, setRevokeReason] = useState('');
  const [expanded, setExpanded] = useState<Set<number>>(new Set());
  const [showRetired, setShowRetired] = useState(false);

  const q = useQuery<{ items: Agent[] }>({
    queryKey: ['agents'],
    queryFn: async () => (await agentsApi.list()).data,
    refetchInterval: 5000,
  });

  const revokeMut = useMutation({
    mutationFn: ({ id, reason }: { id: number; reason: string }) =>
      agentsApi.revoke(id, reason),
    onSuccess: (_res, vars) => {
      qc.invalidateQueries({ queryKey: ['agents'] });
      const target = agents.find(a => a.id === vars.id);
      toast.toast({ title: 'Agent revoked', message: target ? `${target.agent_name} can no longer push results.` : undefined, type: 'success' });
      setRevokeTarget(null);
      setRevokeReason('');
    },
    onError: () => toast.toast({ title: 'Revoke failed', type: 'error' }),
  });

  // Fleet search + filters live in the URL (?f.*); Ctrl+click on a fleet tile cross-filters the page (?pf.*).
  // Tiles, table and drawer count the same rows with the same matcher (lib/interactive: agents entity).
  const allAgents = q.data?.items ?? [];
  const [s, setS] = useUrlSmartSearch('pf', 'f');
  const pf = usePageFilters();
  const rows = useMemo(() => toAgentRows(allAgents), [allAgents]);
  const under = (d: Record<string, string> = {}) => applyLocal(rows, merge(pf.filters, d), AGENT_FACETS, AGENT_GET);
  const keep = new Set(applyLocal(rows, merge(pf.filters, s.filters), AGENT_FACETS, AGENT_GET, s.q, s.matchOn).map((r) => r.id));
  const filtering = !!s.q || Object.keys(s.filters).length > 0 || pf.active;
  const nRetired = allAgents.filter((a) => keep.has(a.id) && RETIRED.has(a.status)).length;
  // a search or filter shows every match, retired too; otherwise retired rows wait behind the switch
  const agents = allAgents.filter((a) => keep.has(a.id) && (filtering || showRetired || !RETIRED.has(a.status)));
  const fleet: { l: string; f: Record<string, string>; tone: string }[] = [
    { l: 'All agents', f: {}, tone: 'text-slate-900' },
    { l: 'Online', f: { state: 'active' }, tone: 'text-emerald-700' },
    { l: 'Stale', f: { state: 'stale' }, tone: 'text-amber-700' },
    { l: 'Pending enrolment', f: { state: 'pending' }, tone: 'text-amber-700' },
    { l: 'Outdated version', f: { outdated: '1' }, tone: 'text-rose-700' },
    { l: 'Never reported', f: { never_reported: '1' }, tone: 'text-rose-700' },
    { l: 'Revoked', f: { state: 'revoked' }, tone: 'text-slate-500' },
  ];
  const OS_COLORS = ['#005B96', '#0E9F6E', '#7C3AED', '#D97706', '#64748B'];
  const osParts: Datum[] = Array.from(new Set(rows.map((r) => (r.os_family || 'none').toLowerCase()))).sort().map((os, i) => ({
    key: os, label: os === 'none' ? 'Not reported' : os[0].toUpperCase() + os.slice(1), n: under({ os_family: os }).length, c: OS_COLORS[i % OS_COLORS.length], filters: { os_family: os },
  }));
  const verParts: Datum[] = Array.from(new Set(rows.map((r) => (r.agent_version || 'none').toLowerCase()))).sort().reverse().slice(0, 5).map((v, i) => ({
    key: v, label: v === 'none' ? 'Not reported' : `v${v}`, n: under({ agent_version: v }).length, c: OS_COLORS[i % OS_COLORS.length], filters: { agent_version: v },
  }));

  return (
    <div className="mx-auto max-w-[1600px] space-y-4 p-4">
      {!permsLoading && !canManageAgents && view !== 'host' && (
        <div className="rounded-lg border border-amber-200 bg-amber-50 px-4 py-2.5 text-sm text-amber-800">
          You need the <code className="rounded bg-amber-100 px-1">compliance:agents:manage</code> permission to install or revoke agents.
        </div>
      )}

      {/* The library: the Windows / Linux / macOS agents and the agents of products with their own login; everything
          without a login is listed once as read by the host agent. Each agent opens as Install / Dashboard / List. */}
      {view !== 'installed' && <AgentLibrary part={view === 'host' ? 'host' : 'agents'} canManage={canManageAgents} toast={toast} installed={(key) => {
        const rs = under({ library: key, installed: '1' });
        const lastSeen = rs.reduce<string | null>((m, r) => (r.last_heartbeat_at && (!m || r.last_heartbeat_at > m) ? r.last_heartbeat_at : m), null);
        return { n: rs.length, lastSeen, rows: rs };
      }} />}

      {view === 'installed' && <>
      {/* Fleet: every counter drills to the agents behind it; Ctrl+click filters the page */}
      <div><FilterChips entity="agents" label="Page filtered by" floating /></div>
      <div className="grid gap-3 lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)_minmax(0,1fr)]" data-agent-fleet>
        <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm" data-tile>
          <div className="mb-2 flex items-center justify-between"><h2 className="text-sm font-semibold text-slate-900">Fleet status</h2><TileMenu entity="agents" title="Fleet status" /></div>
          {q.isError && <p className="mb-2 text-xs text-rose-700" data-fleet-error>The agent list could not be loaded, so no fleet numbers are shown. <button onClick={() => q.refetch()} className="font-semibold underline">Retry</button></p>}
          <div className="grid grid-cols-4 gap-2 xl:grid-cols-7">
            {fleet.map((k) => { const n = under(k.f).length; return (
              <Drill key={k.l} as="div" entity="agents" filters={k.f} count={q.data ? n : undefined} label={k.l} variant="cell" className="cursor-pointer rounded-lg border border-slate-200 px-2.5 py-2 hover:border-primary-300">
                <div className={`text-lg font-semibold leading-none tabular-nums ${k.tone}`}>{q.data ? n : q.isError ? '—' : '…'}</div>
                <div className="mt-1 text-[10.5px] font-medium text-slate-500">{k.l}</div>
              </Drill>
            ); })}
          </div>
        </div>
        <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm" data-tile>
          <div className="mb-2 flex items-center justify-between"><h2 className="text-sm font-semibold text-slate-900">Agents by operating system</h2><TileMenu entity="agents" title="Agents by operating system" /></div>
          {osParts.length ? <><StackBar entity="agents" parts={osParts} label="Agents by operating system" /><div className="mt-2"><LegendRows entity="agents" parts={osParts} total={osParts.reduce((a, p) => a + p.n, 0)} /></div></> : <p className="text-xs text-slate-400">No agents yet.</p>}
        </div>
        <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm" data-tile>
          <div className="mb-2 flex items-center justify-between"><h2 className="text-sm font-semibold text-slate-900">Agents by version</h2><TileMenu entity="agents" title="Agents by version" /></div>
          {verParts.length ? <><StackBar entity="agents" parts={verParts} label="Agents by version" /><div className="mt-2"><LegendRows entity="agents" parts={verParts} total={verParts.reduce((a, p) => a + p.n, 0)} /></div></> : <p className="text-xs text-slate-400">No agents yet.</p>}
        </div>
      </div>

      {/* Installed agents */}
      <div className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
        <div className="border-b border-slate-200 px-5 py-3">
          <SmartSearch entity="agents" value={s} onChange={setS} chips={false} placeholder="Search agents: name, host name, IP, OS, version…" />
        </div>
        <div className="flex items-center justify-between gap-2 border-b border-slate-200 px-5 py-3">
          <h2 className="text-sm font-semibold text-slate-900">
            Installed agents
            {!q.isLoading && (   // the bar's "N of M", shown at 0 too
              <span className="ml-2 rounded-full bg-slate-100 px-1.5 py-0.5 text-[11px] font-medium text-slate-600"><span data-register-total={agents.length}>{agents.length}</span>{filtering ? ` of ${allAgents.length}` : ''}</span>
            )}
          </h2>
          <div className="flex items-center gap-4">
            {!filtering && nRetired > 0 && (
              <label className="inline-flex cursor-pointer items-center gap-1.5 text-xs text-slate-600" data-show-retired={nRetired}
                title="Revoked agents and enrolments that expired unused">
                <input type="checkbox" checked={showRetired} onChange={(e) => setShowRetired(e.target.checked)} className="h-3.5 w-3.5 accent-[#005B96]" />
                Show {nRetired} retired
              </label>
            )}
            <button
              onClick={() => q.refetch()}
              className="inline-flex items-center gap-1 text-xs text-slate-500 transition hover:text-primary-700"
            >
              <RefreshCw className="h-3.5 w-3.5" /> Refresh
            </button>
          </div>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="bg-slate-50 text-xs uppercase tracking-wide text-slate-600">
              <tr>
                <th className="text-left px-4 py-2.5">Agent</th>
                <th className="text-left px-4 py-2.5 w-32">Mode</th>
                <th className="text-left px-4 py-2.5 w-32">Host</th>
                <th className="text-left px-4 py-2.5 w-24">OS</th>
                <th className="text-left px-4 py-2.5 w-28">Status</th>
                <th className="text-left px-4 py-2.5 w-32">Last heartbeat</th>
                <th className="text-left px-4 py-2.5 w-32">Last results</th>
                <th className="text-right px-4 py-2.5 w-24">Action</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {q.isError && (
                <tr>
                  <td colSpan={8} className="px-4 py-10 text-center text-sm text-rose-700" data-register-state="error">
                    Could not load the installed agents. <button onClick={() => q.refetch()} className="font-semibold underline">Retry</button>
                  </td>
                </tr>
              )}
              {!q.isError && agents.length === 0 && allAgents.length > 0 && !filtering && (
                <tr>
                  <td colSpan={8} className="px-4 py-10 text-center text-sm text-slate-500" data-register-state="all-retired">
                    Every agent is retired (revoked or expired). <button onClick={() => setShowRetired(true)} className="font-semibold text-primary-700 underline">Show them</button>
                  </td>
                </tr>
              )}
              {!q.isError && agents.length === 0 && allAgents.length > 0 && filtering && (
                <tr>
                  <td colSpan={8} className="px-4 py-10 text-center text-sm text-slate-500" data-register-state="empty">
                    No agents match. <button onClick={() => { setS({ q: '', matchOn: [], filters: {} }); pf.clear(); }} className="font-semibold text-primary-700 underline">Clear filters</button>
                  </td>
                </tr>
              )}
              {!q.isError && allAgents.length === 0 && (
                <tr>
                  <td colSpan={8} className="px-4 py-12 text-center">
                    <div className="mx-auto max-w-sm">
                      <div className="mx-auto mb-3 grid h-12 w-12 place-items-center rounded-full bg-slate-100 text-2xl">🤖</div>
                      <div className="text-sm font-medium text-slate-900">No agents installed yet</div>
                      <p className="mt-1 text-xs text-slate-500">
                        Open the Install an agent tab, download an installer and run it on a host. It appears here within a
                        minute of enrolling, then inventories and scans on schedule.
                      </p>
                    </div>
                  </td>
                </tr>
              )}
              {(() => {
                const kidsBy = new Map<number, Agent[]>();
                const top: Agent[] = [];
                for (const a of agents) {
                  if (a.spawned_from_agent_id && agents.some((p) => p.id === a.spawned_from_agent_id)) {
                    const arr = kidsBy.get(a.spawned_from_agent_id) ?? [];
                    arr.push(a); kidsBy.set(a.spawned_from_agent_id, arr);
                  } else { top.push(a); }
                }
                const restCells = (a: Agent) => (
                  <>
                    <td className="px-4 py-3 text-xs text-slate-700 capitalize">{a.mode}</td>
                    <td className="px-4 py-3 font-mono text-xs text-slate-700">
                      {a.hostname
                        ? (a.asset_id != null
                          ? <a href={`/assets/${a.asset_id}`} className="text-primary-700 hover:underline" title="Open this host in Inventory (hardware and software telemetry)">{a.hostname}</a>
                          : a.hostname)
                        : <span className="text-slate-400">—</span>}
                    </td>
                    <td className="px-4 py-3 text-xs text-slate-700 capitalize">
                      <Drill entity="agents" filters={{ os_family: (a.os_family || 'none').toLowerCase() }} count={under({ os_family: (a.os_family || 'none').toLowerCase() }).length} label={`Agents · OS: ${a.os_family || 'not reported'}`} variant="text" className="border-0 bg-transparent p-0 capitalize">{a.os_family || '—'}</Drill>
                    </td>
                    <td className="px-4 py-3">
                      {(() => {
                        const eff = effectiveStatus(a);
                        const isStale = eff === 'stale' && a.status === 'active';
                        return (
                          <Drill entity="agents" filters={{ state: eff }} count={under({ state: eff }).length} label={`Agents · State: ${agentStateLabel(eff)}`} variant="none" className="border-0 bg-transparent p-0">
                            <span
                              className={`px-2 py-0.5 rounded-full text-[10px] font-medium border uppercase ${STATUS_COLORS[eff] ?? 'bg-slate-100 text-slate-600 border-slate-200'}`}
                              title={isStale ? 'Heartbeat not received in 5+ minutes' : undefined}
                            >
                              {eff}
                            </span>
                          </Drill>
                        );
                      })()}
                    </td>
                    <td className="px-4 py-3 text-xs text-slate-600">{fmtAgo(a.last_heartbeat_at)}</td>
                    <td className="px-4 py-3 text-xs text-slate-600">{fmtAgo(a.last_result_at)}</td>
                    <td className="px-4 py-3 text-right">
                      {a.status === 'revoked' ? (
                        <span className="text-xs text-slate-400">revoked</span>
                      ) : (
                        <button
                          onClick={() => { setRevokeTarget(a); setRevokeReason(''); }}
                          className="text-xs text-rose-600 hover:underline"
                        >
                          Revoke
                        </button>
                      )}
                    </td>
                  </>
                );
                return top.flatMap((a) => {
                  const kids = kidsBy.get(a.id) ?? [];
                  const isOpen = expanded.has(a.id);
                  const parent = (
                    <tr key={a.id} className="hover:bg-slate-50">
                      <td className="px-4 py-3">
                        <div className="flex items-center gap-2">
                          {kids.length > 0 ? (
                            <button
                              onClick={() => setExpanded((pr) => { const n = new Set(pr); if (n.has(a.id)) n.delete(a.id); else n.add(a.id); return n; })}
                              className="text-slate-400 hover:text-slate-700 text-xs w-3"
                            >{isOpen ? '▾' : '▸'}</button>
                          ) : <span className="inline-block w-3" />}
                          <div>
                            <div className="font-medium text-slate-900">{a.agent_name}</div>
                            {kids.length > 0 && (
                              <div className="text-[10px] text-indigo-600">{kids.length} device{kids.length > 1 ? 's' : ''} enrolled</div>
                            )}
                            {a.agent_version && <div className="text-[10px] text-slate-500">v{a.agent_version}</div>}
                          </div>
                        </div>
                      </td>
                      {restCells(a)}
                    </tr>
                  );
                  const childRows = isOpen ? kids.map((c) => (
                    <tr key={c.id} className="bg-slate-50/60">
                      <td className="px-4 py-3">
                        <div className="pl-7">
                          <div className="font-medium text-slate-800 text-sm">{c.agent_name}</div>
                          {c.agent_version && <div className="text-[10px] text-slate-500">v{c.agent_version}</div>}
                        </div>
                      </td>
                      {restCells(c)}
                    </tr>
                  )) : [];
                  return [parent, ...childRows];
                });
              })()}
            </tbody>
          </table>
        </div>
      </div>

      </>}

      {/* Custom revoke modal — replaces browser confirm() */}
      {revokeTarget && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4">
          <div className="bg-white rounded-xl shadow-2xl w-full max-w-md p-6">
            <h3 className="text-lg font-semibold text-slate-900 mb-1">Revoke agent?</h3>
            <p className="text-sm text-slate-600 mb-4">
              <strong>{revokeTarget.agent_name}</strong>'s next heartbeat will be
              rejected and it will lose access to the backend. Asset records remain
              intact; only the agent's push capability is killed.
            </p>
            <label className="block text-xs font-medium text-slate-700 mb-1">
              Reason (optional)
            </label>
            <textarea
              value={revokeReason}
              onChange={(e) => setRevokeReason(e.target.value)}
              placeholder="e.g. Replaced by new build, host decommissioned…"
              rows={3}
              className="w-full px-3 py-2 border border-slate-300 rounded-md text-sm focus:outline-none focus:border-rose-500 focus:ring-1 focus:ring-rose-500"
            />
            <div className="flex justify-end gap-2 mt-5">
              <button
                onClick={() => { setRevokeTarget(null); setRevokeReason(''); }}
                className="px-4 py-1.5 text-sm border border-slate-300 rounded-md hover:bg-slate-50"
              >
                Cancel
              </button>
              <button
                onClick={() => revokeMut.mutate({ id: revokeTarget.id, reason: revokeReason })}
                disabled={revokeMut.isPending}
                className="px-4 py-1.5 text-sm bg-rose-600 text-white rounded-md hover:bg-rose-700 disabled:opacity-50"
              >
                {revokeMut.isPending ? 'Revoking…' : 'Revoke agent'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
