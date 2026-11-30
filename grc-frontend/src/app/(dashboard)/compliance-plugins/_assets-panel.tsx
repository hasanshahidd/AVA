'use client';

import { useEffect, useMemo, useRef, useState } from 'react';
import Link from 'next/link';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { ListBar, ListEmpty, useListSearch, type ListDef } from '@/lib/interactive/cardSearch';
import { Mark } from '@/lib/interactive/mark';
import { Drill } from '@/components/interactive/Drill';
import { compliancePluginsApi } from '@/lib/api';
import { cisCoverage } from '@/lib/cisCoverage';
import ScanProgressModal from './_scan-progress-modal';

type AssetRow = {
  id: number;
  name: string;
  host_name?: string | null;
  ip_address?: string | null;
  asset_type?: string | null;
  criticality?: string | null;
  owner_name?: string | null;
  status?: string | null;
  os_family: string;
  runner_type?: string | null;
  connection_id?: number | null;
  has_connection: boolean;
  last_scan_at?: string | null;
  scanned_rules: number;
  passed: number;
  failed: number;
  errored: number;
  pass_rate: number;
  applicable_rules?: number;
};

/** The CIS pass % rule: passed / (passed + failed); null when nothing has a pass or fail verdict. */
function passRate(a: { passed: number; failed: number }): number | null {
  const n = (a.passed || 0) + (a.failed || 0);
  return n > 0 ? Math.round(((a.passed || 0) / n) * 100) : null;
}

type AssetGroup = {
  os_family: string;
  label: string;
  count: number;
  assets: AssetRow[];
};

type Overview = {
  groups: AssetGroup[];
  totals: {
    assets: number;
    scanned: number;
    unscanned: number;
    avg_pass_rate: number;
    total_rules: number;
  };
};

const FAMILY_ICONS: Record<string, string> = {
  windows_server: '🪟',
  windows_workstation: '💻',
  linux_server: '🐧',
  aws_account: '☁️',
  azure_account: '☁️',
  gcp_account: '☁️',
  vmware_host: '📦',
  network_device: '🔌',
  database: '🗄️',
  container: '🐳',
  unclassified: '❓',
};

const FAMILY_ACCENT: Record<string, string> = {
  windows_server: 'border-blue-200 bg-blue-50/50',
  windows_workstation: 'border-blue-200 bg-blue-50/30',
  linux_server: 'border-orange-200 bg-orange-50/50',
  aws_account: 'border-amber-200 bg-amber-50/50',
  azure_account: 'border-sky-200 bg-sky-50/50',
  gcp_account: 'border-emerald-200 bg-emerald-50/50',
  vmware_host: 'border-violet-200 bg-violet-50/50',
  network_device: 'border-pink-200 bg-pink-50/50',
  database: 'border-indigo-200 bg-indigo-50/50',
  container: 'border-cyan-200 bg-cyan-50/50',
  unclassified: 'border-gray-200 bg-gray-50',
};

const CRIT_COLORS: Record<string, string> = {
  critical: 'bg-red-100 text-red-800 border-red-200',
  high: 'bg-orange-100 text-orange-800 border-orange-200',
  medium: 'bg-yellow-100 text-yellow-800 border-yellow-200',
  low: 'bg-green-100 text-green-800 border-green-200',
};

function fmtAgo(iso?: string | null): string {
  if (!iso) return 'never';
  // Backend returns naive UTC ("2026-05-15T10:59:32" without Z) — JS would
  // otherwise parse as local time and report 5h offset on PKT clocks.
  const utc = /[zZ]$|[+-]\d{2}:?\d{2}$/.test(iso) ? iso : `${iso}Z`;
  const t = new Date(utc).getTime();
  const ms = Date.now() - t;
  const s = Math.floor(ms / 1000);
  if (s < 60) return `${s}s ago`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ago`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h}h ago`;
  const d = Math.floor(h / 24);
  return `${d}d ago`;
}

type ScanProgress = {
  assetId: number;
  startedAtIso: string;
  completed: number;
  total: number;
};

