'use client';

/** Posture: estate score (D1), the KPI strip (D2), hardening over time (D3), coverage & trust (D4). */
import { useState } from 'react';
import { Card, Empty, Loading, Pill, T, nfmt } from '../../../dashboard/_components/kit';
import { bandTone, METHOD, Source, STATUS, useDash, pct } from './lib';
import { Delta, Ring, Seg, Spark } from './viz';

type Pt = { day: string; score: number | null; passed: number; failed: number; error: number; crit_high: number; weak: number; scanned: number; newly_failed: number; newly_fixed: number; scans: number };

export function scoreDelta(points: Pt[], back = 30) {
  const last = points[points.length - 1]?.score, then = points[points.length - 1 - back]?.score;
  return last != null && then != null ? Math.round((last - then) * 10) / 10 : null;
}

export function EstateScoreCard({ summary, trend }: { summary: any; trend?: Pt[] }) {
  const t = summary?.totals;
  if (!t) return <Card title="Estate CIS score"><Loading rows={5} /></Card>;
  const tone = bandTone(t.score);
  const pts = (trend ?? []).map((p) => p.score);
  const parts = [{ k: 'passed', n: t.passed }, { k: 'failed', n: t.failed }, { k: 'error', n: t.error }, { k: 'skipped', n: t.na }, { k: 'manual', n: t.manual_pending }];
  const total = parts.reduce((s, p) => s + p.n, 0);
  return (
    <Card title="Estate CIS score" sub="Passed ÷ (passed + failed) across every applicable rule on every scanned asset">
      {t.scanned === 0 ? <Empty title="Unmeasured, not passing" body="No asset has a CIS scan yet. Scan an asset from its Compliance tab or the estate scan." /> : <>
        <div className="mt-3 flex items-center gap-5">
          <Ring score={t.score} />
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <Pill tone={tone}>{t.score == null ? 'Unmeasured' : `${tone.label} hardening`}</Pill>
              {trend && <span data-tip="Change in the estate pass % against 30 days ago"><Delta v={scoreDelta(trend)} unit=" pts · 30 d" /></span>}
            </div>
            <div className="mt-2"><Spark values={pts} w={300} h={56} tip="Estate pass % per day (carried forward from each asset's last scan)" dirColor={false} /></div>
            <p className="m-0 mt-1 text-[11.5px] text-[#64748B]">
              <b className="text-[#047857]">{t.scored ? Math.round((t.strong / t.scored) * 100) : 0}%</b> of scored assets are Strong ({nfmt(t.strong)} of {nfmt(t.scored)})
            </p>
          </div>
        </div>
        <div className="mt-4 flex h-[12px] overflow-hidden rounded-[4px] bg-[#EEF1F5]">
          {parts.map((p) => p.n > 0 && <i key={p.k} className="block h-full motion-safe:transition-[width] motion-safe:duration-[900ms]" data-tip={`${STATUS[p.k].label}: ${p.n.toLocaleString()} checks`} style={{ width: `${(p.n / total) * 100}%`, background: STATUS[p.k].c }} />)}
        </div>
        <div className="mt-2 grid grid-cols-5 gap-2">
          {parts.map((p) => (
            <div key={p.k} className="min-w-0">
              <p className="m-0 flex items-center gap-1 text-[11px] text-[#64748B]"><i className="inline-block h-[8px] w-[8px] rounded-[2px]" style={{ background: STATUS[p.k].c }} />{STATUS[p.k].label}</p>
              <p className="m-0 text-[14px] font-semibold tabular-nums text-[#0F172A]">{nfmt(p.n)}</p>
            </div>
          ))}
        </div>
      </>}
      <Source>cis-dashboard/summary · grc_cis_asset_posture · trend ← grc_cis_scan_session</Source>
    </Card>
  );
}

