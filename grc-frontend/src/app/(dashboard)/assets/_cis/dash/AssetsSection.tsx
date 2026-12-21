'use client';

/** Assets: every asset's scan history (D14, server sorted and paged) and the biggest movers (D15). */
import { useState } from 'react';
import { useRouter } from 'next/navigation';
import { ArrowDown, ArrowUp, ChevronLeft, ChevronRight } from 'lucide-react';
import { Card, Empty, Loading, Pill, nfmt } from '../../../dashboard/_components/kit';
import { ageDays, benchShort, critTone, METHOD, Source, useDash, when } from './lib';
import { Delta, MiniStack, Score, Seg, Spark } from './viz';

type Row = {
  id: number; name: string; os_normalized: string | null; criticality: string; matched_benchmark: string | null; scans: number;
  last_scan_at: string | null; last_method: string | null; score: number | null; passed: number; failed: number; error: number; na: number;
  latest: number | null; previous: number | null; change: number | null; points: [number, number | null, boolean][] | null;
};
const COLS: { k: string; label: string; sort?: string; cls?: string }[] = [
  { k: 'asset', label: 'Asset', sort: 'asset' }, { k: 'bench', label: 'Benchmark' }, { k: 'scans', label: 'Scans', sort: 'scans', cls: 'text-right' },
  { k: 'last', label: 'Last scan', sort: 'last_scan' }, { k: 'latest', label: 'Latest', sort: 'latest', cls: 'text-right' },
  { k: 'prev', label: 'Previous', sort: 'previous', cls: 'text-right' }, { k: 'change', label: 'Change', sort: 'change' },
  { k: 'spark', label: "Every run's score" }, { k: 'mix', label: 'Pass · fail · error · N/A' },
];
const PAGE = 15;

export const openAsset = (router: ReturnType<typeof useRouter>, id: number) => router.push(`/assets/${id}?tab=compliance`);

export function AssetsHistoryCard({ params }: { params: Record<string, string> }) {
  const router = useRouter();
  const [sort, setSort] = useState('change');
  const [dir, setDir] = useState<'asc' | 'desc'>('asc');
  const [preset, setPreset] = useState<'all' | 'declining' | 'never_rescanned'>('all');
  const [page, setPage] = useState(0);
  const q = useDash<{ total: number; assets: Row[] }>('assets', { ...params, sort, dir, preset, skip: page * PAGE, limit: PAGE });
  const rows = q.data?.assets ?? [];
  const total = q.data?.total ?? 0;
  const by = (s: string) => { if (s === sort) setDir(dir === 'asc' ? 'desc' : 'asc'); else { setSort(s); setDir(s === 'asset' ? 'asc' : s === 'change' ? 'asc' : 'desc'); } setPage(0); };
  return (
    <Card title="Assets and their scan history" busy={q.isFetching}
      sub="One row per asset: latest vs previous run, the change, and every run's score as a line. Click a header to sort; click a row to open the asset."
      aside={<Seg label="Preset" value={preset} onChange={(p) => { setPreset(p); setPage(0); }}
        options={[{ k: 'all', label: 'All scanned' }, { k: 'declining', label: 'Declining' }, { k: 'never_rescanned', label: 'Never rescanned' }]} />}>
      {q.isLoading ? <Loading rows={8} /> : !rows.length ? <Empty title="No asset matches" body="Nothing scanned matches this preset and the filters. Edit or clear the filters." /> : (
        <div className="mt-2 overflow-x-auto">
          <div role="table" aria-label="Assets and their scan history" className="min-w-[1080px] text-[12px]">
            <div role="row" className="grid grid-cols-[1.6fr_1.2fr_.5fr_.9fr_.6fr_.6fr_.7fr_1fr_1.2fr] gap-3 border-b border-[#E2E5EC] pb-2 text-[10.5px] font-semibold uppercase tracking-[.06em] text-[#64748B]">
              {COLS.map((c) => (
                <div key={c.k} role="columnheader" className={c.cls} aria-sort={c.sort === sort ? (dir === 'asc' ? 'ascending' : 'descending') : c.sort ? 'none' : undefined}>
                  {c.sort ? <button type="button" onClick={() => by(c.sort!)} className="inline-flex cursor-pointer items-center gap-0.5 border-0 bg-transparent p-0 font-[inherit] uppercase text-inherit hover:text-[#0F172A] outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96]">
                    {c.label}{c.sort === sort && (dir === 'asc' ? <ArrowUp size={11} /> : <ArrowDown size={11} />)}</button> : c.label}
                </div>
              ))}
            </div>
            {rows.map((r) => {
              const age = ageDays(r.last_scan_at), m = r.last_method ? METHOD[r.last_method] : null;
              return (
                <div key={r.id} role="row" tabIndex={0} onClick={() => openAsset(router, r.id)} onKeyDown={(e) => e.key === 'Enter' && openAsset(router, r.id)}
                  className="grid cursor-pointer grid-cols-[1.6fr_1.2fr_.5fr_.9fr_.6fr_.6fr_.7fr_1fr_1.2fr] items-center gap-3 border-b border-[#EEF1F5] py-2 hover:bg-[#F6F7FB] outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96]">
                  <div role="cell" className="min-w-0"><p className="m-0 truncate font-semibold text-[#0F172A]">{r.name}</p>
                    <p className="m-0 flex items-center gap-1.5 truncate text-[11px] text-[#64748B]">{r.os_normalized || 'OS unknown'} <Pill tone={critTone(r.criticality)} /></p></div>
                  <div role="cell" className="truncate text-[#334155]" data-tip={r.matched_benchmark || 'No benchmark for this OS'}>{benchShort(r.matched_benchmark)}</div>
                  <div role="cell" className="text-right font-semibold tabular-nums">{nfmt(r.scans)}</div>
                  <div role="cell"><p className={`m-0 ${age != null && age > 30 ? 'font-semibold text-[#B91C1C]' : 'text-[#0F172A]'}`}>{when(r.last_scan_at, (age ?? 99) < 2)}{age != null && age > 30 ? ` · ${age} d` : ''}</p>
                    {m && <p className="m-0 flex items-center gap-1 text-[11px] text-[#64748B]"><i className="h-[6px] w-[6px] rounded-full" style={{ background: m.c }} />{m.label}</p>}</div>
                  <div role="cell" className="text-right"><Score v={r.latest ?? r.score} /></div>
                  <div role="cell" className="text-right tabular-nums text-[#64748B]">{r.previous == null ? '—' : r.previous.toFixed(1)}</div>
                  <div role="cell"><Delta v={r.change} first={r.scans === 1} /></div>
                  <div role="cell"><Spark values={(r.points ?? []).map((p) => p[1])} tip={(r.points ?? []).map((p) => `#${p[0]}: ${p[1] ?? '—'}${p[2] ? ' (partial)' : ''}`).join('\n')} /></div>
                  <div role="cell"><MiniStack w={130} parts={[{ k: 'passed', n: r.passed }, { k: 'failed', n: r.failed }, { k: 'error', n: r.error }, { k: 'skipped', n: r.na }]} /></div>
                </div>
              );
            })}
          </div>
          <div className="mt-2 flex items-center justify-end gap-2 text-[11.5px] text-[#64748B]">
            <span className="tabular-nums">{page * PAGE + 1}–{Math.min(total, (page + 1) * PAGE)} of {nfmt(total)}</span>
            <button type="button" aria-label="Previous page" disabled={!page} onClick={() => setPage(page - 1)} className="grid h-7 w-7 cursor-pointer place-items-center rounded-full border border-[#E2E5EC] bg-white disabled:opacity-40"><ChevronLeft size={14} /></button>
            <button type="button" aria-label="Next page" disabled={(page + 1) * PAGE >= total} onClick={() => setPage(page + 1)} className="grid h-7 w-7 cursor-pointer place-items-center rounded-full border border-[#E2E5EC] bg-white disabled:opacity-40"><ChevronRight size={14} /></button>
          </div>
        </div>
      )}
      <Source>cis-dashboard/assets · grc_cis_scan_session (one window query) + grc_cis_asset_posture</Source>
    </Card>
  );
}