/** What the search on the CIS assets view looks through: the inventory assets with their CIS coverage. */
const CIS_ASSETS: ListDef<AssetRow & { family: string; familyLabel: string }> = {
  key: 'cis-assets', scope: 'assets and their CIS coverage',
  fields: [
    { key: 'name', label: 'Asset', get: (a) => a.name }, { key: 'host', label: 'Host / IP', get: (a) => [a.host_name, a.ip_address] },
    { key: 'owner_name', label: 'Owner', get: (a) => a.owner_name }, { key: 'familyLabel', label: 'OS group', get: (a) => a.familyLabel },
  ],
  facets: [
    { key: 'family', label: 'OS group', type: 'enum', get: (a) => a.familyLabel },
    { key: 'criticality', label: 'Criticality', type: 'enum', get: (a) => a.criticality },
    { key: 'scanned', label: 'CIS scan', type: 'bool', trueLabel: 'Scanned assets', falseLabel: 'Assets never scanned', get: (a) => !!a.last_scan_at },
    { key: 'has_connection', label: 'Connection', type: 'bool', trueLabel: 'Assets with a saved connection', falseLabel: 'Assets with no connection', get: (a) => !!a.has_connection },
    { key: 'has_failures', label: 'Failed rules', type: 'bool', trueLabel: 'Assets with failed rules', falseLabel: 'Assets with no failed rule', get: (a) => (a.failed ?? 0) > 0 },
    { key: 'pass_rate', label: 'Pass rate', type: 'range', unit: '%', options: [{ value: '..50', label: 'Below 50 %' }, { value: '50..80', label: '50–80 %' }, { value: '80..', label: '80 % or more' }], get: (a) => passRate(a) ?? NaN },
  ],
};