function Kpi({ label, value, sub, series, color, tip }: { label: string; value: React.ReactNode; sub?: React.ReactNode; series?: (number | null)[]; color?: string; tip: string }) {
  return (
    <div className="min-w-0 rounded-[12px] border border-[#EEF1F5] p-3" data-tip={tip} tabIndex={0}>
      <div className="flex items-start justify-between gap-2">
        <p className="m-0 text-[11.5px] font-medium text-[#64748B]">{label}</p>
        {series && <Spark values={series} w={64} h={22} color={color} dirColor={false} />}
      </div>
      <p className="m-0 mt-1 text-[22px] font-semibold leading-tight tabular-nums text-[#0F172A]">{value}</p>
      {sub && <p className="m-0 mt-0.5 text-[11px] text-[#64748B]">{sub}</p>}
    </div>
  );
}

export function KpiCard({ summary, trend }: { summary: any; trend?: Pt[] }) {
  const t = summary?.totals, d = summary?.drift;
  if (!t) return <Card title="Where the estate stands"><Loading rows={6} /></Card>;
  const last30 = (trend ?? []).slice(-30);
  const s = (k: keyof Pt) => last30.map((p) => p[k] as number);
  const stale = t.age_90 + t.age_old;
  return (
    <Card title="Where the estate stands" sub="Each figure counts over the filtered estate; the lines show the last 30 days">
      <div className="mt-3 grid flex-1 grid-cols-3 gap-2.5">
        <Kpi label="Assets scanned" value={<>{nfmt(t.scanned)}<span className="text-[13px] font-normal text-[#94A3B8]"> / {nfmt(t.assets)}</span></>}
          sub={`${pct(t.assets ? (t.scanned / t.assets) * 100 : 0)} coverage · ${nfmt(t.assets - t.scanned)} unmeasured`} series={s('scanned')} tip="Assets with at least one CIS scan" />
        <Kpi label="Failing checks" value={nfmt(t.failed)} series={s('failed')} color={T.danger}
          sub={<><span className="text-[#991B1B]">{nfmt(d?.failed_critical)} critical</span> · <span className="text-[#9A3412]">{nfmt(d?.failed_high)} high</span></>} tip="Latest result failed, applicable rules only" />
        <Kpi label="Weak assets (< 55%)" value={nfmt(t.weak)} series={s('weak')} color={T.danger}
          sub={`${nfmt(t.weak_critical)} of them critical / high tier`} tip="Assets whose pass % is below 55" />
        <Kpi label="Newly failing · 7 days" value={<span className="text-[#991B1B]">{nfmt(d?.newly_failing)}</span>} series={s('newly_failed')} color={T.danger}
          sub={`on ${nfmt(d?.newly_failing_hosts)} hosts · ${nfmt(d?.newly_fixed)} checks fixed`} tip="Checks that went passed → failed in the last 7 days" />
        <Kpi label="Stale scans (> 30 days)" value={nfmt(stale)} sub={`${nfmt(t.age_old)} not scanned for 90+ days`} tip="Scanned assets whose newest scan is older than 30 days" />
        <Kpi label="Errored checks" value={nfmt(t.error)} series={s('error')} color={T.muted}
          sub={summary?.top_error ? `${t.error ? Math.round((summary.top_error.n / t.error) * 100) : 0}% from: ${summary.top_error.label}` : 'no errors'} tip="Checks that returned no verdict (coverage, not failures)" />
      </div>
      <Source>cis-dashboard/summary · drift ← grc_cis_latest_result.status_changed_at</Source>
    </Card>
  );
}

