'use client';

/** Where it is weak: score by benchmark with every asset's score (D5), by business context (D6), section heatmap (D7). */
import { useState } from 'react';
import { useRouter } from 'next/navigation';
import { Card, Empty, Loading, Pill, nfmt, plural } from '../../../dashboard/_components/kit';
import { bandTone, benchShort, cap, critTone, CRIT_ORDER, pct, sectionLabel, Source, useDash } from './lib';
import { DotStrip, Seg, Track } from './viz';
import { openAsset } from './AssetsSection';

type Bench = { benchmark: string; assets: number; scanned: number; rules: number; score: number | null; crit_high_failed: number; delta_30d: number | null; scores: [number, number | null, string][] };

export function BenchmarkCard({ data, loading, onPick }: { data?: Bench[]; loading: boolean; onPick: (b: string) => void }) {
  const router = useRouter();
  return (
    <Card title="Score by benchmark" sub="Bar = pass %. Each dot is one asset's own score, so the spread shows, not only the average. Click a row to filter.">
      {loading ? <Loading rows={6} /> : !data?.length ? <Empty title="No benchmark matched yet" body="Assets get a benchmark once their OS is classified." /> : (
        <div role="table" className="mt-2 text-[12px]">
          <div role="row" className="grid grid-cols-[1.8fr_.4fr_.9fr_190px_.6fr_.45fr] gap-3 border-b border-[#E2E5EC] pb-1.5 text-[10.5px] font-semibold uppercase tracking-[.06em] text-[#64748B]">
            <span>Benchmark</span><span className="text-right">Assets</span><span>Pass %</span><span>Asset spread 0 – 100%</span><span className="text-right" data-tip="Failing critical + high checks">Crit/high fail</span><span className="text-right">Δ 30 d</span>
          </div>
          {data.map((b) => (
            <div key={b.benchmark} role="row" tabIndex={0} onClick={() => onPick(b.benchmark)} onKeyDown={(e) => e.key === 'Enter' && onPick(b.benchmark)}
              className="grid cursor-pointer grid-cols-[1.8fr_.4fr_.9fr_190px_.6fr_.45fr] items-center gap-3 border-b border-[#EEF1F5] py-2 hover:bg-[#F6F7FB] outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96]">
              <div className="min-w-0"><p className="m-0 truncate font-semibold" data-tip={b.benchmark}>{benchShort(b.benchmark)}</p><p className="m-0 text-[11px] text-[#64748B]">{nfmt(b.rules)} applicable rules · {nfmt(b.scanned)} scanned</p></div>
              <span className="text-right font-semibold tabular-nums">{nfmt(b.assets)}</span>
              <span className="flex items-center gap-2"><Track v={b.score} w={80} tip={`${pct(b.score)} of measured checks pass`} /><b className="tabular-nums">{b.score == null ? '—' : b.score.toFixed(1)}</b></span>
              <span onClick={(e) => e.stopPropagation()}><DotStrip w={180} scores={b.scores} mean={b.score} onPick={(id) => openAsset(router, id)} /></span>
              <span className="text-right tabular-nums">{nfmt(b.crit_high_failed)}</span>
              <span className={`text-right font-semibold tabular-nums ${b.delta_30d == null ? 'text-[#94A3B8]' : b.delta_30d >= 0 ? 'text-[#047857]' : 'text-[#B91C1C]'}`} data-tip="Change in pass % against the same assets 30 days ago">
                {b.delta_30d == null ? '—' : `${b.delta_30d > 0 ? '+' : ''}${b.delta_30d.toFixed(1)}`}</span>
            </div>
          ))}
        </div>
      )}
      <Source>cis-dashboard/by-benchmark · posture grouped by matched_benchmark + per-asset scores</Source>
    </Card>
  );
}

type Grp = { dim: string; key: string; assets: number; scanned: number; passed: number; failed: number; weak: number };

