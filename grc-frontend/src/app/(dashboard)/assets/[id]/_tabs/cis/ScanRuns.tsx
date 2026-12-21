'use client';

/** Scan runs: score over runs, every run with what it changed (diff), and any two runs compared. */
import { Fragment, useEffect, useState } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { Card, Empty, Loading, Pill, T, nfmt } from '../../../../dashboard/_components/kit';
import { bandTone, dur, METHOD, pct, sectionLabel, sevTone, Source, STATUS, TRIGGER, useAssetCis, when } from '../../../_cis/dash/lib';
import { Delta, MiniStack, Score } from '../../../_cis/dash/viz';

type Run = {
  session_key: string; seq: number; started_at: string; method: string; mixed_method: boolean; triggered_by: string | null; triggered_by_name: string | null;
  connection_name: string | null; duration_s: number | null; rules_checked: number; run_passed: number; run_failed: number; run_error: number; run_na: number;
  score_after: number | null; change: number | null; newly_failed: number; newly_fixed: number; newly_errored: number; is_partial: boolean; settled: boolean; inferred: boolean;
};

function RunsChart({ runs }: { runs: Run[] }) {
  const pts = [...runs].reverse();
  const W = 760, H = 170, top = 14, h = 110, left = 34;
  const x = (i: number) => left + (pts.length < 2 ? (W - left) / 2 : (i / (pts.length - 1)) * (W - left - 10));
  const y = (v: number) => top + h - (v / 100) * h;
  const maxF = Math.max(1, ...pts.map((r) => r.run_failed));
  const line = pts.map((r, i) => (r.score_after == null ? null : `${x(i)},${y(r.score_after)}`)).filter(Boolean).join(' ');
  return (
    <svg viewBox={`0 0 ${W} ${H}`} width="100%" role="img" aria-label="Score after each scan run">
      {[0, 55, 85, 100].map((v) => <g key={v}><line x1={left} x2={W - 6} y1={y(v)} y2={y(v)} stroke={v === 55 || v === 85 ? T.border : T.track} strokeDasharray={v === 55 || v === 85 ? '3 3' : undefined} />
        <text x={0} y={y(v) + 4} fontSize={10} fill={T.faint}>{v}%</text></g>)}
      {pts.map((r, i) => <rect key={`b${r.session_key}`} x={x(i) - 4} y={H - 4 - (r.run_failed / maxF) * 30} width={8} height={(r.run_failed / maxF) * 30} fill="#FCA5A5" opacity={0.7} />)}
      <polyline points={line} fill="none" stroke={T.base} strokeWidth={2} />
      {pts.map((r, i) => r.score_after != null && (
        <circle key={r.session_key} cx={x(i)} cy={y(r.score_after)} r={4.5} tabIndex={0}
          fill={r.is_partial ? '#fff' : METHOD[r.method]?.c ?? T.base} stroke={METHOD[r.method]?.c ?? T.base} strokeWidth={2}
          data-tip={`Run #${r.seq} · ${when(r.started_at, true)} · ${METHOD[r.method]?.label ?? r.method}${r.is_partial ? ' · partial' : ''}\nScore ${pct(r.score_after)}${r.change != null ? ` (${r.change > 0 ? '+' : ''}${r.change.toFixed(1)})` : ''}\n${r.run_failed} failed in this run · ${r.newly_failed} newly failing · ${r.newly_fixed} fixed`} />
      ))}
      <text x={W - 6} y={H - 40} fontSize={10} fill={T.faint} textAnchor="end">bars: rules failed in the run · hollow dot = partial run</text>
    </svg>
  );
}

