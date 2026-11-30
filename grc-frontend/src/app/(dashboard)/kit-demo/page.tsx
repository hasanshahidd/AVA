'use client';

/**
 * Kit showcase — one tile of every chart kind on LIVE findings data, to prove download / print /
 * customize end to end (docs/interactive/KIT.md §10). Not in the navigation; open /kit-demo.
 * Each tile's number, its drawer total and its CSV / Excel row count come from the same basis.
 */
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { BarList, Donut, FilterChips, HeatGrid, LegendRows, StackBar, StatRows, TileMenu, usePageFilters, type Datum, type GridCol, type GridRow } from '@/components/interactive';
import { findingsSummary } from '@/lib/interactive/api';
import { AGE_OPTIONS, ASSESSMENT_OPTIONS, assessmentOf } from '@/lib/interactive/entities/findings';
import { SEV, SEV_ORDER, nfmt } from '@/lib/interactive/tokens';
import { Card, Loading, Unavailable } from '../dashboard/_components/kit';

const AGES = ['0-7 days', '8-30 days', '31-90 days', '90+ days'];

export default function KitDemoPage() {
  const pf = usePageFilters();
  const q = useQuery({ queryKey: ['idash', 'kit-demo', pf.filters], queryFn: () => findingsSummary(pf.filters), placeholderData: keepPreviousData, staleTime: 15_000, retry: 1 });
  const f = q.data?.findings;
  // a longer list (one bar per scan source) so sort and top-N have something to do
  const byAsset = useQuery({ queryKey: ['idash', 'kit-demo', 'source', pf.filters], queryFn: () => findingsSummary(pf.filters, 'source'), placeholderData: keepPreviousData, staleTime: 15_000, retry: 1 });
  const assets: Datum[] = (byAsset.data?.groups ?? []).map((g) => ({ key: g.key, label: g.label, n: g.count, filters: { source: g.key } }));
  const menu = (title: string) => ({ menu: <TileMenu entity="findings" title={title} />, busy: q.isFetching && !q.isLoading });
  const state = q.isLoading ? <Loading rows={5} /> : !f ? <Unavailable what="Finding metrics" href="/vulnerabilities" /> : null;

  const sev: Datum[] = SEV_ORDER.map((s) => ({ key: s, label: SEV[s].label, n: f?.by_severity?.[s] ?? 0, c: SEV[s].c, filters: { severity: s } }));
  const sevTotal = sev.reduce((t, p) => t + p.n, 0);
  const byA: Record<string, number> = {};
  for (const s of f?.by_source ?? []) { const k = assessmentOf(s.source); byA[k] = (byA[k] ?? 0) + s.open; }
  const assess: Datum[] = ASSESSMENT_OPTIONS.filter((o) => o.value in byA).map((o) => ({ key: o.value, label: o.label, n: byA[o.value], filters: { assessment: o.value } }));
  const on = (k: string) => k in pf.filters;
  const signals: Datum[] = f ? [
    { key: 'inet', label: 'Internet-facing assets', n: f.internet_exposed, of: on('internet_facing') ? undefined : f.open, filters: { internet_facing: '1' } },
    { key: 'cve', label: 'Carry a CVE', n: f.with_cve, of: on('has_cve') ? undefined : f.open, filters: { has_cve: '1' } },
    { key: 'exploit', label: 'Public exploit', n: f.public_exploit, filters: { has_exploit: '1' } },
    { key: 'kev', label: 'CISA KEV', n: f.kev, filters: { kev: '1' } },
    { key: 'epss', label: 'EPSS ≥ 10%', n: f.high_epss, filters: { epss: '0.1..' } },
  ] : [];
  const rows: GridRow[] = SEV_ORDER.map((s) => ({ key: s, label: SEV[s].label, c: SEV[s].c, ink: SEV[s].ink, filters: { severity: s }, total: f?.by_severity?.[s] ?? 0 }));
  const cols: GridCol[] = AGES.map((a, i) => ({ key: a, label: a.replace(' days', '').replace('-', '–'), full: AGE_OPTIONS[i].label, filters: { age: AGE_OPTIONS[i].value }, total: f?.by_age?.[a] }));

  return (
    <div data-kit-demo className="mx-auto flex w-full max-w-[1560px] flex-col gap-3 pb-4 text-[#0F172A]">
      <h1 className="sr-only">Kit showcase — download, print, customize</h1>
      <div><FilterChips entity="findings" label="Page filtered by" floating /></div>
      <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-12">
        <Card title="Stacked bar · findings by severity" sub={`${nfmt(f?.open)} open findings`} className="xl:col-span-4" {...menu('Stacked bar · findings by severity')}>
          {state ?? <><StackBar entity="findings" parts={sev} label="Open findings by severity" /><div className="mt-3 flex flex-1 flex-col"><LegendRows entity="findings" parts={sev} total={sevTotal} fill /></div></>}
        </Card>
        <Card title="Donut · findings by severity" sub="Same numbers, as a donut" className="xl:col-span-4" {...menu('Donut · findings by severity')}>
          {state ?? (
            <div className="flex flex-1 items-center gap-5">
              <Donut entity="findings" parts={sev} label="Open findings by severity" center={<span className="text-[18px] font-semibold tabular-nums">{nfmt(sevTotal)}</span>} />
              <div className="flex min-w-0 flex-1 flex-col"><LegendRows entity="findings" parts={sev} total={sevTotal} /></div>
            </div>
          )}
        </Card>
        <Card title="Bar list · findings by assessment" sub="Open findings by scan type" className="xl:col-span-4" {...menu('Bar list · findings by assessment')}>
          {state ?? <BarList entity="findings" rows={assess} stacked fill />}
        </Card>
        <Card title="Bar list · findings by source" sub="Open findings per scan source" className="xl:col-span-4" {...menu('Bar list · findings by source')}>
          {byAsset.isLoading ? <Loading rows={5} /> : <BarList entity="findings" rows={assets} />}
        </Card>
        <Card title="Stat rows · exploitability signals" sub="Share of open findings" className="xl:col-span-4" {...menu('Stat rows · exploitability signals')}>
          {state ?? <StatRows entity="findings" rows={signals} fill />}
        </Card>
        <Card title="Heat grid · finding age" sub="Open findings by severity and days since first detected" className="xl:col-span-4" {...menu('Heat grid · finding age')}>
          {state ?? <div className="-mx-1 flex-1"><HeatGrid entity="findings" rows={rows} cols={cols} corner="Severity" caption="Open findings by severity and age" value={(r, c) => f?.age_by_severity?.[r.key]?.[c.key] ?? 0} /></div>}
        </Card>
      </div>
    </div>
  );
}
