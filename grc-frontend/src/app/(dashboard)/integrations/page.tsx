'use client';

import { useState } from 'react';
import { useQuery, useMutation } from '@tanstack/react-query';
import { integrationsApi } from '@/lib/api';
import {
  BarChart3,
  Loader2,
  Shield,
  AlertTriangle,
  Server,
  Clock,
  TrendingUp,
  Target,
  RefreshCw,
  ChevronRight,
} from 'lucide-react';
import Link from 'next/link';
import { IdentityProvidersCard } from '@/components/integrations/IdentityProvidersCard';
import { IntegrationPlatformsCard } from '@/components/integrations/IntegrationPlatformsCard';
import { Drill, FilterChips, LegendRows, StackBar, TileMenu, usePageFilters, merge, type Datum } from '@/components/interactive';
import { EntityRegister } from '@/components/interactive/EntityRegister';
import { scannerFindingsTotal } from '@/lib/interactive/entities/scannerFindings';
import { idList, useInventoryIds } from '@/lib/interactive/cHooks';
import {
  BarChart,
  Bar,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  ResponsiveContainer,
  PieChart,
  Pie,
  Cell,
  LineChart,
  Line,
  Legend,
} from 'recharts';

// Sanctioned severity ramp (data-viz): critical=rose, high=orange, medium=amber,
// low=emerald, info=slate.
const SEVERITY_COLORS: Record<string, string> = {
  critical: '#e11d48',
  high: '#ea580c',
  medium: '#f59e0b',
  low: '#10b981',
  info: '#64748b',
};

const PIE_COLORS = ['#e11d48', '#ea580c', '#f59e0b', '#10b981', '#64748b'];