export function ContextCard({ summary, onPick }: { summary: any; onPick: (dim: string, key: string) => void }) {
  const [dim, setDim] = useState<'criticality' | 'department' | 'environment' | 'os_family'>('criticality');
  const t = summary?.totals;
  if (!t) return <Card title="Score by business context"><Loading rows={5} /></Card>;
  const fillOf = { department: t.has_department, environment: t.has_environment } as Record<string, number>;
  const filled = dim in fillOf ? (t.assets ? fillOf[dim] / t.assets : 0) : 1;
  const rows = (summary.groups as Grp[]).filter((g) => g.dim === dim)
    .sort((a, b) => (dim === 'criticality' ? CRIT_ORDER.indexOf(a.key) - CRIT_ORDER.indexOf(b.key) : b.assets - a.assets));
  const rate = (g: Grp) => (g.passed + g.failed ? Math.round((g.passed / (g.passed + g.failed)) * 1000) / 10 : null);
  const crit = rows.find((g) => g.key === 'critical'), low = rows.find((g) => g.key === 'low');
  return (
    <Card title="Score by business context" sub="The same score, grouped by asset fields. Click a row to filter.">
      <div className="mt-2"><Seg label="Group by" value={dim} onChange={setDim} options={[{ k: 'criticality', label: 'Criticality' }, { k: 'department', label: 'Department' }, { k: 'environment', label: 'Environment' }, { k: 'os_family', label: 'OS family' }]} /></div>
      {filled < 0.5 ? (
        <Empty title={`${cap(dim)} is filled on ${Math.round(filled * 100)}% of assets`} body={`Fill ${dim} on ${nfmt(t.assets - (fillOf[dim] ?? 0))} assets in the Inventory to use this view. Criticality is shown by default.`} href="/assets?tab=inventory" cta="Open the Inventory" />
      ) : (
        <ul className="m-0 mt-2 flex list-none flex-col gap-1 p-0">
          {rows.map((g) => {
            const r = rate(g);
            return (
              <li key={g.key} tabIndex={0} onClick={() => onPick(dim, g.key)} onKeyDown={(e) => e.key === 'Enter' && onPick(dim, g.key)}
                className="grid cursor-pointer grid-cols-[110px_1fr_56px_70px] items-center gap-3 rounded-[8px] px-1 py-1.5 text-[12px] hover:bg-[#F6F7FB] outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96]">
                {dim === 'criticality' ? <Pill tone={critTone(g.key)} /> : <span className="truncate font-medium">{g.key}</span>}
                <Track v={r} tip={`${pct(r)} · ${g.weak} weak assets`} />
                <b className="text-right tabular-nums" style={{ color: bandTone(r).ink }}>{pct(r)}</b>
                <span className="text-right text-[11px] tabular-nums text-[#94A3B8]">{nfmt(g.assets)} assets</span>
              </li>
            );
          })}
        </ul>
      )}
      {dim === 'criticality' && crit && low && rate(crit) != null && rate(low) != null && (
        <p className="m-0 mt-3 rounded-[10px] bg-[#F6F7FB] px-3 py-2 text-[11.5px] leading-[1.5] text-[#334155]">
          {rate(crit)! < rate(low)! ? <><b>The most critical assets are the least hardened.</b> Critical-tier hosts score {(rate(low)! - rate(crit)!).toFixed(1)} points below low-tier hosts.</>
            : <>Critical-tier hosts score {(rate(crit)! - rate(low)!).toFixed(1)} points above low-tier hosts.</>} {nfmt(crit.weak)} critical assets are weak.
        </p>
      )}
      <div className="mt-3">
        <p className="m-0 text-[10.5px] font-semibold uppercase tracking-[.07em] text-[#64748B]">Scored assets by hardening band</p>
        <div className="mt-1.5 flex h-[10px] overflow-hidden rounded-[4px] bg-[#EEF1F5]">
          {[['strong', '#047857'], ['moderate', '#F59E0B'], ['weak', '#B91C1C']].map(([k, c]) => t[k] > 0 && <i key={k} className="block h-full" data-tip={`${cap(k)}: ${t[k]}`} style={{ width: `${(t[k] / (t.scored || 1)) * 100}%`, background: c }} />)}
        </div>
        <div className="mt-1 flex justify-between text-[11px] text-[#64748B]"><span>Strong ≥ 85 <b className="text-[#0F172A]">{nfmt(t.strong)}</b></span><span>Moderate 55–84 <b className="text-[#0F172A]">{nfmt(t.moderate)}</b></span><span>Weak &lt; 55 <b className="text-[#B91C1C]">{nfmt(t.weak)}</b></span></div>
      </div>
      <Source>cis-dashboard/summary · posture × grc_it_assets fields</Source>
    </Card>
  );
}

const heat = (s: number | null) => (s == null ? '#F8FAFC' : s >= 85 ? '#CDEBD9' : s >= 70 ? '#E6F2D8' : s >= 55 ? '#FCEFC9' : s >= 40 ? '#F9DCC4' : '#F4C7C3');

