'use client';

/** Per-asset CIS posture: score + change since the previous run (P1), counts and scan facts (P2), section bars (P3). */
import { Card, Empty, Loading, Pill, nfmt } from '../../../../dashboard/_components/kit';
import { benchShort, METHOD, pct, sectionLabel, Source, STATUS, useAssetCis, when } from '../../../_cis/dash/lib';
import { Delta, Ring, Track } from '../../../_cis/dash/viz';

export function AssetCisPosture({ assetId }: { assetId: number }) {
  const q = useAssetCis<any>(assetId, 'posture');
  if (q.isLoading) return <Card title="CIS posture"><Loading rows={5} /></Card>;
  if (q.isError || !q.data) return <Card title="CIS posture"><Empty compact title="Could not load the CIS posture" body="Reload the page; if it persists the dashboard tables may still be building." /></Card>;
  const { posture: p, last_runs: runs, sections, errors, failed_by_sev: sev, first_scan_at } = q.data;
  if (!p || !p.scans) {
    return (
      <Card title="CIS posture" sub={p?.matched_benchmark ? `Benchmark: ${benchShort(p.matched_benchmark)} · ${nfmt(p.applicable)} applicable rules` : undefined}>
        <Empty compact title={p?.matched_benchmark ? 'Benchmark matched, never scanned' : 'No CIS benchmark matches this asset yet'}
          body={p?.matched_benchmark ? 'Run a CIS scan below. Until then the asset is unmeasured, not passing.' : 'A benchmark is matched once the OS is classified; manual rules can still be answered below.'} />
      </Card>
    );
  }
  const [last, prev] = runs as any[];
  const change = last?.score_after != null && prev?.score_after != null ? Math.round((last.score_after - prev.score_after) * 10) / 10 : null;
  const parts = [{ k: 'passed', n: p.passed }, { k: 'failed', n: p.failed }, { k: 'error', n: p.error }, { k: 'skipped', n: p.na }, { k: 'manual', n: p.manual_pending }];
  const total = parts.reduce((s, x) => s + x.n, 0) || 1;
  const m = METHOD[p.last_method];
  return (
    <Card title="CIS posture" sub={`${benchShort(p.matched_benchmark)} · ${nfmt(p.applicable)} applicable rules`}>
      <div className="mt-2 grid grid-cols-1 gap-5 md:grid-cols-[auto_1fr]">
        <div className="flex items-center gap-4">
          <Ring score={p.score} size={118} />
          <div className="flex flex-col gap-1.5 text-[11.5px] text-[#64748B]">
            <span data-tip={prev ? `Run #${prev.seq}: ${pct(prev.score_after)} → run #${last.seq}: ${pct(last.score_after)}` : 'Only one scan so far'}>
              <Delta v={change} first={!prev} unit=" pts" /> <span className="ml-1">since previous run</span></span>
            <span>Last scan <b className="text-[#0F172A]">{when(p.last_scan_at, true)}</b></span>
            {m && <span className="inline-flex items-center gap-1"><i className="h-[7px] w-[7px] rounded-full" style={{ background: m.c }} />{m.label}{last?.mixed_method ? ' + mixed' : ''}</span>}
            <span>{nfmt(p.scans)} scans since {when(first_scan_at)} · {nfmt(p.agent_scans)} agent · {nfmt(p.agentless_scans)} agentless · {nfmt(p.manual_scans)} attestation</span>
          </div>
        </div>
        <div className="min-w-0">
          <div className="flex h-[12px] overflow-hidden rounded-[4px] bg-[#EEF1F5]">
            {parts.map((x) => x.n > 0 && <i key={x.k} className="block h-full" data-tip={`${STATUS[x.k].label}: ${x.n}`} style={{ width: `${(x.n / total) * 100}%`, background: STATUS[x.k].c }} />)}
          </div>
          <div className="mt-2 grid grid-cols-3 gap-2">
            {parts.map((x) => (
              <div key={x.k}><p className="m-0 flex items-center gap-1 text-[11px] text-[#64748B]"><i className="h-[8px] w-[8px] rounded-[2px]" style={{ background: STATUS[x.k].c }} />{STATUS[x.k].label}</p>
                <p className="m-0 text-[15px] font-semibold tabular-nums">{nfmt(x.n)}</p></div>
            ))}
            {p.never_run > 0 && <div data-tip="Applicable rules this asset has no result for yet"><p className="m-0 text-[11px] text-[#64748B]">Never run</p><p className="m-0 text-[15px] font-semibold tabular-nums">{nfmt(p.never_run)}</p></div>}
          </div>
          <div className="mt-2 flex flex-wrap gap-2">
            {sev?.critical > 0 && <Pill tone={{ label: '', c: '#B91C1C', ink: '#991B1B', bg: '#FDECEC' }}>{sev.critical} critical failing</Pill>}
            {sev?.high > 0 && <Pill tone={{ label: '', c: '#EA580C', ink: '#9A3412', bg: '#FFF1E6' }}>{sev.high} high failing</Pill>}
            {(errors as any[]).slice(0, 2).map((e) => <Pill key={e.code} tone={STATUS.error}>{e.checks} {e.checks === 1 ? 'error' : 'errors'}: {e.label}</Pill>)}
          </div>
        </div>
        <div className="min-w-0 md:col-span-2">
          <p className="m-0 mb-1 text-[10.5px] font-semibold uppercase tracking-[.07em] text-[#64748B]">By section · tick = before the latest run</p>
          {!sections.length ? <p className="m-0 text-[12px] text-[#94A3B8]">No section data.</p> : (
            <ul className="m-0 grid list-none grid-cols-1 gap-x-8 gap-y-1 p-0 sm:grid-cols-2">
              {(sections as any[]).map((s) => (
                <li key={s.section} className="grid grid-cols-[100px_1fr_36px] items-center gap-2 text-[11.5px]"
                  data-tip={`${sectionLabel(s.section)}: ${s.passed} passed · ${s.failed} failed · ${s.other} other${s.was_score != null && s.was_score !== s.score ? `\nwas ${pct(s.was_score)} before the latest run` : ''}`}>
                  <span className="truncate text-[#334155]">{sectionLabel(s.section)}</span>
                  <div className="relative"><Track v={s.score} />{s.was_score != null && s.was_score !== s.score && <i className="absolute top-[-2px] h-[12px] w-[2px] bg-[#0F172A]" style={{ left: `${s.was_score}%` }} />}</div>
                  <b className="text-right tabular-nums">{s.score == null ? '—' : Math.round(s.score)}</b>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
      <Source>compliance-plugins/asset/{assetId}/posture · grc_cis_asset_posture + grc_cis_latest_result</Source>
    </Card>
  );
}
