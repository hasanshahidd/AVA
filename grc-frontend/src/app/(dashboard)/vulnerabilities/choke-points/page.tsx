'use client';

/**
 * CTEM Phase 4 — Choke points.
 *
 * Findings ranked by how many VIABLE attack chains their remediation severs
 * (a CVE on many assets is the choke point). Every rank decomposes to the
 * exact chains it breaks — explainability is the whole feature, the
 * difference from a black-box score. The view carries computed_at (a stale
 * list must show its age) and coverage honesty (a short list is
 * coverage-limited, not broken), and NEVER sums chain counts across findings.
 */

import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import Link from 'next/link';
import { vulnManagementApi } from '@/lib/api';
import { usePermissions } from '@/hooks/usePermissions';
import { Drill, getEntity } from '@/components/interactive';
import { FindingsNum } from '@/components/interactive/FindingsNum';
import { findingsSummary } from '@/lib/interactive/api';
import type { Filters } from '@/lib/interactive/filters';

// Attack-path state of every distinct finding (all states), counted on the finding basis itself so each
// number IS the total of the list it opens. (The engine's own coverage counters also count advisory rows.)

/** The assets on a choke point's chains. A chain can sit on an ad-hoc scan target, which is not in the asset
 *  inventory: the number opens the inventory list only when that list holds every one of them. */
function ChainAssets({ ids, label, children, className }: { ids: number[]; label: string; children: React.ReactNode; className?: string }) {
  const f: Filters = { id: ids.join(',') || '0' };
  const q = useQuery({ queryKey: ['idash', 'choke-assets', f.id], queryFn: async () => (await getEntity('assets')!.fetch(f, { skip: 0, limit: 1 })).total, staleTime: 60_000 });
  if (q.data !== ids.length) {
    if (q.data == null) return <Drill as="span" variant="text" scope="none" entity="assets" filters={f} count={ids.length} label={label} title={label} className={className}>{children}</Drill>;
    return <Drill as="span" variant="text" scope="none" entity="assets" disabled data-findings-num-plain="" className={className} label={`${label} (${ids.length - q.data} of ${ids.length} ${ids.length === 1 ? 'is an ad-hoc scan target' : 'are ad-hoc scan targets'}, not in the inventory)`}>{children}</Drill>;
  }
  return <Drill as="span" variant="text" scope="none" entity="assets" filters={f} count={ids.length} label={label} title={label} className={className}>{children}</Drill>;
}
const REACH: { key: string; label: string; hint: string }[] = [
  { key: 'reachable', label: 'Viable chain', hint: 'distinct findings with at least one viable chain' },
  { key: 'not_calculated', label: 'No chain stored', hint: 'attack path not calculated yet (generation)' },
  { key: 'severed', label: 'Severed', hint: 'every way in is blocked on the asset: real posture' },
  { key: 'undeterminable', label: 'Cannot derive', hint: 'no CWE or CVSS vector to reason from: a data gap' },
];
function ReachCount({ bucket, label }: { bucket?: string; label: string }) {
  const f: Filters = { state: 'all', ...(bucket ? { reach: bucket } : {}) };
  const q = useQuery({ queryKey: ['idash', 'choke-reach', bucket ?? 'all'], queryFn: () => findingsSummary(f), staleTime: 60_000 });
  if (!q.data) return <span className="text-slate-300">…</span>;
  return <Drill as="span" variant="text" scope="none" entity="findings" filters={f} count={q.data.total} label={label} title={label}>{q.data.total}</Drill>;
}
import {
  Crosshair, RefreshCw, Loader2, ChevronDown, ChevronRight, AlertTriangle,
} from 'lucide-react';
import { BackLink } from '@/components/interactive/BackLink';

interface Chain { asset_id: number; snapshot_id: number; verdict: string }
interface Entry {
  vulnerability_id: number; vuln_id?: string; title?: string; severity?: string;
  chain_count: number; rank: number; chains: Chain[];
}

const SEV: Record<string, string> = {
  critical: 'bg-rose-50 text-rose-700', high: 'bg-orange-50 text-orange-700',
  medium: 'bg-amber-50 text-amber-700', low: 'bg-emerald-50 text-emerald-700',
  info: 'bg-slate-50 text-slate-600',
};