export function TrendCard({ params }: { params: Record<string, string> }) {
  const [days, setDays] = useState<'30' | '90' | '365'>('90');
  const q = useDash<{ points: Pt[] }>('trend', { ...params, days });
  const pts = q.data?.points ?? [];
  const W = 760, H = 250, top = 18, lineH = 150, barTop = 190, barH = 46, left = 34;
  const scores = pts.map((p) => p.score).filter((x): x is number => x != null);
  const lo = scores.length ? Math.max(0, Math.floor(Math.min(...scores) - 4)) : 0, hi = scores.length ? Math.min(100, Math.ceil(Math.max(...scores) + 4)) : 100;
  const x = (i: number) => left + (i / Math.max(pts.length - 1, 1)) * (W - left - 8);
  const y = (v: number) => top + lineH - ((v - lo) / (hi - lo || 1)) * lineH;
  const maxBar = Math.max(1, ...pts.map((p) => p.crit_high));
  const line = pts.map((p, i) => (p.score == null ? null : `${x(i)},${y(p.score)}`)).filter(Boolean).join(' ');
  const jumps = pts.map((p, i) => ({ i, n: i ? p.scanned - pts[i - 1].scanned : 0 })).filter((j) => j.i > 0 && j.n >= Math.max(2, (pts[j.i - 1]?.scanned || 0) * 0.05))
    .reduce<{ i: number; n: number; label: boolean }[]>((acc, j) => [...acc, { ...j, label: !acc.some((k) => k.label && Math.abs(x(k.i) - x(j.i)) < 110) }], []);
  return (
    <Card title="Hardening over time" busy={q.isFetching}
      sub="Line: estate pass %. Bars: failing critical + high checks. Coverage jumps are marked, so newly scanned assets are not read as lost posture."
      aside={<Seg label="Period" value={days} onChange={setDays} options={[{ k: '30', label: '30 d' }, { k: '90', label: '90 d' }, { k: '365', label: '1 y' }]} />}>
      {q.isLoading ? <Loading rows={6} /> : !scores.length ? <Empty title="No scan history in this period" body="The trend starts with the first settled scan." /> : (
        <svg viewBox={`0 0 ${W} ${H}`} width="100%" className="mt-2" role="img" aria-label="Estate pass % per day">
          {[lo, (lo + hi) / 2, hi].map((v) => <g key={v}><line x1={left} x2={W - 8} y1={y(v)} y2={y(v)} stroke={T.track} /><text x={0} y={y(v) + 4} fontSize={10} fill={T.faint}>{Math.round(v)}%</text></g>)}
          {jumps.map((j) => <g key={j.i}><line x1={x(j.i)} x2={x(j.i)} y1={top} y2={barTop + barH} stroke={T.faint} strokeDasharray="3 3" />
            {j.label && <text x={x(j.i) + 4} y={top + 8} fontSize={10} fill={T.muted}>+{j.n} hosts scanned</text>}
            <rect x={x(j.i) - 4} y={top} width={8} height={barTop + barH - top} fill="transparent" data-tip={`${pts[j.i].day}: ${j.n} more hosts scanned (coverage, not posture)`} /></g>)}
          {pts.map((p, i) => <rect key={p.day} x={x(i) - 2} y={barTop + barH - (p.crit_high / maxBar) * barH} width={Math.max(2, (W - left) / pts.length - 2)} height={(p.crit_high / maxBar) * barH} fill="#FCA5A5" opacity={0.7} />)}
          <polyline points={line} fill="none" stroke={T.base} strokeWidth={2} strokeLinejoin="round" />
          {pts.map((p, i) => p.score != null && <rect key={`h${p.day}`} x={x(i) - (W - left) / pts.length / 2} y={top} width={(W - left) / pts.length} height={barTop + barH - top} fill="transparent" tabIndex={-1}
            data-tip={`${p.day}\nPass ${pct(p.score)} · ${p.scanned} assets scanned\n${p.crit_high.toLocaleString()} critical + high failing\n${p.newly_failed} newly failing · ${p.newly_fixed} fixed · ${p.scans} scans`} />)}
          {(() => { const i = pts.length - 1, p = pts[i]; return p?.score != null ? <g><circle cx={x(i)} cy={y(p.score)} r={4} fill={T.base} /><text x={x(i) - 4} y={y(p.score) - 8} fontSize={11} fontWeight={700} textAnchor="end" fill={T.text}>{pct(p.score)}</text></g> : null; })()}
          <text x={left} y={H - 2} fontSize={10} fill={T.faint}>{pts[0]?.day}</text>
          <text x={W - 8} y={H - 2} fontSize={10} fill={T.faint} textAnchor="end">{pts[pts.length - 1]?.day}</text>
          <text x={left} y={barTop - 4} fontSize={10} fill={T.faint}>failing critical + high (max {maxBar.toLocaleString()})</text>
        </svg>
      )}
      <Source>cis-dashboard/trend · each asset's last settled scan per day, carried forward (grc_cis_scan_session)</Source>
    </Card>
  );
}

