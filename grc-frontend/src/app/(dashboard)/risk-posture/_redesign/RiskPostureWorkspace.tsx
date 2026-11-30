'use client';

/**
 * Assets Risk Posture — C-level executive dashboard (redesign).
 *
 * Answers, in order: how exposed are we (mean asset risk + band), where does the
 * risk concentrate (bands, concentration list, risk-vs-criticality heat), which
 * dimensions drive it (contribution decomposition), external vs internal, how
 * complete is the picture (measurement coverage), and what to fix first.
 *
 * Every number is read live from ONE endpoint (/risk-posture/dashboard) and every
 * aggregate below is computed client-side from that payload — nothing is sampled,
 * trended or faked. A dimension with no evidence drops out of the score (backend),
 * so coverage is reported honestly and unscored assets are never shown as 0.
 *
 * Built on the Performance dashboard's primitives (../../dashboard/_components) so
 * the two exec views share one visual system: product tokens (#005B96, Poppins,
 * white cards on a grey canvas), the AA-validated band palette, equal-height
 * flex-fill cards, and the zoom:0.8 density lever. Layout is a STRICT 2-per-row
 * grid under one thin hero strip; the shell <main> owns the page scroll.
 */
import { useMemo, useState, useEffect, type ReactNode } from 'react';
import { useRouter } from 'next/navigation';
import Link from 'next/link';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { RefreshCw, SlidersHorizontal, Activity, ShieldAlert, Target, Layers } from 'lucide-react';
import { riskPostureApi } from '@/lib/api';
import WeightsPanel from '../_weights-panel';
import TelemetryCard from '../_telemetry/TelemetryCard';
import { NotApplied } from '@/components/interactive/NotApplied';
import { usePermissions } from '@/hooks/usePermissions';
import { useToast } from '@/components/ui/ToastProvider';
import {
  T, FONT, CARD_SHADOW, Card, Eyebrow, Pill, Empty, Loading,
  BAND, BAND_ORDER, toBand, nfmt, alpha, type Band,
} from '../../dashboard/_components/kit';
import { Gauge, BarList, type BarRow } from '../../dashboard/_components/charts';
import {
  Drill, FilterChips, HeatGrid, LegendRows, SmartSearch, StackBar, TileMenu, merge, registerUrl, usePageFilters, useUrlSmartSearch,
  type Datum, type Filters,
} from '@/components/interactive';
import { Mark } from '@/lib/interactive/mark';
import { applyRiskFilters, riskCrit, withDepartments, type RiskRow } from '@/lib/interactive/entities/riskAssets';
import { loadAssets } from '@/lib/interactive/assetBasis';
import { getEntity } from '@/lib/interactive/entities';

const MUTED = '#64748B', FAINT = '#94A3B8', INK = '#0F172A';

/* Real backend dashboard shape (risk_posture/service.py::compute_tenant_posture). */
type AssetRow = RiskRow & {
  mode?: string | null; internet_facing?: boolean | null; is_internet_facing?: boolean | null; origin_source?: string | null; last_seen_source?: string | null;
  cde_environment?: boolean | null; total_vulns?: number | null; cia_known?: boolean; total_risks?: number | null;
};
type Dashboard = {
  assets: AssetRow[];
  sweep_hosts?: AssetRow[];
  summary: { asset_count: number; scored_count: number; avg_score: number | null; by_band: Record<string, number>; highest_score: number | null; highest_name?: string | null };
  weights: Record<string, number>;
};

/* Friendly dimension labels — mirrors the backend's internal + outside-in dimension keys. */
const DIM: Record<string, string> = {
  vuln: 'Vulnerabilities', cis: 'CIS hardening gap', cia: 'Business-impact value', ctrl: 'Control gap', risk: 'Linked risks',
  hygiene: 'Exposure hygiene', exploitability: 'Exploitability', exposure: 'Internet exposure', business: 'Business impact', subdomains: 'Subdomain exposure',
};
const isExternal = (a: AssetRow) => !!a.is_external;  // the backend's own classification (asset_rollup.is_external)
const titleCase = (s?: string | null) => (s || '').replace(/[_-]/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());
const bandKey = (a: AssetRow): Band => toBand(a.band?.label, a.score);

/** Top driver for one asset = the dimension contributing the most points to its score. */
function topDriver(a: AssetRow): string {
  const entries = Object.entries(a.contributions || {}) as [string, number][];
  if (!entries.length) return 'No dominant driver yet';
  const [k, v] = entries.reduce((m, e) => (e[1] > m[1] ? e : m), ['', -1] as [string, number]);
  if (v <= 0) return 'No dominant driver';
  const ev = k === 'vuln' ? `${a.active_vulns ?? 0} active vuln${a.active_vulns === 1 ? '' : 's'}`
    : k === 'cis' ? (a.cis_pass_rate != null ? `CIS ${a.cis_pass_rate}% pass` : 'CIS fails')
    : k === 'ctrl' ? `${a.control_coverage_pct ?? 0}% controls covered`
    : k === 'risk' ? `${a.active_risks ?? 0} active risk${a.active_risks === 1 ? '' : 's'}`
    : a.criticality ? `criticality ${a.criticality.toLowerCase()}` : '';
  return (DIM[k] || titleCase(k)) + (ev ? ` · ${ev}` : '');
}

/** Avg contribution points per dimension across a set of assets (only where the dimension is measured). */
function driverRows(list: AssetRow[], dims: string[]): BarRow[] {
  return dims.map((k) => {
    const known = list.filter((a) => (a.known_dimensions ?? []).includes(k));
    const avg = known.length ? known.reduce((s, a) => s + (a.contributions?.[k] ?? 0), 0) / known.length : null;
    return { key: k, label: DIM[k] ?? titleCase(k), n: avg, value: avg == null ? undefined : avg.toFixed(1), title: `${known.length} of ${list.length} assets measured` };
  }).filter((r) => (r.n ?? 0) > 0).sort((a, b) => (b.n ?? -1) - (a.n ?? -1));
}

