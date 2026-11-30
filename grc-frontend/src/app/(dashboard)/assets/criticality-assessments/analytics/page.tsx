'use client';

export const dynamic = 'force-dynamic';

// Criticality Assessments — Analytics
// ─────────────────────────────────────────────────────────────────────────
// KPI tiles + band donut + per-kind split + approval mix + top 10 + overdue approvals.
// Every number is counted from the two list endpoints (/criticality-assessments/info-system and
// /infra-asset) through `applyCritFilters`, the same rule the drill drawer uses (entity
// critAssessments), so a number and the list it opens are the same rows. "Assets covered" is an
// ASSET count and opens the inventory assets that have an assessment; its denominator comes from
// /criticality-assessments/coverage.

import Link from 'next/link';
import { useMemo, type ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';
import { ArrowLeft, ShieldCheck, Layers, Clock } from 'lucide-react';
import { criticalityApi, type CriticalityCoverage, type IscaItem, type IacaItem } from '@/lib/api';
import { BarList, Donut, Drill, FilterChips, LegendRows, TileMenu, merge, usePageFilters, type Datum, type Filters } from '@/components/interactive';
import {
  CRIT_BANDS, CRIT_BAND_COLOR, CRIT_SLA_DAYS, CRIT_STATUS_COLOR, applyCritFilters, critBand, critDaysInReview, critRows, critStatus,
} from '@/lib/interactive/entities/critAssessments';
import { BackLink } from '@/components/interactive/BackLink';

const words = (s: string) => (s === 'none' ? 'Not scored' : s.replace(/_/g, ' ').replace(/^\w/, (c) => c.toUpperCase()));
const BAND_WEIGHT: Record<string, number> = { mission_critical: 4, high: 3, moderate: 2, low: 1, none: 0 };

export default function CriticalityAnalyticsPage() {
  const coverageQ = useQuery<CriticalityCoverage>({ queryKey: ['criticality.coverage'], queryFn: async () => (await criticalityApi.coverage()).data });
  const iscaQ = useQuery<IscaItem[]>({ queryKey: ['criticality.isca.list'], queryFn: async () => (await criticalityApi.infoSystem.list()).data });
  const iacaQ = useQuery<IacaItem[]>({ queryKey: ['criticality.iaca.list'], queryFn: async () => (await criticalityApi.infraAsset.list()).data });
  const pf = usePageFilters();

  const all = useMemo(() => critRows(iscaQ.data ?? [], iacaQ.data ?? []), [iscaQ.data, iacaQ.data]);
  // n(datum) = assessments for (page filters overridden by that mark's own datum) = exactly what its drill opens
  const rowsFor = (datum: Filters) => applyCritFilters(all, merge(pf.filters, datum));
  const n = (datum: Filters) => rowsFor(datum).length;
  const loading = iscaQ.isLoading || iacaQ.isLoading;
  const total = n({});

  const bandParts: Datum[] = CRIT_BANDS.map((b) => ({ key: b, label: words(b), n: n({ band: b }), c: CRIT_BAND_COLOR[b], filters: { band: b } })).filter((p) => p.n > 0);
  const kindParts: Datum[] = [
    { key: 'isca', label: 'Information System (ISCA)', n: n({ kind: 'isca' }), c: '#3b82f6', filters: { kind: 'isca' } },
    { key: 'iaca', label: 'Infrastructure Asset (IACA)', n: n({ kind: 'iaca' }), c: '#10b981', filters: { kind: 'iaca' } },
  ];
  const statusRows: Datum[] = Object.keys(CRIT_STATUS_COLOR).map((s) => ({ key: s, label: words(s), n: n({ status: s }), c: CRIT_STATUS_COLOR[s], filters: { status: s } })).filter((p) => p.n > 0);
  const shown = rowsFor({});
  // Top 10 by criticality band (ISCA scores run 6–32 and IACA 0–4, so the band, not the raw score, ranks them).
  const top: Datum[] = [...shown].sort((a, b) => BAND_WEIGHT[critBand(b)] - BAND_WEIGHT[critBand(a)] || a.name.localeCompare(b.name)).slice(0, 10)
    .map((r) => ({ key: `${r.kind}:${r.id}`, label: r.name, n: BAND_WEIGHT[critBand(r)], count: 1, value: words(critBand(r)), c: CRIT_BAND_COLOR[critBand(r)], filters: { id: `${r.kind}:${r.id}` }, title: `Assessment: ${r.name}` }));
  const overdue = rowsFor({ overdue: '1' }).sort((a, b) => (critDaysInReview(b) ?? 0) - (critDaysInReview(a) ?? 0));
  const coveredIds = Array.from(new Set(shown.map((r) => r.linked_asset_id).filter((x): x is number => !!x)));
  const totalAssets = coverageQ.data?.total_assets ?? 0;

  return (
    <div className="space-y-4">
      <header className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-3">
          <BackLink fallback="/assets/criticality-assessments" fallbackLabel="assessments" icon={<ArrowLeft className="h-4 w-4" />} className="text-sm text-slate-600 hover:text-slate-900" style={{ gap: 6 }} />
          <h1 className="text-lg font-semibold text-slate-900">Criticality Analytics</h1>
        </div>
      </header>

      <div><FilterChips entity="critAssessments" label="Page filtered by" floating />
        <div className="space-y-4">
          {/* KPI tiles */}
          <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
            <KpiTile label="Total assessments" icon={Layers} tone="slate"
              value={<Drill entity="critAssessments" filters={{}} count={total} label="All criticality assessments" variant="text" as="span">{total}</Drill>} />
            <KpiTile label="Assets covered" icon={ShieldCheck} tone="teal"
              value={<>{coveredIds.length
                ? <Drill entity="assets" scope="none" filters={{ scope: 'all', id: coveredIds.join(',') }} count={coveredIds.length} label="Inventory assets with a criticality assessment" title="Assets with a criticality assessment" variant="text" as="span">{coveredIds.length}</Drill>
                : 0} / {totalAssets}</>}
              hint={totalAssets > 0 ? `${Math.round((coveredIds.length / totalAssets) * 100)}% coverage` : undefined} />
            <KpiTile label="Approved sign-offs" icon={ShieldCheck} tone="emerald"
              value={<Drill entity="critAssessments" filters={{ status: 'approved' }} count={n({ status: 'approved' })} label="Approved assessments" variant="text" as="span">{n({ status: 'approved' })}</Drill>} />
            <KpiTile label="Overdue approvals" icon={Clock} tone={overdue.length > 0 ? 'rose' : 'slate'} hint={`> ${CRIT_SLA_DAYS} days in review`}
              value={<Drill entity="critAssessments" filters={{ overdue: '1' }} count={overdue.length} label="Overdue approvals" variant="text" as="span">{overdue.length}</Drill>} />
          </div>

          {/* Charts */}
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-3">
            <Card title="Band distribution" menu={<TileMenu entity="critAssessments" title="Assessments by criticality band" />}>
              {bandParts.length === 0 ? <Empty label={loading ? 'Loading…' : 'No assessments yet'} /> : (
                <div className="flex items-center gap-4">
                  <Donut entity="critAssessments" parts={bandParts} label="Assessments by criticality band" size={150} thickness={26}
                    center={<span className="text-center leading-tight"><b className="block text-[20px] text-slate-900 tabular-nums">{total}</b><span className="text-[10px] text-slate-500">assessments</span></span>} />
                  <div className="min-w-0 flex-1"><LegendRows entity="critAssessments" parts={bandParts} total={total} /></div>
                </div>
              )}
            </Card>

            <Card title="By kind" menu={<TileMenu entity="critAssessments" title="Assessments by kind" />}>
              {total === 0 ? <Empty label={loading ? 'Loading…' : 'No assessments yet'} /> : (
                <div className="flex items-center gap-4">
                  <Donut entity="critAssessments" parts={kindParts} label="Assessments by kind" size={150} thickness={26} />
                  <div className="min-w-0 flex-1"><LegendRows entity="critAssessments" parts={kindParts} total={total} /></div>
                </div>
              )}
            </Card>

            <Card title="Approval status mix" menu={<TileMenu entity="critAssessments" title="Assessments by approval status" />}>
              {statusRows.length === 0 ? <Empty label={loading ? 'Loading…' : 'No assessments yet'} /> : <BarList entity="critAssessments" rows={statusRows} max={Math.max(1, total)} stacked />}
            </Card>
          </div>

          {/* Top 10 by band weight: each bar opens that assessment */}
          <Card title="Top 10 by criticality">
            {top.length === 0 ? <Empty label={loading ? 'Loading…' : 'No data'} /> : <BarList entity="critAssessments" scope="none" rows={top} max={4} labelWidth={260} />}
          </Card>

          {/* Overdue approvals */}
          <Card title={`Overdue approvals (> ${CRIT_SLA_DAYS} days in review)`} menu={<TileMenu entity="critAssessments" filters={{ overdue: '1' }} title="Overdue approvals" />}>
            {overdue.length === 0 ? (
              <p className="text-xs text-slate-500">All in-flight approvals are within SLA.</p>
            ) : (
              <div className="overflow-x-auto rounded-md border border-slate-200">
                <table className="min-w-full text-sm">
                  <thead className="bg-slate-50 text-left text-[10px] uppercase tracking-wide text-slate-500">
                    <tr>
                      <th className="px-3 py-2">Kind</th>
                      <th className="px-3 py-2">Assessment</th>
                      <th className="px-3 py-2">Current status</th>
                      <th className="px-3 py-2 text-right">Days in review</th>
                      <th className="px-3 py-2 text-right">Open</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {overdue.map((r) => (
                      <tr key={`${r.kind}-${r.id}`} className="hover:bg-slate-50">
                        <td className="px-3 py-2 text-xs uppercase font-mono text-slate-600">{r.kind}</td>
                        <td className="px-3 py-2 text-sm text-slate-900">{r.name}</td>
                        <td className="px-3 py-2 text-xs text-slate-700">{words(critStatus(r))}</td>
                        <td className="px-3 py-2 text-right text-sm font-mono text-rose-700">{critDaysInReview(r)}</td>
                        <td className="px-3 py-2 text-right">
                          <Link href={`/assets/criticality-assessments?open=${r.kind}:${r.id}`} className="text-xs text-primary-700 hover:underline">Open →</Link>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>
        </div>
      </div>
    </div>
  );
}

function KpiTile({ label, value, icon: Icon, tone, hint }: {
  label: string; value: ReactNode; icon: typeof ShieldCheck; tone: 'slate' | 'teal' | 'emerald' | 'rose'; hint?: string;
}) {
  const tones = {
    slate: 'bg-slate-50 text-slate-700 border-slate-200',
    teal: 'bg-primary-50 text-primary-700 border-primary-200',
    emerald: 'bg-emerald-50 text-emerald-700 border-emerald-200',
    rose: 'bg-rose-50 text-rose-700 border-rose-200',
  }[tone];
  return (
    <div className="rounded-xl border border-slate-200 bg-white p-3 shadow-sm">
      <div className="flex items-center gap-2">
        <div className={`flex h-8 w-8 items-center justify-center rounded-lg border ${tones}`}>
          <Icon className="h-4 w-4" />
        </div>
        <div className="min-w-0">
          <p className="text-[10px] font-medium uppercase tracking-wider text-slate-500 truncate">{label}</p>
          <p className="text-lg font-bold text-slate-900 tabular-nums leading-tight">{value}</p>
        </div>
      </div>
      {hint && <p className="mt-1 text-[10px] text-slate-500 truncate">{hint}</p>}
    </div>
  );
}

function Card({ title, menu, children }: { title: string; menu?: ReactNode; children: ReactNode }) {
  return (
    <section data-tile className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
      <div className="mb-2 flex items-center gap-2">
        <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-600">{title}</h3>
        <span className="ml-auto">{menu}</span>
      </div>
      {children}
    </section>
  );
}

function Empty({ label }: { label: string }) {
  return <p className="text-center text-xs text-slate-500 py-10">{label}</p>;
}