export function CoverageCard({ summary }: { summary: any }) {
  const t = summary?.totals;
  if (!t) return <Card title="Coverage & trust"><Loading rows={6} /></Card>;
  const cov = [
    { k: 'Scanned', n: t.scanned, c: T.base, tip: 'At least one CIS scan' },
    { k: 'Benchmark matched, awaiting scan', n: t.awaiting, c: '#F59E0B', tip: 'A benchmark applies, never scanned' },
    { k: 'No benchmark for this OS', n: t.no_benchmark, c: '#CBD5E1', tip: 'No CIS benchmark is mapped to this OS' },
  ];
  const age = [{ k: '< 7 d', n: t.age_7, c: '#047857' }, { k: '7–30 d', n: t.age_30, c: '#10B981' }, { k: '30–90 d', n: t.age_90, c: '#F59E0B' }, { k: '> 90 d', n: t.age_old, c: '#B91C1C' }];
  const bar = (rows: { k: string; n: number; c: string; tip?: string }[]) => {
    const total = rows.reduce((s, r) => s + r.n, 0) || 1;
    return <div className="flex h-[12px] overflow-hidden rounded-[4px] bg-[#EEF1F5]">{rows.map((r) => r.n > 0 && <i key={r.k} className="block h-full" data-tip={`${r.k}: ${r.n.toLocaleString()}`} style={{ width: `${(r.n / total) * 100}%`, background: r.c }} />)}</div>;
  };
  return (
    <Card title="Coverage & trust" sub="Compliance can only be claimed for what was checked">
      <div className="mt-3">{bar(cov)}</div>
      <ul className="m-0 mt-2 list-none p-0">
        {cov.map((r) => <li key={r.k} className="flex items-center gap-2 py-[5px] text-[12px]" data-tip={r.tip}>
          <i className="h-[8px] w-[8px] rounded-[2px]" style={{ background: r.c }} /><span className="flex-1 text-[#334155]">{r.k}</span>
          <b className="tabular-nums">{nfmt(r.n)}</b><span className="w-[44px] text-right tabular-nums text-[#94A3B8]">{pct(t.assets ? (r.n / t.assets) * 100 : 0)}</span></li>)}
      </ul>
      {t.errors_only > 0 && <p className="m-0 text-[11px] text-[#B45309]">{nfmt(t.errors_only)} scanned assets have errors only (no verdict yet)</p>}
      <p className="m-0 mt-3 text-[10.5px] font-semibold uppercase tracking-[.07em] text-[#64748B]">Last scan method · scanned assets</p>
      <div className="mt-1.5 grid grid-cols-3 gap-2">
        {(['agent', 'agentless', 'manual'] as const).map((m) => (
          <div key={m} className="rounded-[10px] border border-[#EEF1F5] px-2.5 py-2" data-tip={`Assets whose newest scan ran by ${METHOD[m].label.toLowerCase()}`}>
            <p className="m-0 flex items-center gap-1 text-[11px] text-[#64748B]"><i className="h-[7px] w-[7px] rounded-full" style={{ background: METHOD[m].c }} />{METHOD[m].label}</p>
            <p className="m-0 text-[16px] font-semibold tabular-nums">{nfmt(t[`m_${m}`])}</p>
          </div>
        ))}
      </div>
      <p className="m-0 mt-3 text-[10.5px] font-semibold uppercase tracking-[.07em] text-[#64748B]">Scan age</p>
      <div className="mt-1.5">{bar(age)}</div>
      <div className="mt-1 flex justify-between text-[10.5px] text-[#64748B]">{age.map((a) => <span key={a.k}>{a.k} <b className="tabular-nums text-[#0F172A]">{nfmt(a.n)}</b></span>)}</div>
      {t.not_refreshed > 0 && <p className="m-0 mt-2 text-[11px] text-[#B45309]" data-tip="Posture rows are built by the backfill / nightly refresh">Partial: {nfmt(t.not_refreshed)} assets not yet indexed ({pct(((t.assets - t.not_refreshed) / t.assets) * 100)} done)</p>}
      <Source>cis-dashboard/summary · grc_cis_asset_posture (last_scan_at, last_method)</Source>
    </Card>
  );
}