export default function IntegrationsDashboardPage() {
  // Page cross-filter in the URL (?pf.connection=<id>, ?pf.severity=…): Ctrl+click a connection or a severity.
  // Every analytics call already takes connection_id, so the whole page follows the selected connection.
  const pf = usePageFilters();
  const connectionFilter = Number(pf.filters.connection) || undefined;
  // The numbers that drill are counted by the SAME endpoint the drawer lists from (own dimension lifted),
  // so a tile always equals its drawer and the register below.
  const tileKeys = ['all', 'open', 'closed', 'overdue', 'critical', 'high', 'medium', 'low', 'info'] as const;
  const tileFilters = (k: (typeof tileKeys)[number]): Record<string, string> =>
    (k === 'all' ? {} : ['open', 'closed', 'overdue'].includes(k) ? { state: k } : { severity: k });
  const tiles = useQuery({
    queryKey: ['idash', 'scanner-finding-tiles', pf.filters],
    queryFn: async () => Object.fromEntries(await Promise.all(tileKeys.map(async (k) => [k, await scannerFindingsTotal(merge(pf.filters, tileFilters(k)))] as const))) as Record<(typeof tileKeys)[number], number>,
  });
  const T = tiles.data;

  const { data: overview, isLoading: loadingOverview, isError: overviewError } = useQuery({
    queryKey: ['integrations-overview', connectionFilter],
    queryFn: () => integrationsApi.analyticsOverview({ connection_id: connectionFilter }),
  });

  const { data: trends, isLoading: loadingTrends } = useQuery({
    queryKey: ['integrations-trends', connectionFilter],
    queryFn: () => integrationsApi.analyticsTrends({ days: 30, connection_id: connectionFilter }),
  });

  const { data: mttr } = useQuery({
    queryKey: ['integrations-mttr', connectionFilter],
    queryFn: () => integrationsApi.analyticsMTTR({ connection_id: connectionFilter }),
  });

  const { data: slaCompliance } = useQuery({
    queryKey: ['integrations-sla', connectionFilter],
    queryFn: () => integrationsApi.analyticsSLACompliance({ connection_id: connectionFilter }),
  });

  const { data: topAssets } = useQuery({
    queryKey: ['integrations-top-assets', connectionFilter],
    queryFn: () => integrationsApi.analyticsTopAssets({ limit: 10, connection_id: connectionFilter }),
  });

  const { data: coverage } = useQuery({
    queryKey: ['integrations-coverage', connectionFilter],
    queryFn: () => integrationsApi.analyticsScannerCoverage({ connection_id: connectionFilter }),
  });

  const { data: connStats } = useQuery({
    queryKey: ['integrations-conn-stats'],
    queryFn: async () => {
      try {
        return await integrationsApi.analyticsConnectionStats();
      } catch {
        return { data: [] };
      }
    },
  });

  const batchRecalc = useMutation({
    mutationFn: () => integrationsApi.batchRecalculateScores({ connection_id: connectionFilter }),
  });

  const assignSLA = useMutation({
    mutationFn: () => integrationsApi.assignSLADeadlines({ connection_id: connectionFilter }),
  });

  const ov = overview?.data;
  const trendData = trends?.data?.trends || [];
  const mttrData = mttr?.data;
  const slaData = slaCompliance?.data;
  const assets = topAssets?.data || [];
  const coverageData = coverage?.data;
  const connections = connStats?.data || [];
  const scannerAssetIds = useInventoryIds((overview?.data?.asset_ids ?? []) as number[]);
  const importedIds = useInventoryIds(Array.from(new Set((connections as any[]).flatMap((c: any) => (c.asset_ids ?? []) as number[]))));
  const covDrill = (ids: number[], n: number, what: string) => {
    const ok = ids.filter((id) => scannerAssetIds.includes(id));
    return ok.length === n ? <Drill entity="assets" scope="none" filters={{ id: idList(ok) }} count={n} label={what} title={what} variant="text" className="cursor-pointer border-0 bg-transparent p-0 underline decoration-dotted">{n}</Drill> : <>{n}</>;
  };
  const sevParts: Datum[] = (['critical', 'high', 'medium', 'low', 'info'] as const).map((k) => ({
    key: k, label: k[0].toUpperCase() + k.slice(1), n: T?.[k] ?? 0, c: SEVERITY_COLORS[k], filters: { severity: k },
  }));

  const severityPieData = ov ? Object.entries(ov.severity_distribution || {})
    .filter(([, v]) => (v as number) > 0)
    .map(([k, v]) => ({ name: k.charAt(0).toUpperCase() + k.slice(1), value: v as number })) : [];

  if (loadingOverview) {
    return (
      <div className="flex items-center justify-center h-64">
        <Loader2 className="animate-spin text-primary-600" size={32} />
      </div>
    );
  }

  if (overviewError) {
    return (
      <div className="flex flex-col items-center justify-center h-64 text-slate-500">
        <AlertTriangle size={32} className="text-rose-400 mb-2" strokeWidth={1.75} />
        <p className="text-sm">Failed to load integration analytics. Please try again later.</p>
      </div>
    );
  }

  return (
    <div className="p-6 space-y-6 max-w-[1400px] mx-auto">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-semibold text-slate-900" style={{ fontFamily: 'Poppins, sans-serif' }}>
            Scanner Integration Dashboard
          </h1>
          <p className="text-sm text-slate-500 mt-1">Vulnerability scanner data overview</p>
        </div>
        <div className="flex items-center gap-3">
          <button
            onClick={() => assignSLA.mutate()}
            disabled={assignSLA.isPending}
            className="inline-flex items-center gap-2 px-4 py-2 text-sm font-medium text-slate-700 bg-white border border-slate-200 rounded-lg hover:bg-slate-50"
          >
            <Clock size={16} />
            {assignSLA.isPending ? 'Assigning...' : 'Assign SLA Deadlines'}
          </button>
          <button
            onClick={() => batchRecalc.mutate()}
            disabled={batchRecalc.isPending}
            className="inline-flex items-center gap-2 px-4 py-2 text-sm font-medium text-[#0a0a0a] bg-primary-600 rounded-lg hover:bg-primary-700"
          >
            <RefreshCw size={16} className={batchRecalc.isPending ? 'animate-spin' : ''} />
            {batchRecalc.isPending ? 'Recalculating...' : 'Recalculate Scores'}
          </button>
        </div>
      </div>

      <div><FilterChips entity="scannerFindings" label="Page filtered by" floating /></div>
      <IdentityProvidersCard />

      <IntegrationPlatformsCard />

      <div className="grid grid-cols-2 md:grid-cols-4 lg:grid-cols-6 gap-4">
        {([
          ['Total Vulns', 'all', Shield, 'primary', 'Scanner findings (all states)'],
          ['Open', 'open', AlertTriangle, 'rose', 'Open scanner findings'],
          ['Closed', 'closed', Target, 'emerald', 'Closed scanner findings'],
          ['Overdue', 'overdue', Clock, 'orange', 'Overdue scanner findings'],
        ] as const).map(([label, k, icon, color, what]) => (
          <Drill key={k} as="div" entity="scannerFindings" filters={tileFilters(k)} count={T ? T[k] : undefined} label={what} variant="none" className="cursor-pointer">
            <StatCard label={label} value={T ? T[k] : '…'} icon={icon} color={color} />
          </Drill>
        ))}
        {(() => { const ids = ((ov?.asset_ids ?? []) as number[]).filter((id) => scannerAssetIds.includes(id)); const n = ov?.total_assets || 0; return ids.length === n
          ? <Drill as="div" entity="assets" scope="none" filters={{ id: idList(ids) }} count={n} label="Assets with scanner findings" title="Assets with scanner findings" variant="none" className="cursor-pointer"><StatCard label="Assets" value={n} icon={Server} color="slate" /></Drill>
          : <StatCard label="Assets" value={n} icon={Server} color="slate" />; })()}
        <Link href="/vulnerabilities/sla" title="SLA compliance by severity - open the SLA breakdown" className="block no-underline">
          <StatCard
            label="SLA Rate"
            value={slaData?.compliance_rate == null ? '—' : `${slaData.compliance_rate}%`}
            icon={TrendingUp}
            color={slaData?.compliance_rate >= 80 ? 'emerald' : slaData?.compliance_rate >= 50 ? 'amber' : 'rose'}
          />
        </Link>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <div className="bg-white rounded-xl border border-slate-200 p-5">
          <div className="mb-4 flex items-center justify-between"><h3 className="text-sm font-semibold text-slate-700">Severity Distribution</h3><TileMenu entity="scannerFindings" title="Scanner findings by severity" /></div>
          {T && sevParts.some((p) => p.n > 0) ? (
            <div className="flex h-[250px] flex-col justify-center gap-4">
              <StackBar entity="scannerFindings" parts={sevParts} label="Scanner findings by severity" height={18} />
              <LegendRows entity="scannerFindings" parts={sevParts} total={sevParts.reduce((a, p) => a + p.n, 0)} />
            </div>
          ) : (
            <div className="flex items-center justify-center h-[250px] text-slate-400 text-sm">{tiles.isLoading ? 'Loading…' : 'No vulnerability data'}</div>
          )}
        </div>

        <div className="bg-white rounded-xl border border-slate-200 p-5">
          <h3 className="text-sm font-semibold text-slate-700 mb-4">Vulnerability Trends (30 days)</h3>
          <ResponsiveContainer width="100%" height={250}>
            <LineChart data={trendData}>
              <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
              <XAxis dataKey="date" tick={{ fontSize: 10 }} />
              <YAxis tick={{ fontSize: 11 }} />
              <Tooltip />
              <Legend />
              <Line type="monotone" dataKey="new" stroke="#e11d48" name="New" dot={false} />
              <Line type="monotone" dataKey="closed" stroke="#059669" name="Closed" dot={false} />
            </LineChart>
          </ResponsiveContainer>
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <div className="bg-white rounded-xl border border-slate-200 p-5">
          <h3 className="text-sm font-semibold text-slate-700 mb-4">Mean Time to Remediate</h3>
          <div className="text-3xl font-bold text-primary-600 mb-1">{mttrData?.overall_mttr_days || 0} days</div>
          <p className="text-xs text-slate-500 mb-4">Overall average</p>
          <div className="space-y-2">
            {Object.entries(mttrData?.by_severity || {}).map(([sev, data]: [string, any]) => (
              <div key={sev} className="flex items-center justify-between text-sm">
                <span className="capitalize" style={{ color: SEVERITY_COLORS[sev] || '#64748b' }}>{sev}</span>
                <span className="font-medium text-slate-700">{data.avg_days}d ({data.count})</span>
              </div>
            ))}
          </div>
        </div>

        <div className="bg-white rounded-xl border border-slate-200 p-5">
          <h3 className="text-sm font-semibold text-slate-700 mb-4">SLA Compliance</h3>
          <div className="text-3xl font-bold text-emerald-600 mb-1">{slaData?.compliance_rate || 0}%</div>
          <p className="text-xs text-slate-500 mb-4">On-time closure rate</p>
          <div className="space-y-2 text-sm">
            <div className="flex justify-between"><span className="text-slate-500">On-time closed</span><span className="font-medium text-emerald-600">{slaData?.on_time_closed || 0}</span></div>
            <div className="flex justify-between"><span className="text-slate-500">Late closed</span><span className="font-medium text-amber-600">{slaData?.late_closed || 0}</span></div>
            <div className="flex justify-between"><span className="text-slate-500">Currently overdue</span><span className="font-medium text-rose-600">{slaData?.currently_overdue || 0}</span></div>
            <div className="flex justify-between"><span className="text-slate-500">Within SLA</span><span className="font-medium text-slate-700">{slaData?.within_sla || 0}</span></div>
          </div>
        </div>

        <div className="bg-white rounded-xl border border-slate-200 p-5">
          <h3 className="text-sm font-semibold text-slate-700 mb-4">Scanner Coverage</h3>
          <div className="text-3xl font-bold text-primary-600 mb-1">{coverageData?.coverage_percentage || 0}%</div>
          <p className="text-xs text-slate-500 mb-4">Assets covered by scanner</p>
          <div className="space-y-2 text-sm">
            <div className="flex justify-between"><span className="text-slate-500">Total assets</span><span className="font-medium">{coverageData?.total_assets || 0}</span></div>
            <div className="flex justify-between"><span className="text-slate-500">Scanner assets</span><span className="font-medium">{covDrill((coverageData?.scanner_asset_ids ?? []) as number[], coverageData?.scanner_assets || 0, 'Assets with scanner findings')}</span></div>
            <div className="flex justify-between"><span className="text-slate-500">Assessed</span><span className="font-medium text-emerald-600">{coverageData?.assessed_assets || 0}</span></div>
            <div className="flex justify-between"><span className="text-slate-500">Stale (&gt;30 days)</span><span className="font-medium text-amber-600">{covDrill((coverageData?.stale_asset_ids ?? []) as number[], coverageData?.stale_assets || 0, 'Assets whose newest scanner finding is over 30 days old')}</span></div>
          </div>
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <div className="bg-white rounded-xl border border-slate-200 p-5">
          <div className="flex items-center justify-between mb-4">
            <h3 className="text-sm font-semibold text-slate-700">Top Affected Assets</h3>
            <Link href="/assets" className="text-xs text-primary-600 hover:underline flex items-center gap-1">
              View all <ChevronRight size={12} />
            </Link>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead> 
                <tr className="border-b border-slate-100">
                  <th className="text-left py-2 text-slate-500 font-medium">Asset</th>
                  <th className="text-right py-2 text-slate-500 font-medium">Critical</th>
                  <th className="text-right py-2 text-slate-500 font-medium">High</th>
                  <th className="text-right py-2 text-slate-500 font-medium">Total</th>
                </tr>
              </thead>
              <tbody>
                {(assets as any[]).map((a: any) => (
                  <tr key={a.id} className="border-b border-slate-50 hover:bg-slate-50">
                    <td className="py-2">
                      <Link href={`/assets/${a.id}`} className="font-medium text-slate-800 hover:text-primary-700 hover:underline" title="Open this asset in Inventory">{a.name || 'Unnamed Asset'}</Link>
                    </td>
                    <td className="text-right text-rose-600 font-medium">{a.critical_vulns}</td>
                    <td className="text-right text-orange-600 font-medium">{a.severe_vulns}</td>
                    <td className="text-right font-semibold text-slate-700">{a.total_vulns}</td>
                  </tr>
                ))}
                {(assets as any[]).length === 0 && (
                  <tr><td colSpan={4} className="text-center py-6 text-slate-400">No scanner assets</td></tr>
                )}
              </tbody>
            </table>
          </div>
        </div>

        <div className="bg-white rounded-xl border border-slate-200 p-5">
          <div className="flex items-center justify-between mb-4">
            <h3 className="text-sm font-semibold text-slate-700">Connection Status</h3>
            <Link href="/integrations/connections" className="text-xs text-primary-600 hover:underline flex items-center gap-1">
              Manage <ChevronRight size={12} />
            </Link>
          </div>
          <div className="space-y-3">
            {(connections as any[]).map((c: any) => (
              <div key={c.connection_id} className="flex items-center justify-between p-3 rounded-lg border border-slate-100 hover:border-slate-200">
                <div>
                  <div className="font-medium text-slate-800 text-sm">{c.connection_name}</div>
                  <div className="text-xs text-slate-400">
                    {(() => { const ids = ((c.asset_ids ?? []) as number[]).filter((id) => importedIds.includes(id)); return ids.length === c.total_assets
                      ? <Drill entity="assets" scope="none" filters={{ id: idList(ids) }} count={c.total_assets} label={`Assets imported by ${c.connection_name}`} title={`Assets imported by ${c.connection_name}`} variant="text" className="cursor-pointer border-0 bg-transparent p-0 underline decoration-dotted">{c.total_assets} assets</Drill>
                      : <span title="Some of these assets are no longer in the inventory register">{c.total_assets} assets</span>; })()} &middot;{' '}
                    <Drill entity="scannerFindings" filters={{ connection: String(c.connection_id) }} count={c.total_vulns} label={`Scanner findings imported by ${c.connection_name}`} title={`Scanner findings imported by ${c.connection_name}`} variant="text" className="cursor-pointer border-0 bg-transparent p-0 underline decoration-dotted">{c.total_vulns} vulns</Drill>
                    {c.last_sync_at && ` &middot; Last sync: ${new Date(c.last_sync_at).toLocaleDateString()}`}
                  </div>
                </div>
                <div className="flex items-center gap-2">
                  <span className={`inline-block w-2 h-2 rounded-full ${
                    c.status === 'connected' ? 'bg-emerald-500' :
                    c.status === 'error' ? 'bg-rose-500' :
                    c.status === 'deactivated' ? 'bg-slate-400' : 'bg-amber-500'
                  }`} />
                  <span className="text-xs text-slate-500 capitalize">{c.status}</span>
                </div>
              </div>
            ))}
            {(connections as any[]).length === 0 && (
              <div className="text-center py-8 text-slate-400 text-sm">
                No connections configured.{' '}
                <Link href="/integrations/connections" className="text-primary-600 hover:underline">Add one</Link>
              </div>
            )}
          </div>
        </div>
      </div>
      <div id="scanner-findings" className="bg-white rounded-xl border border-slate-200 p-5" style={{ height: 520 }}>
        <h3 className="text-sm font-semibold text-slate-700 mb-3">Scanner findings</h3>
        <div style={{ height: 440 }}><EntityRegister entity="scannerFindings" fixed={pf.filters} placeholder="Search scanner findings: title, CVE, host, finding ID…" emptyHint="No scanner findings yet. They appear after a scanner connection syncs." /></div>
      </div>
    </div>
  );
}

function StatCard({ label, value, icon: Icon, color }: { label: string; value: string | number; icon: any; color: string }) {
  const colorMap: Record<string, string> = {
    primary: 'text-primary-600',
    rose: 'text-rose-600',
    emerald: 'text-emerald-600',
    orange: 'text-orange-600',
    amber: 'text-amber-600',
    slate: 'text-slate-600',
  };
  return (
    <div className="bg-white rounded-xl border border-slate-200 p-4">
      <div className="flex items-center justify-between mb-2">
        <Icon size={18} className={colorMap[color] || 'text-slate-600'} />
      </div>
      <div className="text-2xl font-bold text-slate-900">{value}</div>
      <div className="text-xs text-slate-500 mt-1">{label}</div>
    </div>
  );
}
