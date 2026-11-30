'use client';

export const dynamic = 'force-dynamic';

import { useEffect, useMemo, useState } from 'react';
import Link from 'next/link';
import { useParams } from 'next/navigation';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { cisCoverage } from '@/lib/cisCoverage';
import { ListBar, SortBtn, useListSearch, type ListDef } from '@/lib/interactive/cardSearch';
import { Mark } from '@/lib/interactive/mark';
import { compliancePluginsApi } from '@/lib/api';
import ScanProgressModal from '../../_scan-progress-modal';
import { BackLink } from '@/components/interactive/BackLink';
import { Drill } from '@/components/interactive/Drill';

type RuleRow = {
  plugin_id: number;
  rule_id: string;
  title: string;
  severity: string;
  benchmark: string;
  runner_type: string;
  status: 'passed' | 'failed' | 'error' | 'running' | 'never_run';
  result_summary?: string | null;
  started_at?: string | null;
  run_id?: number | null;
};

type AssetMeta = {
  id: number;
  name: string;
  host_name?: string | null;
  ip_address?: string | null;
  asset_type?: string | null;
  criticality?: string | null;
  owner_name?: string | null;
  confidentiality_rating?: number | null;
  integrity_rating?: number | null;
  availability_rating?: number | null;
  status?: string | null;
  os_family: string;
  os_family_label: string;
};

type Coverage = {
  asset: AssetMeta;
  totals: {
    total_rules: number;
    passed: number;
    failed: number;
    error: number;
    skipped?: number;
    running?: number;
    never_run: number;
    pass_rate: number | null;
    last_scan_at?: string | null;
    matched_benchmark?: string | null;
    top_error?: string | null;
    os_normalized?: string | null;
  };
  rules: RuleRow[];
};

/** What the rule search on this page looks through. */
const CIS_RESULTS: ListDef<RuleRow> = {
  key: 'cis-results', scope: 'CIS rule results of this asset',
  fields: [{ key: 'rule_id', label: 'Rule ID', get: (r) => r.rule_id }, { key: 'title', label: 'Title', get: (r) => r.title }, { key: 'result_summary', label: 'Result detail', get: (r) => r.result_summary }],
  facets: [
    { key: 'status', label: 'Result', type: 'enum', options: [{ value: 'passed', label: 'Passed' }, { value: 'failed', label: 'Failed' }, { value: 'error', label: 'Errored' }, { value: 'never_run', label: 'Never run' }, { value: 'skipped', label: 'Skipped' }, { value: 'running', label: 'Running' }], get: (r) => r.status },
    { key: 'severity', label: 'Severity', type: 'enum', options: [{ value: 'critical', label: 'Critical' }, { value: 'high', label: 'High' }, { value: 'medium', label: 'Medium' }, { value: 'low', label: 'Low' }], get: (r) => r.severity },
  ],
};

const STATUS_COLORS: Record<string, string> = {
  passed: 'bg-green-100 text-green-800',
  failed: 'bg-red-100 text-red-800',
  error: 'bg-gray-200 text-gray-700',
  running: 'bg-blue-100 text-blue-800',
  never_run: 'bg-gray-100 text-gray-500',
};

const SEV_COLORS: Record<string, string> = {
  critical: 'bg-red-100 text-red-800 border-red-200',
  high: 'bg-orange-100 text-orange-800 border-orange-200',
  medium: 'bg-yellow-100 text-yellow-800 border-yellow-200',
  low: 'bg-blue-100 text-blue-800 border-blue-200',
};

const CRIT_COLORS: Record<string, string> = {
  critical: 'bg-red-100 text-red-800 border-red-200',
  high: 'bg-orange-100 text-orange-800 border-orange-200',
  medium: 'bg-yellow-100 text-yellow-800 border-yellow-200',
  low: 'bg-green-100 text-green-800 border-green-200',
};