function RunDiff({ assetId, run }: { assetId: number; run: Run }) {
  const q = useAssetCis<any>(assetId, `scan-runs/${encodeURIComponent(run.session_key)}/diff`);
  if (q.isLoading) return <Loading rows={3} />;
  if (!q.data) return <p className="m-0 text-[12px] text-[#94A3B8]">Could not load this run's changes.</p>;
  const block = (title: string, rows: any[], tone: string) => (
    <div className="min-w-0 flex-1">
      <p className="m-0 mb-1 text-[11px] font-semibold uppercase tracking-[.06em]" style={{ color: tone }}>{title} · {rows.length}</p>
      {!rows.length ? <p className="m-0 text-[11.5px] text-[#94A3B8]">None</p> : (
        <ul className="m-0 max-h-[220px] list-none overflow-y-auto p-0">
          {rows.map((r) => <li key={r.plugin_id} className="flex items-center gap-2 border-b border-[#EEF1F5] py-1 text-[11.5px] last:border-0">
            <Pill tone={sevTone(r.severity)} /><code className="text-[10.5px] text-[#64748B]">{r.rule_id}</code><span className="truncate" data-tip={r.found || r.title}>{r.title}</span></li>)}
        </ul>
      )}
    </div>
  );
  return (
    <div className="rounded-[10px] bg-[#F8FAFC] p-3">
      <p className="m-0 mb-2 text-[11.5px] text-[#64748B]">Against each rule's verdict before this run{q.data.previous ? ` (last full picture: run #${q.data.previous.seq}, ${when(q.data.previous.started_at)})` : ' (first run: nothing to compare)'}</p>
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-[repeat(auto-fit,minmax(200px,1fr))]">
        {block('Newly failing', q.data.newly_failing, '#991B1B')}
        {block('Newly passing', q.data.newly_passing, '#047857')}
        {block('Other changes', q.data.other_flips.map((r: any) => ({ ...r, title: `${STATUS[r.before]?.label ?? r.before ?? 'none'} → ${STATUS[r.after]?.label ?? r.after}: ${r.title}` })), '#475569')}
      </div>
    </div>
  );
}

function Compare({ assetId, runs }: { assetId: number; runs: Run[] }) {
  const latest = runs[0];
  const other = runs.find((r) => r !== latest && !r.is_partial && r.method !== latest?.method) ?? runs.find((r) => r !== latest && !r.is_partial) ?? runs[1];
  const [a, setA] = useState(other?.session_key ?? '');
  const [b, setB] = useState(latest?.session_key ?? '');
  useEffect(() => { if (!a && other) setA(other.session_key); if (!b && latest) setB(latest.session_key); }, [a, b, other, latest]);
  const q = useAssetCis<any>(assetId, 'scan-runs/compare', { a, b, limit: 200 }, !!a && !!b && a !== b);
  const label = (r: Run) => `#${r.seq} · ${when(r.started_at, true)} · ${METHOD[r.method]?.label ?? r.method}${r.is_partial ? ' (partial)' : ''} · ${pct(r.score_after)}`;
  const pick = (v: string, set: (s: string) => void, aria: string) => (
    <select aria-label={aria} value={v} onChange={(e) => set(e.target.value)} className="h-[30px] max-w-[320px] rounded-[9px] border border-[#E2E5EC] bg-white px-2 text-[11.5px]">
      {runs.map((r) => <option key={r.session_key} value={r.session_key}>{label(r)}</option>)}
    </select>
  );
  return (
    <div className="mt-4 border-t border-[#EEF1F5] pt-3">
      <div className="flex flex-wrap items-center gap-2 text-[12px]">
        <b>Compare</b> {pick(a, setA, 'Run A')} <span className="text-[#94A3B8]">with</span> {pick(b, setB, 'Run B')}
        <span className="text-[11px] text-[#94A3B8]">Default: latest vs the previous full run by the other method, to spot agent ≠ agentless gaps.</span>
      </div>
      {a === b ? <p className="m-0 mt-2 text-[12px] text-[#94A3B8]">Pick two different runs.</p> : q.isLoading ? <Loading rows={3} /> : q.data && (
        <div className="mt-3 grid grid-cols-1 gap-4 lg:grid-cols-[1fr_1.4fr]">
          <div>
            <p className="m-0 mb-1 text-[10.5px] font-semibold uppercase tracking-[.07em] text-[#64748B]">Section scores · A → B</p>
            {(q.data.sections as any[]).map((s) => (
              <div key={s.section} className="grid grid-cols-[110px_50px_50px_1fr] items-center gap-2 py-0.5 text-[11.5px]">
                <span className="truncate">{sectionLabel(s.section)}</span><Score v={s.a_score} /><Score v={s.b_score} />
                <Delta v={s.a_score != null && s.b_score != null ? Math.round((s.b_score - s.a_score) * 10) / 10 : null} />
              </div>
            ))}
          </div>
          <div className="min-w-0">
            <p className="m-0 mb-1 text-[10.5px] font-semibold uppercase tracking-[.07em] text-[#64748B]">{nfmt(q.data.differ_total)} rules differ</p>
            <ul className="m-0 max-h-[260px] list-none overflow-y-auto p-0">
              {(q.data.differ as any[]).map((r) => (
                <li key={r.plugin_id} className="grid grid-cols-[70px_1fr_160px] items-center gap-2 border-b border-[#EEF1F5] py-1 text-[11.5px]">
                  <Pill tone={sevTone(r.severity)} /><span className="truncate" data-tip={`${r.rule_id}: ${r.title}`}>{r.title}</span>
                  <span className="text-right">{STATUS[r.a_status]?.label ?? 'no result'} → <b style={{ color: STATUS[r.b_status]?.ink }}>{STATUS[r.b_status]?.label ?? 'no result'}</b></span>
                </li>
              ))}
            </ul>
          </div>
        </div>
      )}
    </div>
  );
}