export default function AssetsPanel() {
  const qc = useQueryClient();
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});
  const [progress, setProgress] = useState<ScanProgress | null>(null);

  const q = useQuery<Overview>({
    queryKey: ['compliance-plugins.assets-overview'],
    queryFn: async () => (await compliancePluginsApi.assetsOverview()).data,
    refetchInterval: 15000,
  });

  // Poll runs while a scan is active. The modal stays open until polling
  // sees the scan finish (done >= total OR no new runs in ~45s) — not
  // when the HTTP request returns. The Express proxy gives up at 2 min on
  // a 7-min scan, so mutation-driven cleanup would close the modal early.
  useEffect(() => {
    if (!progress) return;
    let cancelled = false;
    let idleTicks = 0;
    const tick = async () => {
      if (cancelled) return;
      try {
        const r = await compliancePluginsApi.listRuns({
          asset_id: progress.assetId,
          limit: 2000,
        });
        const since = new Date(progress.startedAtIso).getTime();
        const done = (r.data.runs ?? []).filter((x: { started_at?: string | null; status?: string }) => {
          if (!x.started_at) return false;
          const startedRaw = x.started_at;
          const startedUtc = /[zZ]$|[+-]\d{2}:?\d{2}$/.test(startedRaw)
            ? startedRaw
            : `${startedRaw}Z`;
          if (new Date(startedUtc).getTime() < since) return false;
          return x.status === 'passed' || x.status === 'failed' || x.status === 'error';
        }).length;
        setProgress((p) => {
          if (!p) return p;
          if (done >= p.total) {
            setTimeout(() => setProgress(null), 1500);
          }
          if (done === p.completed) {
            idleTicks += 1;
            if (idleTicks >= 15) setTimeout(() => setProgress(null), 1000);
          } else {
            idleTicks = 0;
          }
          return { ...p, completed: done };
        });
        qc.invalidateQueries({ queryKey: ['compliance-plugins.assets-overview'] });
      } catch {
        /* network blip — retry on next tick */
      }
    };
    tick();
    const id = setInterval(tick, 2500);
    return () => {
      cancelled = true;
      clearInterval(id);
    };
  }, [progress?.assetId, progress?.startedAtIso, qc]);

  const totalRules = q.data?.totals.total_rules ?? 424;
  // mean of the per-asset pass rates, over assets that have at least one pass or fail
  const rated = (q.data?.groups ?? []).flatMap((g) => g.assets).map(passRate).filter((r): r is number => r !== null);
  const avgRate = rated.length ? Math.round(rated.reduce((s, r) => s + r, 0) / rated.length) : null;

  const scanMut = useMutation({
    mutationFn: (assetId: number) =>
      compliancePluginsApi.scanAll({ asset_id: assetId }),
    onMutate: (id) => {
      setProgress({
        assetId: id,
        startedAtIso: new Date().toISOString(),
        completed: 0,
        total: totalRules,
      });
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['compliance-plugins.assets-overview'] });
    },
    // No onSettled cleanup — modal closes when polling detects completion.
  });

  const totals = q.data?.totals;
  const allGroups = useMemo(() => q.data?.groups ?? [], [q.data]);
  // One search over every asset of every OS group (URL: ?c.cis-assets.*); the groups below show what matches.
  const flat = useMemo(() => allGroups.flatMap((g) => g.assets.map((a) => ({ ...a, family: g.os_family, familyLabel: g.label }))), [allGroups]);
  const L = useListSearch(CIS_ASSETS, flat);
  const groups = useMemo(() => allGroups
    .map((g) => { const assets = L.rows.filter((a) => a.family === g.os_family); return { ...g, assets, count: assets.length }; })
    .filter((g) => !L.active || g.assets.length > 0), [allGroups, L.rows, L.active]);

  // Asset name for the modal's "Currently scanning" line — looked up
  // from the overview groups so the modal labels the right host without
  // hitting the API again.
  const scanningAssetName = useMemo(() => {
    if (!progress) return null;
    for (const g of groups) {
      for (const a of g.assets) {
        if (a.id === progress.assetId) {
          return a.host_name ? `${a.name} (${a.host_name})` : a.name;
        }
      }
    }
    return `Asset #${progress.assetId}`;
  }, [progress?.assetId, groups]);

  return (
    <div className="space-y-6">
      <ScanProgressModal
        open={progress !== null}
        title="Scanning asset"
        completed={progress?.completed ?? 0}
        total={progress?.total ?? 0}
        currentAssetName={scanningAssetName}
        scope="asset"
      />
      {/* KPI strip */}
      <div className="grid grid-cols-1 sm:grid-cols-4 gap-3">
        {/* the total lists every asset below (clears the scanned / unscanned filter) */}
        <button type="button" data-scan-tile="all" data-count={totals?.assets ?? ''} onClick={() => L.setS({ ...L.s, filters: Object.fromEntries(Object.entries(L.s.filters).filter(([k]) => k !== 'scanned')) })}
          title={`${totals?.assets ?? 0} assets: click to list them all below`}
          className="bg-white border border-gray-200 rounded-lg p-4 shadow-sm text-left cursor-pointer hover:border-blue-400">
          <div className="text-xs uppercase tracking-wide text-gray-500">Total Assets</div>
          <div className="mt-1 text-2xl font-semibold text-gray-900">
            {totals?.assets ?? '—'}
          </div>
        </button>
        {([['1', 'Scanned', 'text-green-700', totals?.scanned], ['0', 'Unscanned', 'text-amber-700', totals?.unscanned]] as const).map(([v, label, color, n]) => (
          <button key={v} type="button" data-scan-tile={v} data-count={n ?? ''} aria-pressed={L.s.filters.scanned === v} onClick={() => L.toggle('scanned', v)}
            title={`${n ?? 0} ${label.toLowerCase()} assets — click to ${L.s.filters.scanned === v ? 'clear the filter' : 'list them below'}`}
            className={`bg-white border rounded-lg p-4 shadow-sm text-left cursor-pointer hover:border-blue-400 ${L.s.filters.scanned === v ? 'border-blue-500 ring-1 ring-blue-300' : 'border-gray-200'}`}>
            <div className="text-xs uppercase tracking-wide text-gray-500">{label}</div>
            <div className={`mt-1 text-2xl font-semibold ${color}`}>{n ?? '—'}</div>
          </button>
        ))}
        <div className="bg-white border border-gray-200 rounded-lg p-4 shadow-sm">
          <div className="text-xs uppercase tracking-wide text-gray-500">Avg Pass Rate</div>
          <div className="mt-1 text-2xl font-semibold text-blue-700" data-avg-pass-rate={avgRate ?? ''}>
            {avgRate !== null ? <Drill entity="cisAssets" scope="none" filters={{ coverage: 'scanned' }} count={rated.length} label="Scanned assets behind the average pass rate" variant="text" as="span">{`${avgRate}%`}</Drill> : '—'}
          </div>
          <div className="text-xs text-gray-500 mt-0.5" data-avg-basis={rated.length}>
            {avgRate !== null ? `mean pass rate of the ${rated.length} asset${rated.length === 1 ? '' : 's'} with a pass or fail result` : 'no asset has a pass or fail result yet'}
            <span className="block text-[10px] font-normal text-gray-500" data-cis-basis>host benchmark only; software-benchmark manual attestations are on each asset&apos;s Compliance tab</span>
          </div>
        </div>
      </div>

      {flat.length > 0 && <ListBar def={CIS_ASSETS} list={L} slash />}
      <ListEmpty def={CIS_ASSETS} list={L} />

      {q.isLoading && (
        <div className="text-sm text-gray-500">Loading assets…</div>
      )}

      {!q.isLoading && allGroups.length === 0 && (
        <div className="bg-white border border-dashed border-gray-300 rounded-lg p-10 text-center">
          <div className="text-4xl mb-3">📋</div>
          <h3 className="text-lg font-medium text-gray-900 mb-1">
            No assets in this tenant yet
          </h3>
          <p className="text-sm text-gray-500 max-w-md mx-auto">
            Add assets to your IT inventory first, then they'll appear here
            grouped by OS so you can run CIS benchmarks against each one.
          </p>
          <Link
            href="/assets"
            className="inline-block mt-4 px-4 py-2 bg-blue-600 text-white text-sm rounded-md hover:bg-blue-700"
          >
            Go to IT Assets →
          </Link>
        </div>
      )}

      {/* Groups */}
      {groups.map((g) => {
        const isCollapsed = collapsed[g.os_family] === true;
        return (
          <div
            key={g.os_family}
            className={`border rounded-lg shadow-sm ${FAMILY_ACCENT[g.os_family] ?? 'border-gray-200 bg-white'}`}
          >
            <button
              onClick={() =>
                setCollapsed((c) => ({ ...c, [g.os_family]: !isCollapsed }))
              }
              className="w-full flex items-center justify-between px-4 py-3 text-left"
            >
              <div className="flex items-center gap-3">
                <span className="text-2xl">{FAMILY_ICONS[g.os_family] ?? '📦'}</span>
                <div>
                  <h3 className="text-base font-semibold text-gray-900">{g.label}</h3>
                  <p className="text-xs text-gray-600">
                    {g.count} asset{g.count === 1 ? '' : 's'}
                  </p>
                </div>
              </div>
              <span className="text-gray-400 text-sm">
                {isCollapsed ? '▸ expand' : '▾ collapse'}
              </span>
            </button>

            {!isCollapsed && (
              <div className="overflow-x-auto border-t border-gray-200 bg-white rounded-b-lg">
                <table className="w-full text-sm">
                  <thead className="bg-gray-50 text-xs uppercase tracking-wide text-gray-600">
                    <tr>
                      <th className="text-left px-4 py-2">Asset</th>
                      <th className="text-left px-4 py-2">Host / IP</th>
                      <th className="text-left px-4 py-2">Criticality</th>
                      <th className="text-left px-4 py-2">Connection</th>
                      <th className="text-left px-4 py-2">Last Scan</th>
                      <th className="text-left px-4 py-2">Pass Rate</th>
                      <th className="text-right px-4 py-2">Actions</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-gray-100">
                    {g.assets.map((a) => (
                      <tr key={a.id} className="hover:bg-gray-50">
                        <td className="px-4 py-3">
                          <Link
                            href={`/compliance-plugins/asset/${a.id}`}
                            className="font-medium text-blue-700 hover:underline"
                          >
                            <Mark text={a.name} q={L.q} />
                          </Link>
                          {a.owner_name && (
                            <div className="text-xs text-gray-500 mt-0.5">
                              Owner: {a.owner_name}
                            </div>
                          )}
                        </td>
                        <td className="px-4 py-3 font-mono text-xs text-gray-700 break-all">
                          {a.host_name || a.ip_address || (
                            <span className="text-gray-400 italic">—</span>
                          )}
                        </td>
                        <td className="px-4 py-3">
                          {a.criticality ? (
                            <span
                              className={`px-2 py-0.5 rounded-full text-xs font-medium border ${
                                CRIT_COLORS[a.criticality.toLowerCase()] ??
                                'bg-gray-100 text-gray-700 border-gray-200'
                              }`}
                            >
                              {a.criticality}
                            </span>
                          ) : (
                            <span className="text-gray-400 text-xs">—</span>
                          )}
                        </td>
                        <td className="px-4 py-3 text-xs">
                          {a.has_connection ? (
                            <span className="text-green-700">
                              ✓ {a.runner_type ?? 'Connected'}
                            </span>
                          ) : (
                            <span className="text-amber-700">⚠ No connection</span>
                          )}
                        </td>
                        <td className="px-4 py-3 text-xs text-gray-600">
                          {fmtAgo(a.last_scan_at)}
                        </td>
                        <td className="px-4 py-3">
                          {a.scanned_rules > 0 ? (
                            <div className="flex items-center gap-2">
                              <div className="flex-1 bg-gray-200 rounded-full h-1.5 w-20 overflow-hidden">
                                <div
                                  className={`h-full ${
                                    cisCoverage(a.passed + a.failed, a.applicable_rules ?? 0).low
                                      ? 'bg-gray-400'
                                      : (passRate(a) ?? 0) >= 80
                                      ? 'bg-green-500'
                                      : (passRate(a) ?? 0) >= 50
                                      ? 'bg-yellow-500'
                                      : 'bg-red-500'
                                  }`}
                                  style={{ width: `${passRate(a) ?? 0}%` }}
                                />
                              </div>
                              <span className="text-xs font-medium text-gray-700" data-cis-coverage data-cis-low={cisCoverage(a.passed + a.failed, a.applicable_rules ?? 0).low ? '1' : '0'}
                                title={`${cisCoverage(a.passed + a.failed, a.applicable_rules ?? 0).text}. ${cisCoverage(a.passed + a.failed, a.applicable_rules ?? 0).note}`}>
                                {passRate(a) !== null ? `${passRate(a)}%` : 'no pass or fail'}
                                <span className="block text-[10px] font-normal text-gray-500">{cisCoverage(a.passed + a.failed, a.applicable_rules ?? 0).text}{cisCoverage(a.passed + a.failed, a.applicable_rules ?? 0).low ? ' · provisional' : ''}</span>
                              </span>
                            </div>
                          ) : (
                            <span className="text-xs text-gray-400">never scanned</span>
                          )}
                        </td>
                        <td className="px-4 py-3 text-right">
                          <div className="flex items-center justify-end gap-2">
                            <Link
                              href={`/compliance-plugins/asset/${a.id}`}
                              className="px-3 py-1 text-xs border border-gray-300 rounded hover:bg-gray-50 text-gray-700"
                            >
                              View
                            </Link>
                            <button
                              onClick={() => scanMut.mutate(a.id)}
                              disabled={
                                progress !== null || !a.has_connection
                              }
                              className="px-3 py-1 text-xs bg-blue-600 text-white rounded hover:bg-blue-700 disabled:opacity-50 disabled:cursor-not-allowed"
                              title={
                                a.has_connection
                                  ? 'Run all approved CIS rules against this asset'
                                  : 'Connect this asset first via the Connect Wizard'
                              }
                            >
                              Scan now
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