export default function ChokePointsPage() {
  const queryClient = useQueryClient();
  const { hasPermission } = usePermissions();
  const canEdit = hasPermission('vulnerabilities:vulnerability_register:edit');
  const [expanded, setExpanded] = useState<number | null>(null);

  const { data, isLoading } = useQuery({
    queryKey: ['choke-points'],
    queryFn: async () => (await vulnManagementApi.vulnerabilities.chokePoints()).data,
  });

  const recompute = useMutation({
    mutationFn: async () => (await vulnManagementApi.vulnerabilities.recomputeChokePoints()).data,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['choke-points'] }),
  });

  const snapshot = data?.snapshot;
  const entries: Entry[] = snapshot?.entries || [];
  const cov = data?.coverage;

  return (
    <div data-choke className="h-full overflow-y-auto space-y-4">
      <div className="flex items-start justify-between gap-4 flex-wrap">
        <div>
          <h1 className="text-lg font-semibold text-slate-900 flex items-center gap-2">
            <Crosshair className="h-5 w-5 text-primary-600" strokeWidth={1.75} />
            Choke points
          </h1>
          <p className="text-sm text-slate-500 max-w-2xl mt-0.5">
            Findings ranked by the reach of a single fix: how many <em>viable</em> attack chains
            (a latest verdict of likely or possible) their remediation severs at once — widest
            reach first. Not a convergence node in the classic sense; this schema stores one
            chain per finding-on-asset, so a widespread finding is the lever. Click a row for the
            exact chains it breaks.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <BackLink fallback="/vulnerabilities?pane=reg" fallbackLabel="Register" icon="←" prefix="" className="text-xs text-slate-500 hover:text-slate-800" />
          {canEdit && (
            <button
              onClick={() => recompute.mutate()}
              disabled={recompute.isPending}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            >
              {recompute.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
              Recompute
            </button>
          )}
        </div>
      </div>

      {/* computed_at + coverage honesty */}
      {snapshot?.computed_at && (
        <p className="text-[11px] text-slate-400">
          Computed {new Date(snapshot.computed_at).toLocaleString()}
          {snapshot.algorithm_version ? ` · ${snapshot.algorithm_version}` : ''}
        </p>
      )}
      {cov && (
        <section data-tile aria-label="Findings by attack-path state" className="rounded-md border border-slate-200 bg-slate-50/60 p-2.5">
          <div className="flex items-stretch gap-5 flex-wrap">
            <div><div className="text-[10px] uppercase tracking-wide text-slate-500">Findings · distinct, all states</div><div className="text-lg font-semibold text-slate-900 tabular-nums"><ReachCount label="All findings (distinct, every state)" /></div></div>
            {REACH.map((r) => (
              <div key={r.key} title={r.hint}><div className="text-[10px] uppercase tracking-wide text-slate-500">{r.label}</div><div className="text-lg font-semibold text-slate-900 tabular-nums"><ReachCount bucket={r.key} label={`Findings · ${r.label.toLowerCase()} (${r.hint})`} /></div><div className="text-[10px] text-slate-400">{r.hint}</div></div>
            ))}
            <div><div className="text-[10px] uppercase tracking-wide text-slate-500">Viable chains</div><div className="text-lg font-semibold text-slate-900 tabular-nums" title="Chains are per finding-on-asset; this is the sum over the ranked list below"><button type="button" className="cursor-pointer hover:text-[#005B96] hover:underline" title="Show the ranked list these chains add up from" onClick={() => document.querySelector('[data-choke-list]')?.scrollIntoView({ behavior: 'smooth', block: 'start' })}>{cov.total_viable_chains}</button></div><div className="text-[10px] text-slate-400">sum of the list below</div></div>
          </div>
          <p className="mt-2 flex items-start gap-1.5 text-[11px] text-slate-500">
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-slate-400" strokeWidth={1.75} />
            Three levers move the ranked list, not one: chain generation, severance (real posture, not a fixable gap) and derivability (enrichment helps only when the finding has a CVE). A short list is coverage-limited, not broken.
          </p>
        </section>
      )}

      {isLoading ? (
        <div className="flex items-center gap-2 py-10 justify-center text-slate-500">
          <Loader2 className="h-5 w-5 animate-spin" /> Loading…
        </div>
      ) : entries.length === 0 ? (
        <div className="rounded-xl border border-slate-200 bg-slate-50/60 p-8 text-center text-sm text-slate-500">
          No ranked choke points — no finding currently has a <em>viable</em> stored attack chain.
          <span className="block mt-2 text-xs text-slate-400">The counters above open the findings in each state.</span>
        </div>
      ) : (
        <>
        <p className="m-0 text-[11.5px] text-slate-500">Ranked list: <b className="tabular-nums text-slate-700">{entries.length}</b> stored finding {entries.length === 1 ? 'record' : 'records'} with a viable chain, widest reach first. A finding found on several hosts or scans has one record each, so this can exceed the distinct count above. Each finding sits in one state above (viable chain first).</p>
        <div data-choke-list className="rounded-xl border border-slate-200 bg-white divide-y divide-slate-100">
          {entries.map((e) => (
            <div key={e.vulnerability_id}>
              <div className="flex items-center hover:bg-slate-50">
              <button
                onClick={() => setExpanded(expanded === e.vulnerability_id ? null : e.vulnerability_id)}
                className="flex flex-1 min-w-0 items-center gap-3 px-4 py-3 text-left"
              >
                <span className="w-7 text-center text-sm font-bold text-slate-400 tabular-nums">#{e.rank}</span>
                {expanded === e.vulnerability_id
                  ? <ChevronDown className="h-4 w-4 text-slate-400" />
                  : <ChevronRight className="h-4 w-4 text-slate-400" />}
                <span className="flex-1 min-w-0">
                  <Link
                    href={`/vulnerabilities/${e.vulnerability_id}`}
                    onClick={(ev) => ev.stopPropagation()}
                    className="text-sm text-slate-800 hover:text-primary-600 truncate block"
                  >
                    {e.title || e.vuln_id || `Finding ${e.vulnerability_id}`}
                  </Link>
                </span>
                {e.severity && (
                  <span className={`rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase ${SEV[e.severity] || SEV.info}`}>
                    {e.severity}
                  </span>
                )}
                <span className="shrink-0 text-sm font-semibold text-slate-900 tabular-nums">
                  breaks {e.chain_count} chain{e.chain_count === 1 ? '' : 's'}
                </span>
              </button>
              <span className="shrink-0 pr-4 text-xs text-slate-500 flex items-center gap-3 tabular-nums">
                <span><FindingsNum n={1} filters={{ ids: String(e.vulnerability_id), raw: '1', state: 'all' }} label={`The finding behind choke point #${e.rank}: ${e.title || e.vuln_id || e.vulnerability_id}`} /> finding</span>
                <span><ChainAssets ids={Array.from(new Set(e.chains.map((c) => c.asset_id)))} label={`Assets behind choke point #${e.rank} · ${e.title || e.vuln_id || ''}`}>{new Set(e.chains.map((c) => c.asset_id)).size}</ChainAssets> asset{new Set(e.chains.map((c) => c.asset_id)).size === 1 ? '' : 's'}</span>
              </span>
              </div>
              {expanded === e.vulnerability_id && (
                <div className="bg-slate-50/50 px-4 py-3 pl-14">
                  <p className="text-[11px] font-medium text-slate-500 mb-1.5">
                    Fixing this finding severs these {e.chains.length} viable chain(s):
                  </p>
                  <ul className="space-y-1">
                    {e.chains.map((ch) => (
                      <li key={ch.snapshot_id} className="text-xs text-slate-600 flex items-center gap-2">
                        <ChainAssets ids={[ch.asset_id]} label={`Asset on the chain · choke point #${e.rank}`}
                          className="inline-flex rounded-full bg-white border border-slate-200 px-1.5 py-0 text-[10px] font-mono">
                          asset {ch.asset_id}
                        </ChainAssets>
                        <span className={`inline-flex rounded-full px-1.5 py-0 text-[10px] font-semibold ${
                          ch.verdict === 'likely' ? 'bg-rose-50 text-rose-700' : 'bg-amber-50 text-amber-700'
                        }`}>
                          {ch.verdict}
                        </span>
                        <span className="text-slate-400">snapshot #{ch.snapshot_id}</span>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          ))}
        </div>
        </>
      )}
    </div>
  );
}