const Insight = ({ children }: { children: ReactNode }) => (
  <p className="m-0 mb-3 text-[12px] leading-[1.55] text-[#334155]">{children}</p>
);
const BandWord = ({ k }: { k: Band }) => <b className="font-semibold" style={{ color: BAND[k].ink }}>{BAND[k].label.toLowerCase()}</b>;
const Hl = ({ children }: { children: ReactNode }) => <b className="font-semibold text-[#0F172A]">{children}</b>;

/** A number in running text that drills (click), cross-filters (Ctrl+click), peeks (hover) and has a menu (right-click). */
function N({ f, v, label }: { f: Filters; v: number; label: string }) {
  return <Drill entity="riskAssets" filters={f} count={v} label={label} variant="text" as="span" className="font-semibold text-[#0F172A]">{nfmt(v)}</Drill>;
}

export default function RiskPostureWorkspace() {
  const router = useRouter();
  const qc = useQueryClient();
  const { hasPermission } = usePermissions();
  const toast = useToast();
  // Page cross-filter (?pf.*, Ctrl+click on any mark) and the ranked list's own filters (?f.*, "Open in register").
  const pf = usePageFilters();
  const [search, setSearch] = useUrlSmartSearch('f');
  // ?weights=1 (a weight shown elsewhere, e.g. an asset's telemetry row) opens the weights panel
  const [weightsOpen, setWeightsOpen] = useState(false);
  useEffect(() => { if (new URLSearchParams(window.location.search).get('weights') === '1') setWeightsOpen(true); }, []);
  // Auto-refresh cadence in minutes (0 = Off). Default 5; remembered per viewer.
  // Loaded in an effect (not the initializer) to avoid an SSR hydration mismatch.
  const [refreshMin, setRefreshMin] = useState<number>(5);
  useEffect(() => {
    try { const v = Number(localStorage.getItem('rp.refreshMin')); if (Number.isFinite(v) && v >= 0 && v <= 10) setRefreshMin(v); } catch {}
  }, []);
  const setRefresh = (m: number) => { setRefreshMin(m); try { localStorage.setItem('rp.refreshMin', String(m)); } catch {} };

  const q = useQuery<Dashboard>({ queryKey: ['risk-posture.dashboard'], queryFn: async () => (await riskPostureApi.dashboard()).data, refetchInterval: refreshMin ? refreshMin * 60000 : false });

  // the department of each scored host comes from its inventory record (same join as the riskAssets drawer),
  // so a department picked in a drill-down filters this page and travels to the Inventory register
  const inv = useQuery({ queryKey: ['idash', 'risk-departments'], queryFn: () => loadAssets(), staleTime: 60_000 });
  const allAssets = useMemo(() => withDepartments(q.data?.assets ?? [], inv.data ?? []), [q.data, inv.data]);
  // Everything below is computed from the hosts the page cross-filter leaves; a COUNT is always
  // n(datum) = hosts for (page filters overridden by that mark's own datum) = exactly what its drill opens.
  const assets = useMemo(() => (pf.active ? applyRiskFilters(allAssets, pf.filters) as AssetRow[] : allAssets), [allAssets, pf.active, pf.filters]);
  const n = (datum: Filters) => applyRiskFilters(allAssets, merge(pf.filters, datum)).length;
  /** Headline numbers count managed assets: one external registrable domain = one asset (rollup=1). */
  const R: Filters = { rollup: '1' };
  const rolled = useMemo(() => applyRiskFilters(allAssets, merge(pf.filters, { rollup: '1' })), [allAssets, pf.filters]);
  const summary = q.data?.summary;
  const sweep = q.data?.sweep_hosts ?? [];
  const weights = q.data?.weights ?? {};

  const D = useMemo(() => {
    const scored = assets.filter((a) => a.score != null);
    const ext = assets.filter(isExternal);
    const int = assets.filter((a) => !isExternal(a));
    const avg = (rows: AssetRow[]) => { const s = rows.filter((a) => a.score != null); return s.length ? Math.round(s.reduce((t, a) => t + (a.score || 0), 0) / s.length) : null; };
    // External assets roll up by registrable (apex) domain — ONE domain = one asset that takes the
    // WEAKEST (highest-risk) score among its names (the backend's unit rule, mirrored in riskAssets).
    const mean = (rows: RiskRow[]) => { const s = rows.filter((a) => a.score != null); return s.length ? Math.round(s.reduce((t, a) => t + (a.score || 0), 0) / s.length) : null; };
    const extAvgRolled = mean(rolled.filter((a) => a.is_external));

    // Driver decomposition — avg points per dimension, split by model (outside-in vs tunable-weight).
    const extDims = Array.from(new Set(ext.flatMap((a) => a.known_dimensions ?? [])));
    const intDims = Object.keys(weights).length ? Object.keys(weights) : Array.from(new Set(int.flatMap((a) => a.known_dimensions ?? [])));
    const intDrivers = driverRows(int, intDims);
    const extDrivers = driverRows(ext, extDims);

    // Measurement coverage — the two scan-driven dimensions are the real blind spots
    // (cia/ctrl/risk are policy-counted on every asset by the backend).
    const cisN = int.filter((a) => (a.known_dimensions ?? []).includes('cis')).length;
    const vulnN = assets.filter((a) => (a.known_dimensions ?? []).includes('vuln')).length;
    const extScored = ext.filter((a) => a.score != null).length;
    const avgDQ = scored.length ? Math.round(scored.reduce((s, a) => s + (a.data_quality || 0), 0) / scored.length) : null;

    // Exposure gaps.
    const openVulns = assets.reduce((s, a) => s + (a.active_vulns || 0), 0);
    const unscored = allAssets.filter((a) => a.score == null).length;

    // Risk × business-criticality heat.
    const CRIT: { key: string; label: string }[] = [
      { key: 'critical', label: 'Critical' }, { key: 'high', label: 'High' }, { key: 'medium', label: 'Medium' }, { key: 'low', label: 'Low' }, { key: 'na', label: 'Not assessed' },
    ];
    const cols: Band[] = [...BAND_ORDER, ...(unscored ? (['unknown'] as Band[]) : [])];
    const critRows = CRIT.filter((c) => allAssets.some((a) => riskCrit(a) === c.key));
    const dangerCount = scored.filter((a) => ['critical', 'high'].includes(riskCrit(a)) && ['severe', 'elevated'].includes(bandKey(a))).length;

    // Act-first worklist = severe + elevated, worst first.
    const actFirst = (applyRiskFilters(allAssets, merge(pf.filters, { band: 'severe,elevated', scored: '1' })) as AssetRow[]).sort((a, b) => (b.score || 0) - (a.score || 0));

    return {
      scored, ext, int, extAvg: extAvgRolled, intAvg: avg(int),
      intDrivers, extDrivers, topIntDriver: intDrivers[0] ?? null,
      cisN, vulnN, extScored, avgDQ,
      openVulns, unscored,
      CRIT: critRows, cols, dangerCount, actFirst,
    };
  }, [assets, allAssets, rolled, weights, pf.filters]);

  const total = n(R);
  // `total` is the rolled MANAGED-asset count (apex domain = one asset, same basis
  // as the register); `hosts` is the flat host count the drill-down lists show. They
  // differ when external domains fold subdomains in, so label the host figure to
  // keep "6 assets" and a 12-host list from reading like a contradiction.
  const hosts = n({});
  const hostNote = hosts !== total ? ` (${nfmt(hosts)} hosts)` : '';

  // Risk Posture scores managed inventory hosts = the register's default basis; side / criticality mean the same there.
  const inventoryHref = registerUrl('/assets', {
    ...(pf.filters.side ? { side: pf.filters.side } : {}),
    ...(pf.filters.criticality ? { criticality: pf.filters.criticality.replace(/na/g, 'none') } : {}),
    ...(pf.filters.band ? { band: pf.filters.band } : {}),
    ...(pf.filters.department ? { department: pf.filters.department } : {}),
  }, {}, { tab: 'inventory' });
  const vulnIds = assets.filter((a) => (a.active_vulns ?? 0) > 0).map((a) => a.id);
  const vulnIdsRisk = vulnIds.join(',');   // Ctrl+click on a findings figure filters the page to these hosts

  // A FINDINGS number: counted by the findings entity itself (distinct findings, the register's basis), so the pill
  // equals the drawer it opens. Summing each host's own count would count a finding shared by two hosts twice.
  const findingsQ = useQuery({
    queryKey: ['risk-posture.open-findings', vulnIds.join(',')], enabled: vulnIds.length > 0,
    queryFn: async () => (await getEntity('findings')!.fetch({ asset: vulnIds.join(',') }, { skip: 0, limit: 1 })).total,
  });
  const openFindings = vulnIds.length ? findingsQ.data : 0;

  const recalc = () => {
    qc.invalidateQueries({ queryKey: ['risk-posture.dashboard'] });
    toast.toast({ title: 'Recalculating', message: `Re-scoring ${total} assets from live signals.`, type: 'info' });
  };
  const tuneWeights = () => {
    if (!hasPermission('compliance:scan:execute')) {
      toast.toast({ title: 'Permission required', message: 'Only an administrator or scan operator can change risk weights.', type: 'warning' });
      return;
    }
    setWeightsOpen(true);
  };

  if (q.isLoading) return (
    <Shell weightsOpen={weightsOpen} setWeightsOpen={setWeightsOpen}>
      <section className={`rounded-[14px] border border-[#E2E5EC] bg-white p-6 ${CARD_SHADOW}`}>
        <Loading rows={5} note="Scoring every asset live from scan, hardening and business-impact signals — this takes a few seconds." />
      </section>
    </Shell>
  );
  if (q.isError || !q.data || !summary) return (
    <Shell weightsOpen={weightsOpen} setWeightsOpen={setWeightsOpen}>
      <section className={`rounded-[14px] border border-[#E2E5EC] bg-white p-4 ${CARD_SHADOW}`}>
        <Empty icon={<ShieldAlert size={16} />} title="Risk posture didn't load" body="The scoring service didn't respond. Try again in a moment." />
      </section>
    </Shell>
  );

  const rolledScored = rolled.filter((a) => a.score != null);
  const avg = rolledScored.length ? Math.round((rolledScored.reduce((t, a) => t + (a.score || 0), 0) / rolledScored.length) * 10) / 10 : null;
  const scoredCount = n({ ...R, scored: '1' });
  const extCount = n({ ...R, side: 'external' }), intCount = n({ ...R, side: 'internal' });
  const avgBand: Band = toBand(null, avg);
  const bandN = (k: string) => n({ ...R, band: k });
  const severe = bandN('severe'), elevated = bandN('elevated');
  const bandParts: Datum[] = [...BAND_ORDER, ...(bandN('unknown') ? (['unknown'] as Band[]) : [])].map((k) => ({
    key: k, label: k === 'unknown' ? 'Unscored' : BAND[k].label, n: bandN(k), c: BAND[k].c, hint: BAND[k].desc, filters: { ...R, band: k },
  }));
  const highest = assets.filter((a) => a.score != null)[0];   // rows arrive sorted by score, highest first
  const weightRows: BarRow[] = Object.entries(weights).map(([k, w]) => ({ key: k, label: DIM[k] ?? titleCase(k), n: Math.round(w * 100), value: `${Math.round(w * 100)}%` }))
    .sort((a, b) => (b.n ?? 0) - (a.n ?? 0));

  // Risk concentration = the page's register: the ranked host list under the page filters AND its own ?f.* filters.
  const concentration = applyRiskFilters(allAssets, merge(pf.filters, search.filters), search.q, search.matchOn) as AssetRow[];
  return (
    <Shell weightsOpen={weightsOpen} setWeightsOpen={setWeightsOpen}>
      {/* ── Hero strip — the only full-width element ── */}
      <section className={`flex flex-wrap items-center gap-x-6 gap-y-3 rounded-[14px] border border-[#E2E5EC] bg-white px-4 py-3 ${CARD_SHADOW}`} style={{ borderLeft: `3px solid ${T.base}` }}>
        <div className="min-w-0 flex-1 basis-[320px]">
          <Eyebrow>Executive summary</Eyebrow>
          <p className="m-0 mt-0.5 text-[13.5px] leading-[1.5]">
            {avg == null ? (
              <>No asset has a risk score yet — connect telemetry or run a scan to measure posture across <N f={R} v={total} label="All managed assets" /> assets{hostNote}.</>
            ) : (
              <>Mean asset risk is <Drill entity="riskAssets" filters={{ ...R, scored: '1' }} label="Scored assets behind the mean risk" title="Scored assets, highest risk first" variant="text" as="span" className="font-semibold text-[#0F172A]">{avg}</Drill>/100 (<BandWord k={avgBand} />) across <N f={R} v={total} label="All managed assets" /> assets{hostNote} — <N f={{ ...R, band: 'severe' }} v={severe} label="Severe assets" /> severe, <N f={{ ...R, band: 'elevated' }} v={elevated} label="Elevated assets" /> elevated.
                {' '}External <N f={{ ...R, side: 'external' }} v={extCount} label="External assets" /> avg <Drill entity="riskAssets" filters={{ ...R, side: 'external', scored: '1' }} label="External scored assets behind this average" variant="text" as="span" className="font-semibold text-[#0F172A]">{D.extAvg ?? '—'}</Drill> · internal <N f={{ ...R, side: 'internal' }} v={intCount} label="Internal assets" /> avg <Drill entity="riskAssets" filters={{ ...R, side: 'internal', scored: '1' }} label="Internal scored assets behind this average" variant="text" as="span" className="font-semibold text-[#0F172A]">{D.intAvg ?? '—'}</Drill>.
                {sweep.length > 0 && <>{' '}<Drill entity="assets" scope="none" filters={{ id: sweep.map((a) => a.id).join(',') }} count={sweep.length} label="Sweep-only hosts (scored, outside this roll-up)" variant="text" as="span" className="font-semibold text-[#0F172A]">{nfmt(sweep.length)}</Drill> sweep-only {sweep.length === 1 ? 'host is' : 'hosts are'} scored on {sweep.length === 1 ? 'its' : 'their'} own page ({sweep.map((a) => `${a.name} ${a.score ?? '—'}`).join(', ')}) but not counted here: never logged into, so not managed inventory.</>}</>
            )}
          </p>
        </div>
        <div className="flex items-center gap-3 text-[11.5px] text-[#64748B]">
          <span>Scored <N f={{ ...R, scored: '1' }} v={scoredCount} label="Scored assets" /> of <N f={R} v={total} label="All managed assets" /> · live</span>
          {/* cross-page: the same hosts in the Inventory register, the page filters carried as ?f.* (a filter the register cannot apply shows there as "not applied") */}
          <Link href={inventoryHref} data-cross-page="inventory" className="font-semibold text-[#005B96] hover:text-[#014A81]" title="Open these hosts in the IT Asset Inventory register, with the page filters">Open in Inventory →</Link>
          <label className="inline-flex h-8 items-center gap-1.5 rounded-[9px] border border-[#E2E5EC] bg-white pl-2.5 pr-1.5 text-[12px] font-semibold text-[#334155]" title="How often the dashboard recalculates risk on its own">
            <RefreshCw size={12} aria-hidden className={q.isFetching ? 'animate-spin' : ''} style={{ color: T.base }} />
            <span className="text-[#64748B]">Auto-refresh</span>
            <select value={refreshMin} onChange={(e) => setRefresh(Number(e.target.value))} aria-label="Auto-refresh interval"
              className="cursor-pointer border-0 bg-transparent pr-1 text-[12px] font-semibold text-[#0F172A] outline-none">
              <option value={0}>Off</option>
              {[1, 2, 3, 4, 5, 6, 7, 8, 9, 10].map((m) => <option key={m} value={m}>{m} min</option>)}
            </select>
          </label>
          <button type="button" onClick={tuneWeights}
            className="inline-flex h-8 items-center gap-1.5 rounded-[9px] border border-[#E2E5EC] bg-white px-3 text-[12px] font-semibold text-[#334155] hover:bg-[#F6F7FB]">
            <SlidersHorizontal size={13} aria-hidden style={{ color: T.base }} />Tune weights
          </button>
          <button type="button" onClick={recalc} disabled={q.isFetching}
            className="inline-flex h-8 items-center gap-1.5 rounded-[9px] border border-[#005B96] bg-[#005B96] px-3 text-[12px] font-semibold text-white hover:bg-[#014A81] disabled:opacity-70">
            <RefreshCw size={13} aria-hidden className={q.isFetching ? 'animate-spin' : ''} />{q.isFetching ? 'Recalculating' : 'Recalculate'}
          </button>
        </div>
      </section>

      {/* ── 2-per-row grid ── every row stretches to equal heights; each card body flex-fills ── */}
      <div><FilterChips entity="riskAssets" label="Page filtered by" floating />
      <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">

        {/* Row 1A — Mean asset risk gauge */}
        <Card title="Mean asset risk" sub="Average across the estate · 0–100, higher is worse" menu={<TileMenu entity="riskAssets" filters={{ ...R, scored: '1' }} title="Scored assets" />}>
          {avg == null || !scoredCount ? (
            <Empty icon={<Activity size={16} />} title="No asset scored yet" body="Scores appear once assets carry scan, hardening or business-impact data." />
          ) : (
            <div className="flex flex-1 flex-col items-center justify-center">
              <div className="relative max-w-full">
                <Gauge value={avg} color={BAND[avgBand].c} label={`Mean asset risk ${avg} of 100, band ${BAND[avgBand].label}`} width={236} />
                <div className="pointer-events-none absolute inset-x-0 bottom-[26px] flex flex-col items-center">
                  <span className="pointer-events-auto text-[34px] font-semibold leading-none text-[#0F172A] tabular-nums"><Drill entity="riskAssets" filters={{ ...R, scored: '1' }} label="Scored assets behind the mean risk" title="Scored assets, highest risk first" variant="text" as="span" >{avg}</Drill></span>
                  <span className="mt-1 text-[10.5px] text-[#94A3B8]">avg risk / 100</span>
                </div>
              </div>
              <div className="mt-1 flex items-center gap-2"><Pill tone={BAND[avgBand]} /><span className="text-[12px] text-[#64748B]">{BAND[avgBand].desc}</span></div>
              <div className="mt-4 grid w-full grid-cols-2 gap-2.5">
                {([['internal', 'Internal', intCount, D.intAvg, '#2E63A8', 'agent-collected'], ['external', 'External', extCount, D.extAvg, '#6A54C9', 'outside-in']] as const).map(([k, lbl, cnt, av, col, note]) => (
                  <Drill key={k} entity="riskAssets" filters={{ ...R, side: k }} count={cnt} label={`${lbl} assets`} variant="cell" as="div"
                    className="rounded-[10px] border border-[#E7EBF0] bg-[#F8FAFC] px-3 py-2">
                    <p className="m-0 text-[10.5px] font-semibold uppercase tracking-[.05em]" style={{ color: col }}>{lbl}</p>
                    <p className="m-0 flex items-baseline gap-1.5"><b className="text-[19px] tabular-nums">{nfmt(cnt)}</b><span className="text-[11px] text-[#64748B]">avg {av ?? '—'}</span></p>
                    <p className="m-0 text-[10px] text-[#94A3B8]">{note}</p>
                  </Drill>
                ))}
              </div>
            </div>
          )}
        </Card>

        {/* Row 1B — Assets by risk band */}
        <Card title="Assets by risk band" sub="Where the estate sits on the risk scale" menu={<TileMenu entity="riskAssets" filters={R} title="Assets by risk band" />}>
          {!total ? <Empty icon={<Layers size={16} />} title="No assets in scope" /> : (
            <div className="flex flex-1 flex-col">
              <Insight>
                {severe + elevated > 0
                  ? <><N f={{ ...R, band: 'severe,elevated' }} v={severe + elevated} label="Severe or elevated assets" /> asset{severe + elevated === 1 ? '' : 's'} need attention — <BandWord k="severe" /> or <BandWord k="elevated" />.</>
                  : <>No asset is in a <BandWord k="severe" /> or <BandWord k="elevated" /> band — the estate looks healthy.</>}
              </Insight>
              <div className="mb-3 flex items-baseline justify-between"><Eyebrow>Distribution</Eyebrow><span className="text-[11px] text-[#64748B]"><N f={{ ...R, scored: '1' }} v={scoredCount} label="Scored assets" /> of <N f={R} v={total} label="All managed assets" /> scored</span></div>
              <StackBar entity="riskAssets" parts={bandParts} label="Assets by risk band" height={16} />
              <div className="mt-3 flex flex-1 flex-col"><LegendRows entity="riskAssets" parts={bandParts} total={total} fill /></div>
              {highest && (
                <button type="button" onClick={() => router.push(`/risk-posture/asset/${highest.id}`)} title="Open the score breakdown"
                  className="mt-3 flex w-full cursor-pointer items-center gap-2 rounded-[10px] border-0 bg-[#FBEAEA] px-3 py-2 text-left text-[11.5px] hover:bg-[#F7DADA]">
                  <ShieldAlert size={14} aria-hidden style={{ color: BAND.severe.c }} />
                  <span className="min-w-0 flex-1 truncate text-[#7F1D1D]">Highest risk · <b className="font-semibold">{highest.name}</b></span>
                  <b className="shrink-0 tabular-nums" style={{ color: BAND.severe.c }}>{highest.score}</b>
                </button>
              )}
            </div>
          )}
        </Card>

        {/* Row 2A — What drives the risk */}
        <Card title="What drives the risk" sub="Avg points each dimension adds to the score" menu={<TileMenu entity="riskAssets" filters={{ scored: '1' }} title="Scored hosts" />}>
          {!scoredCount ? <Empty icon={<Target size={16} />} title="Nothing scored yet" body="Driver mix appears once assets are scored." /> : (
            <div className="flex flex-1 flex-col">
              <Insight>
                {D.topIntDriver
                  ? <><Hl>{D.topIntDriver.label}</Hl> is the biggest driver of internal risk (<Drill entity="riskAssets" filters={{ dim: D.topIntDriver.key, side: 'internal' }} count={n({ dim: D.topIntDriver.key, side: 'internal' })}
                    label={`${D.topIntDriver.label}, internal hosts measured (the average is over these)`} variant="text" as="span"><Hl>{D.topIntDriver.value}</Hl></Drill> avg pts).</>
                  : <>External exposure is the only scored dimension so far.</>}
              </Insight>
              <div className="flex flex-col gap-4">
                {[
                  { show: D.int.length > 0 && D.intDrivers.length > 0, label: 'Internal', k: 'internal' as const, c: '#475569', bg: '#F1F5F9', note: 'tunable weights', rows: D.intDrivers },
                  { show: D.ext.length > 0 && D.extDrivers.length > 0, label: 'External', k: 'external' as const, c: T.base, bg: alpha(T.base, 0.07), note: 'outside-in model', rows: D.extDrivers },
                ].filter((g) => g.show).map((g) => {
                  const max = Math.max(1, ...g.rows.map((r) => r.n ?? 0));
                  return (
                    <div key={g.label} className="flex flex-col">
                      <div className="flex items-center gap-2 rounded-[8px] py-[6px] pl-3 pr-2.5" style={{ background: g.bg, boxShadow: `inset 3px 0 0 ${g.c}` }}>
                        <h3 className="m-0 whitespace-nowrap font-semibold !text-[12px] !leading-[1.3]" style={{ color: g.c }}>{g.label} assets</h3>
                        <Drill entity="riskAssets" filters={{ side: g.k }} count={n({ side: g.k })} label={`${g.label} hosts`} variant="text" className="shrink-0 rounded-full border-0 bg-white px-[7px] text-[10.5px] font-semibold leading-[18px] tabular-nums" style={{ color: g.c }}>{nfmt(n({ side: g.k }))}</Drill>
                        <span className="ml-auto text-[10.5px] text-[#64748B]">{g.note}</span>
                      </div>
                      {/* rows sit together under their group (owner: no stretched gaps between bars) */}
                      <div className="flex flex-col pl-3 pt-2">
                        {/* bar = avg points the dimension adds; the drill lists the hosts measured on it, ranked by their points */}
                        <ul className="m-0 flex list-none flex-col gap-[2px] p-0">
                          {g.rows.slice(0, 4).map((r) => {
                            const measured = n({ dim: r.key, side: g.k });
                            return (
                              <Drill key={r.key} as="li" variant="row" entity="riskAssets" filters={{ dim: r.key, side: g.k }} count={measured}
                                label={`${r.label}, ${g.label.toLowerCase()} hosts measured`} title={`${r.label} · ${g.label.toLowerCase()} hosts ranked by the points it adds`}
                                className="flex items-center gap-2.5 py-[4px] text-[12px]">
                                <span className="min-w-0 truncate text-[#334155]" style={{ flex: '0 1 150px' }}>{r.label}</span>
                                <span className="relative block h-[8px] min-w-[40px] flex-1 shrink-0 rounded-[4px] bg-[#EEF1F5]"><i className="absolute inset-y-0 left-0 block rounded-[4px]" style={{ width: `${Math.min(100, ((r.n ?? 0) / max) * 100)}%`, background: g.c }} /></span>
                                <b className="w-[46px] shrink-0 text-right font-semibold tabular-nums text-[#0F172A]">{r.value}</b>
                              </Drill>
                            );
                          })}
                        </ul>
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          )}
        </Card>

        {/* Row 2B — Risk concentration (searchable ranked list of all assets) */}
        <Card title="Risk concentration" sub="Every host ranked by score · open the breakdown" menu={<TileMenu entity="riskAssets" filters={search.filters} title="Hosts ranked by risk" />}>
          <SmartSearch entity="riskAssets" value={search} onChange={setSearch} placeholder="Search assets…  ( / )" className="mb-2">
            <span className="whitespace-nowrap text-[11.5px] text-[#64748B]"><b className="tabular-nums text-[#0F172A]" data-register-total={concentration.length}><Drill entity="riskAssets" scope="none" filters={search.filters} count={concentration.length} disabled={!!search.q} label="Hosts in this ranked list" variant="text" as="span">{nfmt(concentration.length)}</Drill></b> hosts</span>
          </SmartSearch>
          {/* a filter that arrived in ?f.* but this list cannot apply (e.g. a telemetry state) is shown, never dropped silently */}
          <NotApplied entity="riskAssets" filters={search.filters} onRemove={(k) => setSearch({ ...search, filters: Object.fromEntries(Object.entries(search.filters).filter(([x]) => x !== k)) })} />
          {concentration.length === 0 ? (
            <Empty compact title="No assets match" body={search.q || Object.keys(search.filters).length ? 'Clear the search and filters to see the full estate.' : undefined} />
          ) : (
            <ul className="m-0 flex min-h-0 flex-1 list-none flex-col gap-px overflow-y-auto p-0 pr-0.5" style={{ maxHeight: 340 }}>
              {concentration.map((a) => {
                const tone = BAND[bandKey(a)];
                const sub = [titleCase(a.asset_type), a.host_name].filter(Boolean).join(' · ');
                return (
                  <li key={a.id}>
                    <button onClick={() => router.push(`/risk-posture/asset/${a.id}`)}
                      className="flex w-full items-center gap-3 rounded-[8px] px-2 py-[7px] text-left hover:bg-[#F6F8FB]">
                      <span className="min-w-0 flex-1">
                        <span className="flex items-center gap-1.5">
                          <span className="truncate text-[12.5px] font-semibold text-[#0F172A]"><Mark text={a.name} q={search.q} /></span>
                          <span className="shrink-0 rounded-[4px] px-1 py-px text-[8.5px] font-bold tracking-[.03em]" style={{ background: isExternal(a) ? '#EEEBFA' : '#E9F1FB', color: isExternal(a) ? '#6A54C9' : '#2E63A8' }}>{isExternal(a) ? 'EXT' : 'INT'}</span>
                        </span>
                        <span className="block truncate text-[10.5px] text-[#94A3B8]">{sub || '—'}</span>
                      </span>
                      {a.score == null ? (
                        <span className="text-[11px] italic text-[#94A3B8]">Unscored</span>
                      ) : (
                        <>
                          <span className="h-[7px] w-[80px] shrink-0 overflow-hidden rounded-full bg-[#EEF1F5]"><i className="block h-full rounded-full" style={{ width: `${a.score}%`, background: tone.c }} /></span>
                          <b className="w-[24px] shrink-0 text-right text-[12.5px] tabular-nums" style={{ color: tone.c }}>{a.score}</b>
                          <span className="w-[76px] shrink-0 text-right"><Pill tone={tone} /></span>
                        </>
                      )}
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </Card>

        {/* Row 3A — Risk vs business criticality heat */}
        <Card title="Risk vs. business criticality" sub="Does danger sit on the assets that matter most?" menu={<TileMenu entity="riskAssets" title="Hosts by criticality and risk band" />}>
          {D.CRIT.length === 0 ? <Empty icon={<Target size={16} />} title="Nothing to map yet" /> : (
            <div className="flex flex-1 flex-col">
              <Insight>
                {D.dangerCount > 0
                  ? <><N f={{ criticality: 'critical,high', band: 'severe,elevated' }} v={D.dangerCount} label="Business-critical or high hosts in the severe or elevated band" /> business-critical / high asset{D.dangerCount === 1 ? '' : 's'} sit in <BandWord k="severe" /> or <BandWord k="elevated" /> — fix these first.</>
                  : <>No critical or high-criticality asset is in a <BandWord k="severe" /> or <BandWord k="elevated" /> band.</>}
              </Insight>
              <div className="min-h-0 flex-1">
                <HeatGrid entity="riskAssets" caption="Hosts by business criticality and risk band" corner="Criticality" totalLabel="Σ"
                  rows={D.CRIT.map((c) => ({ key: c.key, label: c.label, c: c.key === 'na' ? '#94A3B8' : '#334155', filters: { criticality: c.key }, total: n({ criticality: c.key }) }))}
                  cols={D.cols.map((b) => ({ key: b, label: BAND[b].label, filters: { band: b }, total: n({ band: b }) }))}
                  value={(r, c) => n({ criticality: r.key, band: c.key })} />
              </div>
            </div>
          )}
        </Card>

        {/* Row 3B — Scoring policy (weights) */}
        <Card title="Scoring policy" sub="How this tenant's composite risk score is weighted">
          <div className="flex flex-1 flex-col">
            <Insight>Scores blend five dimensions on your tenant's policy. Any dimension with no evidence drops out, so every asset is judged only on what's actually measured.</Insight>
            {weightRows.length ? (
              /* every weight row opens the weight settings (the same drawer as Tune weights) */
              <div className="idr flex-1 rounded-[8px]" data-variant="row" role="button" tabIndex={0} title="Open the weight settings for these dimensions"
                onClick={tuneWeights} onKeyDown={(e) => { if (e.key === 'Enter') tuneWeights(); }}><BarList rows={weightRows} max={100} labelWidth={150} color={T.base} fill /></div>
            ) : <Empty compact title="Using default weights" />}
            <p className="m-0 mt-3 rounded-[8px] bg-[#F6F7FB] px-3 py-2 text-[11px] leading-[1.5] text-[#64748B]">
              External assets use a fixed <b className="font-medium text-[#334155]">outside-in</b> model — exposure, exploitability, hygiene and business impact — not these weights.
            </p>
            <button type="button" onClick={tuneWeights}
              className="mt-2.5 inline-flex h-9 items-center justify-center gap-1.5 rounded-[9px] border border-[#E2E5EC] bg-white text-[12px] font-semibold text-[#334155] hover:bg-[#F6F7FB]">
              <SlidersHorizontal size={13} aria-hidden style={{ color: T.base }} />Tune weights
            </button>
          </div>
        </Card>

        {/* Row 4A — Where to act first */}
        <Card title="Where to act first" sub="Severe & elevated assets, worst first" href={D.actFirst.length ? registerUrl('/vulnerabilities', { asset: D.actFirst.map((a) => a.id).join(',') }, {}, { pane: 'reg' }) : '/vulnerabilities'} cta="Open their findings">
          {D.actFirst.length === 0 ? (
            <Empty icon={<Target size={16} />} title="Nothing in Severe or Elevated" body="No asset currently needs urgent remediation — healthy posture across the estate." />
          ) : (
            <>
              <Insight><N f={{ band: 'severe,elevated', scored: '1' }} v={D.actFirst.length} label="Severe and elevated hosts" /> asset{D.actFirst.length === 1 ? '' : 's'} in <BandWord k="severe" /> / <BandWord k="elevated" /> — each row shows the dominant driver to brief the fix.</Insight>
              <ul className="m-0 flex min-h-0 flex-1 list-none flex-col gap-1.5 overflow-y-auto p-0 pr-0.5" style={{ maxHeight: 340 }}>
                {D.actFirst.map((a) => {
                  const tone = BAND[bandKey(a)];
                  return (
                    <li key={a.id}>
                      <button onClick={() => router.push(`/risk-posture/asset/${a.id}`)}
                        className="flex w-full items-start gap-3 rounded-[9px] border border-[#F0F3F5] px-3 py-2 text-left hover:border-[#E2E5EC] hover:bg-[#F6F8FB]">
                        <span className="mt-px grid h-[32px] w-[32px] shrink-0 place-items-center rounded-[8px] text-[14px] font-bold tabular-nums" style={{ background: tone.bg, color: tone.ink }}>{a.score}</span>
                        <span className="min-w-0 flex-1">
                          <span className="flex items-center gap-2">
                            <span className="truncate text-[12.5px] font-semibold text-[#0F172A]">{a.name}</span>
                            <span className="shrink-0"><Pill tone={tone} /></span>
                          </span>
                          <span className="block truncate text-[11px] text-[#475569]">{topDriver(a)}</span>
                          <span className="block truncate text-[10.5px] text-[#94A3B8]">{isExternal(a) ? 'External' : 'Internal'} · criticality {a.criticality ? a.criticality.toLowerCase() : 'not assessed'}</span>
                        </span>
                      </button>
                    </li>
                  );
                })}
              </ul>
            </>
          )}
        </Card>

        {/* Row 4B — Measurement coverage & gaps */}
        <Card title="Measurement coverage" sub="How complete the risk picture is — and the blind spots">
          <div className="flex flex-1 flex-col">
            <Insight>
              {D.avgDQ != null
                ? <>The risk picture is <Hl>{D.avgDQ}%</Hl> complete on average. Hardening is measured on <N f={{ dim: 'cis', side: 'internal' }} v={n({ dim: 'cis', side: 'internal' })} label="Internal hosts with CIS hardening measured" /> of <N f={{ side: 'internal' }} v={n({ side: 'internal' })} label="Internal hosts" /> internal hosts; the vulnerability dimension on <N f={{ dim: 'vuln' }} v={n({ dim: 'vuln' })} label="Hosts scored on vulnerabilities" /> of <N f={{}} v={hosts} label="All scored hosts" /> hosts.</>
                : <>Nothing is scored yet — connect telemetry or run a scan to start measuring coverage.</>}
            </Insight>
            <div className="flex flex-1 flex-col justify-between gap-2.5 py-1">
              <CoverageBar label="CIS hardening scanned" f={{ dim: 'cis', side: 'internal' }} n={n({ dim: 'cis', side: 'internal' })} d={n({ side: 'internal' })} df={{ side: 'internal' }} />
              <CoverageBar label="Vulnerability dimension scored (internal model)" f={{ dim: 'vuln' }} n={n({ dim: 'vuln' })} d={hosts} df={{}} />
              <CoverageBar label="External hosts graded" f={{ side: 'external', scored: '1' }} n={n({ side: 'external', scored: '1' })} d={n({ side: 'external' })} df={{ side: 'external' }} />
            </div>
            <div className="flex flex-wrap gap-1.5 pt-3">
              <GapPill f={{ criticality: 'na' }} n={n({ criticality: 'na' })} label="criticality not assessed" tone="warn" />
              <GapPill f={{ no_controls: '1' }} n={n({ no_controls: '1' })} label="no controls mapped" tone="muted" />
              <GapPill f={{ scored: '0' }} n={n({ scored: '0' })} label="not yet scored" tone="muted" />
              {/* a FINDINGS number: opens the open findings on the hosts that carry them */}
              {vulnIds.length
                ? <Drill entity="findings" scope="none" pageFilter={{ id: vulnIdsRisk }} filters={{ asset: vulnIds.join(',') }} count={openFindings} label="Open findings linked to the scored hosts" title="Open findings on the scored hosts" variant="none"
                    className="inline-flex cursor-pointer items-center gap-1.5 rounded-full border border-[#E2E5EC] bg-white px-2.5 py-1 text-[11px] hover:bg-[#F6F7FB]">
                    <span className="h-[7px] w-[7px] rounded-full" style={{ background: '#B91C1C' }} /><b className="tabular-nums text-[#0F172A]">{openFindings == null ? '…' : nfmt(openFindings)}</b><span className="text-[#5B6673]">open findings on scored hosts</span><span className="text-[#C6CDD4]">›</span>
                  </Drill>
                : <Drill entity="findings" scope="none" filters={{ asset: '0' }} count={0} label="Open findings on scored hosts (none)" variant="none"
                    className="inline-flex cursor-pointer items-center gap-1.5 rounded-full border border-[#E2E5EC] bg-white px-2.5 py-1 text-[11px] hover:bg-[#F6F7FB]">
                    <span className="h-[7px] w-[7px] rounded-full" style={{ background: '#B91C1C' }} /><b className="tabular-nums text-[#0F172A]">0</b><span className="text-[#5B6673]">open findings on scored hosts</span>
                  </Drill>}
            </div>
          </div>
        </Card>

        {/* Row 5 — Connector telemetry (coverage by source, measured / stale / not measured, top drivers) */}
        <TelemetryCard />

      </div></div>
    </Shell>
  );
}

/* ---- shell + small presentational helpers ---- */
function Shell({ weightsOpen, setWeightsOpen, children }: { weightsOpen: boolean; setWeightsOpen: (v: boolean) => void; children: ReactNode }) {
  return (
    <div data-risk-dash className="mx-auto flex w-full max-w-[1880px] flex-col gap-3 pb-6 text-[#0F172A]" style={{ fontFamily: FONT, zoom: 0.8 }}>
      <style>{'main:has([data-risk-dash]){background:#EDF0F5}'}</style>
      <h1 className="sr-only">Assets Risk Posture — executive view</h1>
      <WeightsPanel open={weightsOpen} onClose={() => setWeightsOpen(false)} />
      {children}
    </div>
  );
}

/** the whole bar opens its numerator hosts; "of N" opens the denominator (df) */
function CoverageBar({ label, n, d, f, df }: { label: string; n: number; d: number; f: Filters; df: Filters }) {
  const pct = d > 0 ? Math.round((n / d) * 100) : null;
  const full = pct != null && pct >= 90;
  const col = pct == null ? '#CBD5E1' : pct >= 75 ? '#047857' : pct >= 40 ? '#B45309' : '#B91C1C';
  return (
    <Drill as="div" variant="row" entity="riskAssets" filters={f} count={n} label={label}>
      <div className="flex items-baseline justify-between text-[11.5px]">
        <span className="text-[#334155]">{label}</span>
        <span className="tabular-nums text-[#64748B]">{d === 0 ? 'none in scope' : <><b className="font-semibold text-[#0F172A]">{nfmt(n)}</b> of <Drill entity="riskAssets" filters={df} count={d} label={`${label}: all hosts in scope (the denominator)`} variant="text" as="span">{nfmt(d)}</Drill>{pct != null && <span className="ml-1 text-[#94A3B8]">· {pct}%{full ? '' : ''}</span>}</>}</span>
      </div>
      <div className="mt-1 h-[8px] overflow-hidden rounded-[4px] bg-[#EEF1F5]">
        {pct != null && <i className="block h-full rounded-[4px]" style={{ width: `${Math.max(pct, n > 0 ? 3 : 0)}%`, background: col }} />}
      </div>
    </Drill>
  );
}

function GapPill({ n, label, tone, onClick, f }: { n: number; label: string; tone: 'warn' | 'danger' | 'muted'; onClick?: () => void; f?: Filters }) {
  const dot = tone === 'danger' ? '#B91C1C' : tone === 'warn' ? '#B45309' : '#94A3B8';
  if (f) return (
    <Drill entity="riskAssets" filters={f} count={n} label={label} variant="none"
      className="inline-flex cursor-pointer items-center gap-1.5 rounded-full border border-[#E2E5EC] bg-white px-2.5 py-1 text-[11px] hover:bg-[#F6F7FB]">
      <span className="h-[7px] w-[7px] rounded-full" style={{ background: dot }} />
      <b className="tabular-nums text-[#0F172A]">{nfmt(n)}</b>
      <span className="text-[#5B6673]">{label}</span>
      <span className="text-[#C6CDD4]">›</span>
    </Drill>
  );
  return (
    <button onClick={onClick} disabled={!onClick}
      className={`inline-flex items-center gap-1.5 rounded-full border border-[#E2E5EC] bg-white px-2.5 py-1 text-[11px] ${onClick ? 'cursor-pointer hover:bg-[#F6F7FB]' : 'cursor-default'}`}>
      <span className="h-[7px] w-[7px] rounded-full" style={{ background: dot }} />
      <b className="tabular-nums text-[#0F172A]">{nfmt(n)}</b>
      <span className="text-[#5B6673]">{label}</span>
      {onClick && <span className="text-[#C6CDD4]">›</span>}
    </button>
  );
}