export function ScanRuns({ assetId }: { assetId: number }) {
  const q = useAssetCis<{ total: number; runs: Run[] }>(assetId, 'scan-runs', { limit: 100 });
  const [open, setOpen] = useState<string | null>(null);
  const runs = q.data?.runs ?? [];
  return (
    <Card title="Scan runs" busy={q.isFetching} sub="Every CIS scan of this asset. Open a run to see what it changed; compare any two runs below.">
      {q.isLoading ? <Loading rows={6} /> : !runs.length ? <Empty compact title="No scan yet" body="The first scan starts the history." /> : <>
        <RunsChart runs={runs} />
        <div className="mt-2 overflow-x-auto">
          <table className="w-full min-w-[700px] border-collapse text-[12px]" aria-label="Scan runs">
            <thead><tr className="border-b border-[#E2E5EC] text-left text-[10.5px] font-semibold uppercase tracking-[.06em] text-[#64748B]">
              {['', 'Run', 'When · took', 'Method · by', 'Rules', 'Pass · fail · error · N/A', 'Score', 'Change', 'Flips'].map((h) => <th key={h} scope="col" className="py-1.5 pr-2 font-semibold">{h}</th>)}
            </tr></thead>
            <tbody>
              {runs.map((r) => {
                const isOpen = open === r.session_key, m = METHOD[r.method];
                return (
                  <Fragment key={r.session_key}>
                    <tr className="cursor-pointer border-b border-[#EEF1F5] hover:bg-[#F6F7FB]" onClick={() => setOpen(isOpen ? null : r.session_key)}>
                      <td className="py-2 pr-1"><button type="button" aria-expanded={isOpen} aria-label={`Show what run ${r.seq} changed`} onClick={(e) => { e.stopPropagation(); setOpen(isOpen ? null : r.session_key); }}
                        className="grid h-6 w-6 cursor-pointer place-items-center rounded-full border-0 bg-transparent text-[#64748B] outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96]">{isOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}</button></td>
                      <td className="pr-2 font-semibold tabular-nums">#{r.seq}{r.is_partial && <span className="ml-1"><Pill tone={STATUS.pending} dot={false}>partial</Pill></span>}{!r.settled && <span className="ml-1"><Pill tone={STATUS.running} dot={false}>running</Pill></span>}</td>
                      <td className="pr-2">{when(r.started_at, true)}<div className="text-[11px] text-[#64748B]">{dur(r.duration_s)}</div></td>
                      <td className="pr-2"><span className="inline-flex items-center gap-1"><i className="h-[7px] w-[7px] rounded-full" style={{ background: m?.c }} />{m?.label ?? r.method}{r.mixed_method ? ' + mixed' : ''}</span>
                        <div className="text-[11px] text-[#64748B]">{r.triggered_by_name || TRIGGER[r.triggered_by ?? ''] || (r.inferred ? 'grouped by time' : '—')}{r.connection_name ? ` · ${r.connection_name}` : ''}</div></td>
                      <td className="pr-2 tabular-nums">{nfmt(r.rules_checked)}</td>
                      <td className="pr-2"><MiniStack w={100} parts={[{ k: 'passed', n: r.run_passed }, { k: 'failed', n: r.run_failed }, { k: 'error', n: r.run_error }, { k: 'skipped', n: r.run_na }]} /></td>
                      <td className="pr-2"><b className="tabular-nums" style={{ color: bandTone(r.score_after).ink }}>{pct(r.score_after)}</b></td>
                      <td className="pr-2"><Delta v={r.change} first={r.seq === 1} /></td>
                      <td className="text-[11px]"><span className="text-[#991B1B]">+{r.newly_failed} failing</span> · <span className="text-[#047857]">{r.newly_fixed} fixed</span>{r.newly_errored ? <> · <span className="text-[#64748B]">{r.newly_errored} errored</span></> : null}</td>
                    </tr>
                    {isOpen && <tr><td colSpan={9} className="py-2"><RunDiff assetId={assetId} run={r} /></td></tr>}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
        {runs.length > 1 && <Compare assetId={assetId} runs={runs} />}
      </>}
      <Source>compliance-plugins/asset/{assetId}/scan-runs · grc_cis_scan_session (score after each run, carried forward)</Source>
    </Card>
  );
}