type Mover = { id: number; name: string; os_normalized: string | null; criticality: string; start_score: number; end_score: number; change: number; points: number[] };

export function MoversCard({ params }: { params: Record<string, string> }) {
  const router = useRouter();
  const [window, setWindow] = useState<'prev' | '30d' | '90d'>('30d');
  const q = useDash<{ improving: Mover[]; declining: Mover[]; moved: number }>('movers', { ...params, window });
  const list = (rows: Mover[], up: boolean) => (
    <div className="min-w-0 flex-1">
      <p className="m-0 mb-1 text-[11px] font-semibold uppercase tracking-[.07em]" style={{ color: up ? '#047857' : '#991B1B' }}>{up ? 'Top 5 improving' : 'Top 5 declining'}</p>
      {!rows.length ? <Empty compact title={up ? 'No asset improved' : 'No asset declined'} body="Only assets scanned inside the window count." /> : rows.map((r) => (
        <div key={r.id} tabIndex={0} role="button" onClick={() => openAsset(router, r.id)} onKeyDown={(e) => e.key === 'Enter' && openAsset(router, r.id)}
          className="grid cursor-pointer grid-cols-[1fr_90px_90px_64px] items-center gap-2 border-b border-[#EEF1F5] py-2 text-[12px] last:border-0 hover:bg-[#F6F7FB] outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96]">
          <div className="min-w-0"><p className="m-0 truncate font-semibold">{r.name}</p><p className="m-0 truncate text-[11px] text-[#64748B]">{r.os_normalized || '—'} · {r.criticality}</p></div>
          <Spark values={[r.start_score, ...r.points]} w={86} h={24} color={up ? '#047857' : '#B91C1C'} dirColor={false} tip={`Before the window: ${r.start_score}\nIn the window: ${r.points.join(' → ')}`} />
          <span className="tabular-nums text-[#64748B]">{r.start_score.toFixed(1)} → <Score v={r.end_score} /></span>
          <Delta v={r.change} />
        </div>
      ))}
    </div>
  );
  return (
    <Card title="Biggest movers" busy={q.isFetching} sub="Score of the last scan in the window minus the last scan before it. Assets not scanned in the window are left out."
      aside={<Seg label="Window" value={window} onChange={setWindow} options={[{ k: 'prev', label: 'Since previous run' }, { k: '30d', label: '30 d' }, { k: '90d', label: '90 d' }]} />}>
      {q.isLoading ? <Loading rows={6} /> : <div className="mt-2 flex flex-col gap-6 lg:flex-row">{list(q.data?.improving ?? [], true)}{list(q.data?.declining ?? [], false)}</div>}
      <Source>cis-dashboard/movers?window={window} · grc_cis_scan_session.score_after</Source>
    </Card>
  );
}