export function HeatmapCard({ params, benchmarks, onCell }: { params: Record<string, string>; benchmarks?: Bench[]; onCell: (section: string, by: string, group: string) => void }) {
  const [bench, setBench] = useState<string>('');
  const [by, setBy] = useState<'criticality' | 'os' | 'department' | 'environment'>('criticality');
  const q = useDash<any>('heatmap', { ...params, by, ...(bench ? { benchmark: bench } : {}) });
  const d = q.data;
  const cell = (sec: string, g: string) => d?.cells.find((c: any) => c.section === sec && c.group === g);
  const worst = d?.sections?.filter((s: any) => s.score != null).sort((a: any, b: any) => a.score - b.score)[0];
  const best = d?.sections?.filter((s: any) => s.score != null).sort((a: any, b: any) => b.score - a.score)[0];
  return (
    <Card title={`Section heatmap${d?.benchmark ? ` · ${benchShort(d.benchmark)}` : ''}`} busy={q.isFetching}
      sub="Pass % per benchmark section × asset group. Read across to find hardening missing everywhere; down to find the group behind. Click a cell to filter."
      aside={<div className="flex flex-wrap items-center gap-2">
        <select aria-label="Benchmark" value={bench || d?.benchmark || ''} onChange={(e) => setBench(e.target.value)}
          className="h-[30px] max-w-[260px] rounded-[9px] border border-[#E2E5EC] bg-white px-2 text-[11.5px]">
          {(benchmarks ?? []).map((b) => <option key={b.benchmark} value={b.benchmark}>{benchShort(b.benchmark)} · {b.assets} assets</option>)}
        </select>
        <Seg label="Columns" value={by} onChange={setBy} options={[{ k: 'criticality', label: 'Criticality' }, { k: 'os', label: 'OS build' }, { k: 'department', label: 'Department' }, { k: 'environment', label: 'Environment' }]} />
      </div>}>
      {q.isLoading ? <Loading rows={7} /> : !d?.sections?.length ? <Empty title="Nothing measured on this benchmark" body="No passed or failed result matches the filters." /> : (
        <div className="mt-2 flex flex-col gap-4 xl:flex-row">
          <div className="min-w-0 flex-1 overflow-x-auto">
            <div role="table" aria-label="Section heatmap" className="grid gap-1 text-[11.5px]" style={{ gridTemplateColumns: `minmax(150px,1.3fr) repeat(${d.groups.length}, minmax(72px,1fr))` }}>
              <div role="columnheader" className="self-end pb-1 text-[10.5px] font-semibold uppercase text-[#64748B]">Section · rules</div>
              {d.groups.map((g: any) => <div key={g.group} role="columnheader" className="pb-1 text-center text-[10.5px] font-semibold uppercase text-[#64748B]">{by === 'criticality' ? cap(g.group) : g.group}<div className="font-normal normal-case text-[#94A3B8]">{plural(g.assets, 'asset')}</div></div>)}
              {d.sections.map((s: any) => [
                <div key={`h${s.section}`} role="rowheader" className="flex items-center whitespace-nowrap pr-2 font-medium text-[#334155]">{sectionLabel(s.section)} <span className="ml-1 text-[#94A3B8]">· {s.rules} rules</span></div>,
                ...d.groups.map((g: any) => {
                  const c = cell(s.section, g.group);
                  return <div key={`${s.section}-${g.group}`} role="cell" tabIndex={c ? 0 : -1} onClick={() => c && onCell(s.section, by, g.group)} onKeyDown={(e) => e.key === 'Enter' && c && onCell(s.section, by, g.group)}
                    data-tip={c ? `${sectionLabel(s.section)} × ${g.group}\n${pct(c.score)} pass · ${c.failed} failing of ${c.passed + c.failed} measured · ${c.assets} assets` : 'Not measured'}
                    className={`grid h-[30px] place-items-center rounded-[6px] font-semibold tabular-nums text-[#0F172A] ${c ? 'cursor-pointer hover:ring-2 hover:ring-[#005B96]' : ''} outline-none focus-visible:ring-2 focus-visible:ring-[#005B96]`}
                    style={{ background: heat(c?.score ?? null) }}>{c?.score == null ? '' : `${Math.round(c.score)}%`}</div>;
                }),
              ])}
            </div>
          </div>
          <div className="flex w-full shrink-0 flex-col gap-2 xl:w-[230px]">
            {worst && <div className="rounded-[10px] bg-[#FDECEC] px-3 py-2.5"><p className="m-0 text-[10.5px] font-bold uppercase text-[#991B1B]">Biggest gap</p>
              <p className="m-0 mt-0.5 text-[12.5px] font-semibold">{sectionLabel(worst.section)} · {pct(worst.score)}</p><p className="m-0 text-[11px] text-[#64748B]">{worst.failed} failing checks across {worst.assets} assets</p></div>}
            {best && best !== worst && <div className="rounded-[10px] bg-[#E7F5EE] px-3 py-2.5"><p className="m-0 text-[10.5px] font-bold uppercase text-[#047857]">Strongest</p>
              <p className="m-0 mt-0.5 text-[12.5px] font-semibold">{sectionLabel(best.section)} · {pct(best.score)}</p></div>}
            <p className="m-0 text-[11px] leading-[1.5] text-[#94A3B8]">Section titles are not stored yet (Library ingest), so sections show by CIS number. Linux SCAP rules carry no CIS number and group under “No CIS number”.</p>
          </div>
        </div>
      )}
      <Source>cis-dashboard/heatmap · grc_cis_latest_result grouped by section × asset group</Source>
    </Card>
  );
}