function fmtAgo(iso?: string | null): string {
  if (!iso) return 'never';
  // Backend returns naive UTC — append Z so we don't interpret as local.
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

export default function ComplianceAssetDashboardPage() {
  const params = useParams() as { id: string };
  const assetId = params ? Number(params.id) : 0;
  const qc = useQueryClient();
  // Pagination — 424 rules in one DOM is sluggish, especially with
  // failed-summary text wrapping. Default 50 per page.
  const [page, setPage] = useState(0);
  const PAGE_SIZE = 50;

  const q = useQuery<Coverage>({
    queryKey: ['compliance-plugins.per-asset-coverage', assetId],
    queryFn: async () => (await compliancePluginsApi.perAssetCoverage(assetId)).data,
    enabled: assetId > 0,
    refetchInterval: 10000,
  });

  const [progress, setProgress] = useState<{
    startedAtIso: string;
    completed: number;
    total: number;
  } | null>(null);

  useEffect(() => {
    if (!progress) return;
    let cancelled = false;
    let idleTicks = 0;
    const tick = async () => {
      if (cancelled) return;
      try {
        const r = await compliancePluginsApi.listRuns({
          asset_id: assetId,
          limit: 2000,
        });
        const since = new Date(progress.startedAtIso).getTime();
        const done = (r.data.runs ?? []).filter((x: { started_at?: string | null; status?: string }) => {
          if (!x.started_at) return false;
          const raw = x.started_at;
          const utc = /[zZ]$|[+-]\d{2}:?\d{2}$/.test(raw) ? raw : `${raw}Z`;
          if (new Date(utc).getTime() < since) return false;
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
        qc.invalidateQueries({ queryKey: ['compliance-plugins.per-asset-coverage', assetId] });
      } catch {
        /* network blip — next tick */
      }
    };
    tick();
    const id = setInterval(tick, 2500);
    return () => {
      cancelled = true;
      clearInterval(id);
    };
  }, [progress?.startedAtIso, assetId, qc]);

  const scanMut = useMutation({
    mutationFn: () => compliancePluginsApi.scanAll({ asset_id: assetId }),
    onMutate: () => {
      setProgress({
        startedAtIso: new Date().toISOString(),
        completed: 0,
        total: q.data?.totals.total_rules ?? 424,
      });
    },
    // No onSettled cleanup — modal closes when polling sees completion,
    // not when the HTTP request resolves (proxy times out at 2 min).
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['compliance-plugins.per-asset-coverage', assetId] });
      qc.invalidateQueries({ queryKey: ['compliance-plugins.assets-overview'] });
    },
  });

  // Search + filters over this asset's CIS rule results, in the URL (?c.cis-results.q= &c.cis-results.status= ...).
  const allRules = useMemo(() => q.data?.rules ?? [], [q.data]);
  const L = useListSearch(CIS_RESULTS, allRules);
  const filtered = L.rows as RuleRow[];
  const statusFilter = L.s.filters.status ?? '';
  const severityFilter = L.s.filters.severity ?? '';
  const setStatusFilter = (v: string) => { if (v) L.toggle('status', v); else if (statusFilter) L.toggle('status', statusFilter); };
  const setSeverityFilter = (v: string) => { if (v) L.toggle('severity', v); else if (severityFilter) L.toggle('severity', severityFilter); };

  // Reset to page 0 whenever filters change so the user doesn't land
  // on an empty page after narrowing the dataset.
  const searchKey = JSON.stringify(L.s);
  useEffect(() => { setPage(0); }, [searchKey]);

  const totalPages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  const paged = useMemo(
    () => filtered.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE),
    [filtered, page]
  );

  if (!assetId) {
    return <div className="p-6 text-sm text-gray-500">Invalid asset id.</div>;
  }

  if (q.isLoading) {
    return <div className="p-6 text-sm text-gray-500">Loading asset coverage…</div>;
  }

  if (q.isError || !q.data) {
    return (
      <div className="p-6">
        <BackLink fallback="/compliance-plugins" fallbackLabel="CIS Benchmark" icon="←" className="text-sm text-blue-600 hover:underline" />
        <div className="mt-4 text-sm text-red-600">
          Failed to load asset. It may have been deleted or you don't have access.
        </div>
      </div>
    );
  }

  const { asset, totals } = q.data;

  return (
    <div className="p-6 max-w-7xl mx-auto space-y-6">
      <ScanProgressModal
        open={progress !== null}
        title="Scanning asset"
        completed={progress?.completed ?? 0}
        total={progress?.total ?? 0}
        currentAssetName={
          asset.host_name ? `${asset.name} (${asset.host_name})` : asset.name
        }
        scope="asset"
      />
      <div className="flex items-center justify-between gap-4">
        <BackLink fallback="/compliance-plugins" fallbackLabel="CIS Benchmark" icon="←" className="text-sm text-blue-600 hover:underline" />
        <button
          onClick={() => scanMut.mutate()}
          disabled={scanMut.isPending || progress !== null}
          className="px-4 py-2 bg-blue-600 text-white text-sm font-medium rounded-md hover:bg-blue-700 disabled:opacity-50"
        >
          ▶ Scan this asset
        </button>
      </div>

      {/* Asset header */}
      <div className="bg-white border border-gray-200 rounded-lg shadow-sm p-5">
        <div className="flex items-start justify-between gap-4 flex-wrap">
          <div className="min-w-0">
            <div className="text-xs uppercase tracking-wide text-gray-500 mb-1">
              {asset.os_family_label}
            </div>
            <h1 className="text-2xl font-semibold text-gray-900">{asset.name}</h1>
            <div className="mt-2 flex flex-wrap items-center gap-3 text-sm text-gray-600">
              {asset.host_name && (
                <span className="font-mono text-xs bg-gray-100 px-2 py-0.5 rounded">
                  {asset.host_name}
                </span>
              )}
              {asset.ip_address && (
                <span className="font-mono text-xs bg-gray-100 px-2 py-0.5 rounded">
                  {asset.ip_address}
                </span>
              )}
              {asset.owner_name && <span>Owner: {asset.owner_name}</span>}
              {asset.status && (
                <span className="text-xs text-gray-500">Status: {asset.status}</span>
              )}
            </div>
          </div>
          <div className="flex flex-col items-end gap-2">
            {asset.criticality && (
              <span
                className={`px-2.5 py-1 rounded-full text-xs font-medium border ${
                  CRIT_COLORS[asset.criticality.toLowerCase()] ??
                  'bg-gray-100 text-gray-700'
                }`}
              >
                {asset.criticality} criticality
              </span>
            )}
            <div className="text-xs text-gray-500">
              CIA:{' '}
              {[
                asset.confidentiality_rating,
                asset.integrity_rating,
                asset.availability_rating,
              ]
                .map((v) => (v == null ? '–' : v))
                .join(' / ')}
            </div>
          </div>
        </div>
      </div>

      {/* WHY the numbers look the way they do — a scan that errored, or a benchmark that doesn't fit this
          OS version, must never read as a clean result. */}
      {totals.error > 0 && totals.top_error && (
        <div className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800">
          <span className="font-semibold">{totals.error} rule{totals.error === 1 ? '' : 's'} could not be checked: </span>
          {totals.top_error}
        </div>
      )}
      {totals.total_rules > 0 && (totals.skipped ?? 0) > 0 &&
        totals.passed + totals.failed + totals.error === 0 && (totals.running ?? 0) === 0 && totals.last_scan_at && (
        <div className="rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          <span className="font-semibold">No rule applies to this host — this is not a pass. </span>
          None of the {totals.total_rules} rules in {totals.matched_benchmark || 'the matched benchmark'} apply to
          {' '}{totals.os_normalized || 'this OS version'}: the library has no CIS benchmark for this exact OS
          version, so the host was checked against a different one.
        </div>
      )}

      {/* KPIs */}
      <div className="grid grid-cols-2 sm:grid-cols-6 gap-3">
        <div className="bg-white border border-gray-200 rounded-lg p-4 shadow-sm">
          <div className="text-xs uppercase tracking-wide text-gray-500">Pass Rate</div>
          <div className={`mt-1 text-2xl font-semibold ${cisCoverage(totals.passed + totals.failed, totals.total_rules).low ? 'text-gray-400' : 'text-blue-700'}`}
            title={cisCoverage(totals.passed + totals.failed, totals.total_rules).note || undefined} data-cis-low={cisCoverage(totals.passed + totals.failed, totals.total_rules).low ? '1' : '0'}>
            {totals.pass_rate == null ? '—' : <Drill entity="cisResults" scope="none" filters={{ asset: String(assetId), status: 'passed' }} count={totals.passed} label="Passed CIS checks on this asset (the pass rate's numerator)" variant="text" as="span">{`${totals.pass_rate}%`}</Drill>}
          </div>
          <div className="text-xs text-gray-500 mt-0.5" data-cis-coverage>
            {cisCoverage(totals.passed + totals.failed, totals.total_rules).text}{cisCoverage(totals.passed + totals.failed, totals.total_rules).low ? ' · provisional' : ''}
          </div>
        </div>
        <button type="button" data-status-tile="passed" data-count={totals.passed} aria-pressed={statusFilter === 'passed'} onClick={() => L.toggle('status', 'passed')}
          title={`${totals.passed} rules passed on this asset — click to ${statusFilter === 'passed' ? 'clear the filter' : 'list them below'}`}
          className={`bg-white border rounded-lg p-4 shadow-sm text-left cursor-pointer hover:border-blue-400 ${statusFilter === 'passed' ? 'border-blue-500 ring-1 ring-blue-300' : 'border-gray-200'}`}>
          <div className="text-xs uppercase tracking-wide text-gray-500">Passed</div>
          <div className="mt-1 text-2xl font-semibold text-green-700">
            {totals.passed}
          </div>
        </button>
        <button type="button" data-status-tile="failed" data-count={totals.failed} aria-pressed={statusFilter === 'failed'} onClick={() => L.toggle('status', 'failed')}
          title={`${totals.failed} rules failed on this asset — click to ${statusFilter === 'failed' ? 'clear the filter' : 'list them below'}`}
          className={`bg-white border rounded-lg p-4 shadow-sm text-left cursor-pointer hover:border-blue-400 ${statusFilter === 'failed' ? 'border-blue-500 ring-1 ring-blue-300' : 'border-gray-200'}`}>
          <div className="text-xs uppercase tracking-wide text-gray-500">Failed</div>
          <div className="mt-1 text-2xl font-semibold text-red-700">
            {totals.failed}
          </div>
        </button>
        <button type="button" data-status-tile="error" data-count={totals.error} aria-pressed={statusFilter === 'error'} onClick={() => L.toggle('status', 'error')}
          title={`${totals.error} rules errored on this asset — click to ${statusFilter === 'error' ? 'clear the filter' : 'list them below'}`}
          className={`bg-white border rounded-lg p-4 shadow-sm text-left cursor-pointer hover:border-blue-400 ${statusFilter === 'error' ? 'border-blue-500 ring-1 ring-blue-300' : 'border-gray-200'}`}>
          <div className="text-xs uppercase tracking-wide text-gray-500">Errored</div>
          <div className="mt-1 text-2xl font-semibold text-gray-700">
            {totals.error}
          </div>
        </button>
        <button type="button" data-status-tile="skipped" data-count={totals.skipped ?? 0} aria-pressed={statusFilter === 'skipped'} onClick={() => L.toggle('status', 'skipped')}
          title={`${totals.skipped ?? 0} rules skipped (not applicable) — click to ${statusFilter === 'skipped' ? 'clear the filter' : 'list them below'}`}
          className={`bg-white border rounded-lg p-4 shadow-sm text-left cursor-pointer hover:border-blue-400 ${statusFilter === 'skipped' ? 'border-blue-500 ring-1 ring-blue-300' : 'border-gray-200'}`}>
          <div className="text-xs uppercase tracking-wide text-gray-500">Skipped</div>
          <div className="mt-1 text-2xl font-semibold text-gray-500">
            {totals.skipped ?? 0}
          </div>
          <div className="text-xs text-gray-500 mt-0.5">not applicable</div>
        </button>
        <div className="bg-white border border-gray-200 rounded-lg p-4 shadow-sm">
          <div className="text-xs uppercase tracking-wide text-gray-500">Last Scan</div>
          <div className="mt-1 text-sm font-medium text-gray-900">
            {fmtAgo(totals.last_scan_at)}
          </div>
          <div className="text-xs text-gray-500 mt-0.5">
            <button type="button" data-status-tile="never_run" data-count={totals.never_run} aria-pressed={statusFilter === 'never_run'} onClick={() => L.toggle('status', 'never_run')} title="Rules never run on this asset — click to list them below" className="cursor-pointer font-semibold text-gray-700 hover:text-blue-700">{totals.never_run}</button> never run
          </div>
        </div>
      </div>

      {/* Filters */}
      <div className="bg-white border border-gray-200 rounded-lg p-3 shadow-sm">
        <div className="flex flex-wrap items-center gap-3">
          <div className="flex items-center gap-1.5">
            <span className="text-xs font-medium text-gray-500 uppercase tracking-wide mr-1">
              Status
            </span>
            {[
              { v: '', l: 'All' },
              { v: 'passed', l: 'Passed' },
              { v: 'failed', l: 'Failed' },
              { v: 'error', l: 'Errored' },
              { v: 'never_run', l: 'Never run' },
            ].map((c) => (
              <button
                key={c.v || 'all'}
                onClick={() => setStatusFilter(c.v)}
                className={`px-2.5 py-1 rounded-full text-xs font-medium border ${
                  statusFilter === c.v
                    ? 'border-blue-500 bg-blue-50 text-blue-700'
                    : 'border-gray-200 bg-white text-gray-600 hover:bg-gray-50'
                }`}
              >
                {c.l}
              </button>
            ))}
          </div>
          <div className="h-6 w-px bg-gray-200" />
          <div className="flex items-center gap-1.5">
            <span className="text-xs font-medium text-gray-500 uppercase tracking-wide mr-1">
              Severity
            </span>
            {[
              { v: '', l: 'All' },
              { v: 'critical', l: 'Critical' },
              { v: 'high', l: 'High' },
              { v: 'medium', l: 'Medium' },
              { v: 'low', l: 'Low' },
            ].map((c) => (
              <button
                key={c.v || 'all'}
                onClick={() => setSeverityFilter(c.v)}
                className={`px-2.5 py-1 rounded-full text-xs font-medium border ${
                  severityFilter === c.v
                    ? 'border-blue-500 bg-blue-50 text-blue-700'
                    : 'border-gray-200 bg-white text-gray-600 hover:bg-gray-50'
                }`}
              >
                {c.l}
              </button>
            ))}
          </div>
        </div>
        <ListBar def={CIS_RESULTS} list={L} slash className="mt-3" views="cis.asset-results" />
      </div>

      {/* Rules table */}
      <div className="bg-white border border-gray-200 rounded-lg shadow-sm overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="bg-gray-50 text-xs uppercase tracking-wide text-gray-600">
              <tr>
                <th className="text-left px-4 py-2 w-32"><SortBtn list={L} k="rule_id">Rule ID</SortBtn></th>
                <th className="text-left px-4 py-2"><SortBtn list={L} k="title">Title</SortBtn></th>
                <th className="text-left px-4 py-2 w-24"><SortBtn list={L} k="severity">Severity</SortBtn></th>
                <th className="text-left px-4 py-2 w-24"><SortBtn list={L} k="status">Status</SortBtn></th>
                <th className="text-left px-4 py-2 w-32">Last Run</th>
                <th className="text-right px-4 py-2 w-24">Action</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-100">
              {filtered.length === 0 && (
                <tr>
                  <td colSpan={6} className="px-4 py-8 text-center text-sm text-gray-500">
                    {q.data.rules.length === 0
                      ? 'No approved CIS rules in the library yet. Upload a CIS PDF to get started.'
                      : 'No rules match the current filters.'}
                  </td>
                </tr>
              )}
              {paged.map((r) => (
                <tr key={r.plugin_id} className="hover:bg-gray-50">
                  <td className="px-4 py-2 font-mono text-xs text-gray-700">
                    <Mark text={r.rule_id} q={L.q} />
                  </td>
                  <td className="px-4 py-2">
                    <div className="text-gray-900"><Mark text={r.title} q={L.q} /></div>
                    {r.result_summary && r.status === 'failed' && (
                      <div className="text-xs text-red-600 mt-0.5 line-clamp-1">
                        {r.result_summary}
                      </div>
                    )}
                  </td>
                  <td className="px-4 py-2">
                    <span
                      className={`px-2 py-0.5 rounded-full text-xs font-medium border ${
                        SEV_COLORS[r.severity] ?? 'bg-gray-100 text-gray-700 border-gray-200'
                      }`}
                    >
                      {r.severity}
                    </span>
                  </td>
                  <td className="px-4 py-2">
                    <span
                      className={`px-2 py-0.5 rounded text-xs font-medium ${
                        STATUS_COLORS[r.status] ?? 'bg-gray-100 text-gray-700'
                      }`}
                    >
                      {r.status === 'never_run' ? 'never run' : r.status}
                    </span>
                  </td>
                  <td className="px-4 py-2 text-xs text-gray-600">
                    {fmtAgo(r.started_at)}
                  </td>
                  <td className="px-4 py-2 text-right">
                    {r.run_id ? (
                      <Link
                        href={`/compliance-plugins#plugin-${r.plugin_id}`}
                        className="text-xs text-blue-600 hover:underline"
                      >
                        View
                      </Link>
                    ) : (
                      <span className="text-xs text-gray-400">—</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {/* Pagination footer */}
        {filtered.length > PAGE_SIZE && (
          <div className="flex items-center justify-between px-4 py-3 border-t border-gray-200 bg-gray-50 text-xs text-gray-600">
            <div>
              Showing{' '}
              <strong className="text-gray-900">{page * PAGE_SIZE + 1}</strong>
              –
              <strong className="text-gray-900">{Math.min((page + 1) * PAGE_SIZE, filtered.length)}</strong>
              {' '}of <strong className="text-gray-900">{filtered.length}</strong> rules
            </div>
            <div className="flex items-center gap-2">
              <button
                onClick={() => setPage(0)}
                disabled={page === 0}
                className="px-2 py-1 border border-gray-300 rounded disabled:opacity-30 hover:bg-white"
              >
                « First
              </button>
              <button
                onClick={() => setPage(p => Math.max(0, p - 1))}
                disabled={page === 0}
                className="px-2 py-1 border border-gray-300 rounded disabled:opacity-30 hover:bg-white"
              >
                ‹ Prev
              </button>
              <span className="px-2">
                Page <strong>{page + 1}</strong> / {totalPages}
              </span>
              <button
                onClick={() => setPage(p => Math.min(totalPages - 1, p + 1))}
                disabled={page >= totalPages - 1}
                className="px-2 py-1 border border-gray-300 rounded disabled:opacity-30 hover:bg-white"
              >
                Next ›
              </button>
              <button
                onClick={() => setPage(totalPages - 1)}
                disabled={page >= totalPages - 1}
                className="px-2 py-1 border border-gray-300 rounded disabled:opacity-30 hover:bg-white"
              >
                Last »
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
