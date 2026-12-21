'use client';

/**
 * CIS Benchmark estate dashboard (docs/cis-dashboard/PLAN.md, mockup-v2). One Filters button drives every card;
 * each card is one server request over the pre-aggregated grc_cis_* tables — never one request per asset.
 */
import { useMemo, useState } from 'react';
import { FilterBar } from '@/components/interactive';
import { Empty } from '../../../dashboard/_components/kit';
import { countAssets, filterGroups, SectionLabel, TipLayer, useCisFilters, useDash, when } from './lib';
import { CoverageCard, EstateScoreCard, KpiCard, TrendCard } from './PostureSection';
import { AssetsHistoryCard, MoversCard } from './AssetsSection';
import { BenchmarkCard, ContextCard, HeatmapCard } from './WeakSection';
import { DriftCard, ErrorsCard, FrameworkCard, TopRulesCard } from './ActSection';
import { RuleDrawer } from './RuleDrawer';

export default function CisEstateDashboard() {
  const f = useCisFilters();
  const [rule, setRule] = useState<number | null>(null);
  const summary = useDash<any>('summary', f.params);
  const trend = useDash<{ points: any[] }>('trend', { ...f.params, days: '90' });
  const benchQ = useDash<{ benchmarks: any[] }>('by-benchmark', f.params);
  const bench = { data: benchQ.data?.benchmarks, isLoading: benchQ.isLoading };
  const unfiltered = useDash<any>('summary', {}, f.value && Object.keys(f.value).length > 0);
  const groups = useMemo(() => filterGroups({ summary: unfiltered.data ?? summary.data, benchmarks: bench.data }),
    [unfiltered.data, summary.data, bench.data]);
  const add = (k: string, v: string) => f.setAll({ ...f.value, [k]: v });
  const t = summary.data?.totals;
  const nothing = t && t.assets === 0 && Object.keys(f.value).length > 0;

  return (
    <div className="flex flex-col gap-4" style={{ fontFamily: "var(--font-poppins), 'Poppins', system-ui, sans-serif" }}>
      <TipLayer />
      <div className="flex flex-wrap items-center gap-3">
        <FilterBar groups={groups} value={f.value} onChange={f.setAll} count={countAssets} />
        <span className="ml-auto text-[11.5px] text-[#64748B]" data-tip="Built from every scan run; refreshed seconds after a scan finishes and nightly">
          {t ? <>{t.assets.toLocaleString()} assets in scope · data as of {when(summary.data?.as_of, true)}</> : ' '}
        </span>
      </div>

      {nothing ? (
        <Empty title="No asset matches these filters" body="Remove a filter chip above, or clear them all." />
      ) : <>
        <SectionLabel title="Posture" sub="How hardened the estate is now, and how that has moved" />
        <div className="grid grid-cols-1 gap-4 xl:grid-cols-[1fr_1.25fr]">
          <EstateScoreCard summary={summary.data} trend={trend.data?.points} />
          <KpiCard summary={summary.data} trend={trend.data?.points} />
        </div>
        <div className="grid grid-cols-1 gap-4 xl:grid-cols-[1.9fr_1fr]">
          <TrendCard params={f.params} />
          <CoverageCard summary={summary.data} />
        </div>

        <SectionLabel title="Assets" sub="Each asset's scans: latest against previous, the change, and every run" />
        <AssetsHistoryCard params={f.params} />
        <MoversCard params={f.params} />

        <SectionLabel title="Where it is weak" sub="By benchmark, by business context, by benchmark section" />
        <div className="grid grid-cols-1 gap-4 xl:grid-cols-[1.5fr_1fr]">
          <BenchmarkCard data={bench.data} loading={bench.isLoading} onPick={(b) => add('benchmark', b)} />
          <ContextCard summary={summary.data} onPick={(dim, key) => add(dim, key)} />
        </div>
        <HeatmapCard params={f.params} benchmarks={bench.data}
          onCell={(section, by, group) => f.setAll({ ...f.value, section, ...(by !== 'os' ? { [by]: group } : {}) })} />

        <SectionLabel title="Act" sub="What to fix first, what just changed, and why checks error" />
        <div className="grid grid-cols-1 gap-4 xl:grid-cols-[1.5fr_1fr]">
          <TopRulesCard params={f.params} onRule={setRule} />
          <div className="flex flex-col gap-4">
            <DriftCard params={f.params} onRule={setRule} />
            <ErrorsCard params={f.params} />
          </div>
        </div>
        <FrameworkCard />
      </>}
      {rule != null && <RuleDrawer pluginId={rule} params={f.params} onClose={() => setRule(null)} />}
    </div>
  );
}
