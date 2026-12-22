'use client';

/**
 * CAIVA — Performance: the executive (C-level) view across every cyber module.
 *
 * Answers, above the fold: how exposed are we, how bad, where, and is it improving.
 * Module lenses below (vulnerabilities, attack surface, inventory, pentest, risk,
 * CIS, CTEM) each link into their module.
 *
 * Honesty rules: every number is read live from a module endpoint (or the read-only
 * /exec-dashboard/summary aggregate); nothing is sampled, trended or delta'd unless a
 * real series exists. A module with no data shows an empty state + CTA, never a 0 score.
 * Each query is independent, so a slow (risk posture scores every asset live) or failing
 * module only affects its own card. recharts is mocked here → charts are inline SVG/CSS.
 *
 * INTERACTIVE (docs/interactive/KIT.md): every number, row, bar and legend item is a <Drill> — click
 * opens the records behind it, Ctrl+click cross-filters the page (chips float under the header),
 * right-click opens the menu, hover peeks. Finding numbers come from ONE basis (finding_basis.py) and
 * are recounted under the page filter; asset numbers are rolled up per apex domain and drill only when
 * the ids add up to the number shown (ix.tsx). A tile that cannot apply the filter says "not filtered".
 */
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useScrollRestore } from '../helpdesk/_scroll';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import type { HealthConnection } from '@/lib/dbHealthApi';
import { HealthLens } from './_components/HealthLens';
import { Drill, FilterChips, LegendRows, StackBar as IxStackBar, TileMenu, usePageFilters, type Datum } from '@/components/interactive';
import { cisBand, flattenCisAssets } from '@/lib/interactive/entities/cis';
import type { Filters } from '@/lib/interactive/filters';
import { AssetNum, NotFiltered, Num, idFilter, riskUnits, span, unitIds, useFindingCounts, useFlow, type Unit } from './_components/ix';
import { Activity, AlertTriangle, ArrowRight, Boxes, Bug, ClipboardCheck, Globe, Landmark, RefreshCw, ShieldAlert } from 'lucide-react';
import apiClient, { compliancePluginsApi, discoveryApi, riskPostureApi, type LicenseSummary } from '@/lib/api';
import { SCORECARD_QUERY_KEYS } from '@/components/dashboard/scorecard-query-keys';
import {
  BAND, BAND_ORDER, CARD_SHADOW, Card, Empty, Eyebrow, FONT, Figure, Key, Loading, Pill, Skel, T, Unavailable,
  alpha, nfmt, pctOf, plural, toBand, type Band,
} from './_components/kit';
import { FlowChart, Gauge, NEW_C, PartLegend, RES_C, Sparkline, StackBar, type FlowDrill, type Part, type Week } from './_components/charts';
import {
  AttackSurface, CisCompliance, CtemProgramme, InventoryHealth, LicenseCompliance, PenTest, RiskDrivers, TopAssets, VulnExposure, busyOf, isExternalAsset,
  type AssetsDash, type CisOverview, type Ctem, type Devices, type Easm, type ExecSummary, type Inventory, type Qs, type RiskDash,
} from './_components/lenses';
import { dnsName, externalUnitKey } from '@/lib/domains';
import { EXTRAS_KEYS, useHelpDeskKpis } from '@/lib/dashboardExtrasApi';
import { HelpDeskKpisLens } from './_components/HelpDeskKpisLens';
import { AiGovernanceLens } from './_components/AiGovernanceLens';
import { aiOverview, aiOverviewKey, type AiOverview } from '../assets/_ai/aiApi';
import { usePermissions } from '@/hooks/usePermissions';
import { periodRange } from '@/lib/helpdeskPeriod';
import { OneWindow } from '@/components/interactive/OneWindow';

/** Opened vs resolved, weekly, plus the two 30-day windows for the period compare. */
type Flow = {
  weeks: Week[]; added: number; resolved: number; mttr: number | null; from: string; to: string;
  last30: { from: string; to: string; added: number } | null; prev30: { from: string; to: string; added: number } | null;
};
// What a "new" / "resolved" number drills into. New = distinct findings by first detection, any state;
// resolved = stored rows by resolved date (raw) — the two rules of the trend itself.
const NEW = (from: string, to: string): Filters => ({ first: span(from, to), state: 'all' });
const RES = (from: string, to: string): Filters => ({ resolved: span(from, to), state: 'all', raw: '1' });

// Keys shared with the module pages (same fetcher + payload) so their caches, refetches
// and invalidations (e.g. tuning risk weights) flow straight into this view.
const KEYS = {
  summary: ['exec-dashboard.summary'],
  history: ['exec-dashboard.vuln-open-history'],
  risk: ['risk-posture.dashboard'],
  inv: [...SCORECARD_QUERY_KEYS.assets],
  assets: ['exec-dashboard.assets'],
  cis: ['compliance-plugins.assets-overview'],
  easm: ['exec-dashboard.easm'],
  devices: ['disc-discovered-devices', 'all'],
  ctem: ['exec-dashboard.ctem'],
  health: ['db-health', 'connections', 'dashboard'], // own key: the health page caches the items array
  licenses: ['licenses', 'summary'], // same key as the Licenses register's KPI strip
  ai: [...aiOverviewKey], // same key as the AI Overview page
};
const ALL_KEYS = Object.values(KEYS);
const get = (url: string) => async () => (await apiClient.get(url)).data;

// User-settable auto-refresh cadence (ms; 0 = off / manual only), persisted per browser.
const REFRESH_KEY = 'ava.dashboard.refreshMs';
const REFRESH_OPTS: { label: string; ms: number }[] = [
  { label: 'Manual', ms: 0 },
  { label: '1 min', ms: 60_000 },
  { label: '5 min', ms: 5 * 60_000 },
  { label: '15 min', ms: 15 * 60_000 },
  { label: '30 min', ms: 30 * 60_000 },
];
const REFRESH_DEFAULT = 5 * 60_000; // sensible default: refresh every 5 min
function readRefreshMs(): number {
  try {
    const v = Number(localStorage.getItem(REFRESH_KEY));
    if (Number.isFinite(v) && REFRESH_OPTS.some((o) => o.ms === v)) return v;
  } catch { /* SSR / blocked storage → default */ }
  return REFRESH_DEFAULT;
}

export default function PerformancePage() {
  const qc = useQueryClient();

  // Chosen cadence drives staleTime + refetchInterval below. Lazy init reads localStorage
  // once (client only); default applies when unset or storage is unavailable.
  const [refreshMs, setRefreshMs] = useState<number>(REFRESH_DEFAULT);
  useEffect(() => { setRefreshMs(readRefreshMs()); }, []);
  const chooseRefresh = (ms: number) => {
    setRefreshMs(ms);
    try { localStorage.setItem(REFRESH_KEY, String(ms)); } catch { /* ignore */ }
  };

  // Shared query options for every card: navigating back uses cache (no refetch on mount or
  // focus); data is "fresh" for the whole chosen window; auto-updates every window (off when
  // Manual). Manual "Refresh" button and tuning-invalidations still force a refetch.
  const shared = {
    refetchOnMount: false as const,
    refetchOnWindowFocus: false as const,
    staleTime: refreshMs || Infinity,
    refetchInterval: refreshMs || (false as const),
  };

  const summary = useQuery<ExecSummary>({ queryKey: KEYS.summary, queryFn: get('/exec-dashboard/summary'), retry: 1, ...shared });
  // Opened vs resolved under the page filter, on the finding basis (each bar = the total of its drill).
  const trends = useFlow(shared);
  const history = useQuery<{ series?: { date: string; value: number }[] }>({ queryKey: KEYS.history, queryFn: get('/enriched-dashboard/metric-trend?metric=vuln_open&days=90'), ...shared, retry: false });
  const risk = useQuery<RiskDash>({ queryKey: KEYS.risk, queryFn: async () => (await riskPostureApi.dashboard()).data, retry: 1, ...shared });
  const inv = useQuery<Inventory | null>({
    queryKey: KEYS.inv,
    // Same fetcher as InventoryScorecard / InventoryRedesign (null on failure) — the key is shared.
    queryFn: async () => { try { return (await apiClient.get('/assets/inventory-overview')).data; } catch { return null; } },
    ...shared,
  });
  const assets = useQuery<AssetsDash>({ queryKey: KEYS.assets, queryFn: get('/assets/dashboard'), retry: 1, ...shared });
  const cis = useQuery<CisOverview>({ queryKey: KEYS.cis, queryFn: async () => (await compliancePluginsApi.assetsOverview()).data, retry: 1, ...shared });
  const easm = useQuery<Easm>({ queryKey: KEYS.easm, queryFn: async () => (await discoveryApi.easmScorecard()).data, retry: 1, ...shared });
  const devices = useQuery<Devices>({ queryKey: KEYS.devices, queryFn: async () => (await discoveryApi.discoveredDevices()).data, retry: 1, ...shared });
  const ctem = useQuery<Ctem>({ queryKey: KEYS.ctem, queryFn: get('/erm/ctem/scopes/portfolio'), retry: 1, ...shared });
  const health = useQuery<{ items: HealthConnection[] }>({ queryKey: KEYS.health, queryFn: get('/db-health/connections'), retry: 1, ...shared });
  const licenses = useQuery<LicenseSummary>({ queryKey: KEYS.licenses, queryFn: get('/licenses/summary'), retry: 1, ...shared });
  // Same 30-day window as the Help Desk dashboard's default, so both show identical numbers.
  // Recomputed each render (cheap) so the window rolls over at midnight; the date-based key dedupes.
  const helpdesk = useHelpDeskKpis(shared, periodRange(30));
  // Not in `mine`: a viewer without AI access gets no AI row, not a "didn't load" count.
  const { hasPermission } = usePermissions();
  const ai = useQuery<AiOverview>({ queryKey: KEYS.ai, queryFn: aiOverview, enabled: hasPermission('assets:asset_inventory:view'),
    retry: (n, err) => ![401, 403].includes((err as { response?: { status?: number } })?.response?.status ?? 0) && n < 1, ...shared });
  const aiDenied = [401, 403].includes((ai.error as { response?: { status?: number } } | null)?.response?.status ?? 0);
  const showAi = hasPermission('assets:asset_inventory:view') && !aiDenied;
  const mine = [summary, trends, history, risk, inv, assets, cis, easm, devices, ctem, licenses, helpdesk];
  const fetching = mine.some((q) => q.isFetching);
  // Sources that failed on their last attempt (inventory's fetcher returns null instead of throwing).
  const failed = mine.filter((q) => q.isError).length + (inv.isSuccess && inv.data === null ? 1 : 0);

  // Finding numbers: the exec summary, recounted under the page cross-filter (one hook for every tile).
  const fc = useFindingCounts(summary);
  const F = fc.f;
  // Asset basis of this page: rolled-up units from the risk payload (ix.tsx).
  const units = useMemo(() => (risk.data?.assets ? riskUnits(risk.data.assets) : null), [risk.data]);
  const I = inv.data;
  const assetsN = I?.counts?.assets ?? assets.data?.total_assets ?? null;
  const openN = F?.open ?? I?.counts?.open_vulnerabilities ?? null;
  const critHigh = F ? F.by_severity.critical + F.by_severity.high : I?.attention_queue?.open_critical_high_vulns ?? null;

  /* 90-day flow: daily buckets → weeks ending today (the only always-real series). */
  const flow = useMemo<Flow | null>(() => {
    const days = trends.data?.days;
    if (!days?.length) return null;
    const weeks: Week[] = [];
    for (let end = days.length; end > 0; end -= 7) {
      const start = Math.max(0, end - 7);
      let added = 0, resolved = 0;
      for (let i = start; i < end; i++) { added += days[i].added; resolved += days[i].resolved; }
      weeks.unshift({ from: days[start].date, to: days[end - 1].date, added, resolved });
    }
    const n = days.length;
    const win = (a: number, b: number) => ({ from: days[a].date, to: days[b - 1].date, added: days.slice(a, b).reduce((t, d) => t + d.added, 0) });
    return {
      weeks, added: trends.data!.added, resolved: trends.data!.resolved, mttr: trends.data!.mttr_days, from: days[0].date, to: days[n - 1].date,
      last30: n >= 60 ? win(n - 30, n) : null, prev30: n >= 60 ? win(n - 60, n - 30) : null,
    };
  }, [trends.data]);

  // "Live data" moves only once EVERY source has settled — not when the first fast one lands
  // while risk posture (scores every asset live, ~8s) is still computing.
  const latest = Math.max(0, ...mine.map((q) => q.dataUpdatedAt || 0));
  const [updated, setUpdated] = useState(0);
  useEffect(() => { if (!fetching && latest) setUpdated(latest); }, [fetching, latest]);
  // One click refetches every source on the page — active or not, loaded or errored — and
  // marks the shared keys stale for the module pages too.
  const refresh = () => { [...ALL_KEYS, [...EXTRAS_KEYS.helpdesk]].forEach((queryKey) => qc.invalidateQueries({ queryKey, refetchType: 'all' })); };
  // Back from a drill (e.g. the Help Desk card's "resolved in the window") lands where the page was scrolled.
  const rootRef = useRef<HTMLDivElement>(null);
  useScrollRestore(rootRef, mine.every((q) => !q.isLoading));

  return (
    <OneWindow>
    <div ref={rootRef} data-exec-dash className="mx-auto w-full max-w-[1950px] text-[#0F172A]" style={{ fontFamily: FONT, zoom: 0.8 /* one knob: page at 80% so a window shows more; max-w = 1560/0.8 */ }}>
      {/* Slightly greyer canvas on this page only, so the white cards lift off it. */}
      <style>{'main:has([data-exec-dash]){background:#EDF0F5}'}</style>
      {/* The page cross-filter: floats under the header, takes no height, stays while the page scrolls. */}
      <FilterChips entity="findings" label="Page filtered by" floating />
      <div className="flex w-full flex-col gap-3 pb-5">
      <h1 className="sr-only">Performance — executive cyber posture</h1>

      {/* ── Executive summary ── */}
      <section aria-label="Executive summary" className={`flex flex-wrap items-center gap-x-6 gap-y-2 rounded-[14px] border border-[#E2E5EC] bg-white px-4 py-3 ${CARD_SHADOW}`} style={{ borderLeft: `3px solid ${T.base}` }}>
        <div className="min-w-0 flex-1 basis-[260px]">
          <Eyebrow>Executive summary</Eyebrow>
          <p className="m-0 mt-0.5 text-[13.5px] leading-[1.5] text-[#0F172A]" aria-live="polite">
            <SummarySentence loading={inv.isLoading || fc.loading || trends.isLoading} openN={openN} critHigh={critHigh} chIds={F?.crit_high_asset_ids ?? null} flow={flow} />
          </p>
        </div>
        <div className="flex items-center gap-3 text-[11.5px] text-[#64748B]">
          <span aria-live="polite">
            {updated ? `Last updated ${new Date(updated).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}` : 'Loading live data…'}
            {!fetching && failed > 0 && <span className="ml-2 inline-flex"><Warn>{plural(failed, 'source')} didn&rsquo;t respond</Warn></span>}
          </span>
          <label className="inline-flex items-center gap-1.5 text-[#64748B]">
            <span className="sr-only">Auto-refresh every</span>
            <span aria-hidden>Auto-refresh</span>
            <select value={refreshMs} onChange={(e) => chooseRefresh(Number(e.target.value))}
              aria-label="Auto-refresh interval"
              className="h-8 rounded-[9px] border border-[#E2E5EC] bg-white px-2 text-[12px] font-semibold text-[#334155] hover:bg-[#F6F7FB] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#005B96]">
              {REFRESH_OPTS.map((o) => <option key={o.ms} value={o.ms}>{o.label}</option>)}
            </select>
          </label>
          <button type="button" onClick={refresh} disabled={fetching}
            className="inline-flex h-8 items-center gap-1.5 rounded-[9px] border border-[#E2E5EC] bg-white px-3 text-[12px] font-semibold text-[#334155] hover:bg-[#F6F7FB] disabled:cursor-default disabled:opacity-70">
            <RefreshCw size={13} aria-hidden className={fetching ? 'animate-spin' : ''} style={{ color: T.base }} />{fetching ? 'Refreshing' : 'Refresh now'}
          </button>
        </div>
      </section>

      {/* ── Hero: risk posture · 90-day flow ── */}
      <div className="grid grid-cols-1 gap-3 xl:grid-cols-12">
        <PostureHero risk={risk} assetsN={assetsN} units={units} />
        <FlowCard q={trends} flow={flow} history={history.data?.series ?? null} historyLoading={history.isLoading} />
      </div>

      {/* ── KPI strip ── */}
      <nav aria-label="Key indicators" className="grid grid-cols-1 gap-2.5 min-[480px]:grid-cols-2 md:grid-cols-3 xl:grid-cols-7">
        <Kpi icon={<Boxes size={15} />} label="Assets under management" href="/assets" loading={inv.isLoading && assets.isLoading} busy={busyOf(inv, assets)} unfiltered
          value={assetsN == null ? '—' : <AssetNum ids={units && unitIds(units)} n={assetsN} label="Assets under management">{nfmt(assetsN)}</AssetNum>}
          sub={I?.attention_queue ? (I.attention_queue.assets_without_owner
            ? <Warn><AssetNum ids={units && unitIds(units.filter((u) => !u.owned))} n={I.attention_queue.assets_without_owner} label="Assets without an owner" className="!font-medium !text-inherit">{nfmt(I.attention_queue.assets_without_owner)} without an owner</AssetNum></Warn>
            : 'every asset has an owner') : 'in the IT asset inventory'} />
        <Kpi icon={<Bug size={15} />} label="Open critical & high" href={fc.registerHref} loading={fc.loading && inv.isLoading} busy={fc.busy}
          value={critHigh == null ? '—' : F ? <Num entity="findings" filters={{ severity: 'critical,high' }} count={critHigh} label="Critical and high findings">{nfmt(critHigh)}</Num> : nfmt(critHigh)}
          sub={F ? <><Sub entity="findings" filters={{ severity: 'critical' }} count={F.by_severity.critical} label="Critical">{nfmt(F.by_severity.critical)} critical</Sub> · <Sub entity="findings" filters={{ severity: 'high' }} count={F.by_severity.high} label="High">{nfmt(F.by_severity.high)} high</Sub></> : openN != null ? `of ${nfmt(openN)} open findings` : 'findings unavailable'} />
        <Kpi icon={<Globe size={15} />} label="Internet-exposed findings" href={fc.registerHref} loading={fc.loading} busy={fc.busy}
          value={F ? <Num entity="findings" filters={{ internet_facing: '1' }} count={F.internet_exposed} label="Findings on internet-facing assets">{nfmt(F.internet_exposed)}</Num> : '—'}
          sub={F ? (F.open ? <>{'internet_facing' in fc.pf.filters ? '' : `${pctOf(F.internet_exposed, F.open)}% of `}<Sub entity="findings" count={F.open} label="Open findings">{nfmt(F.open)} open findings</Sub></> : 'no open findings') : 'unavailable'} />
        <Kpi icon={<ShieldAlert size={15} />} label="External posture grade" href="/asset-discovery" loading={easm.isLoading} busy={busyOf(easm)} unfiltered
          value={easm.data?.summary?.graded ? (easm.data.summary.avg_grade ?? '—') : '—'}
          sub={easm.data?.summary?.graded
            ? <>avg <AssetNum ids={(easm.data.assets ?? []).map((a) => a.asset_id)} n={easm.data.summary.graded} label="Graded external hosts behind the average score" className="!font-medium !text-inherit">{String(easm.data.summary.avg_score ?? '—')}</AssetNum>/100 · <AssetNum ids={(easm.data.assets ?? []).map((a) => a.asset_id)} n={easm.data.summary.graded} label="Graded external hosts" className="!font-medium !text-inherit">{nfmt(easm.data.summary.graded)}</AssetNum> of <Drill entity="assets" scope="none" filters={{ scope: 'all', side: 'external' }} label="External hosts (graded or not)" variant="text" as="span">{nfmt(easm.data.summary.total)}</Drill> hosts graded</>
            : easm.data ? <Link href="/asset-discovery"><Cta>No external scan yet · Run one</Cta></Link> : 'unavailable'} />
        <Kpi icon={<Activity size={15} />} label="Severe & elevated risk" href="/risk-posture" loading={risk.isLoading} loadingNote="scoring assets…" busy={busyOf(risk)} unfiltered
          value={risk.data?.summary ? <BandNum units={units} bands={['severe', 'elevated']} n={(risk.data.summary.by_band.severe ?? 0) + (risk.data.summary.by_band.elevated ?? 0)} label="Assets at severe or elevated risk">{nfmt((risk.data.summary.by_band.severe ?? 0) + (risk.data.summary.by_band.elevated ?? 0))}</BandNum> : '—'}
          sub={risk.data?.summary ? <><BandNum units={units} bands={['severe']} n={risk.data.summary.by_band.severe ?? 0} label="Assets at severe risk" sub>{nfmt(risk.data.summary.by_band.severe ?? 0)} severe</BandNum> · <BandNum units={units} bands={['elevated']} n={risk.data.summary.by_band.elevated ?? 0} label="Assets at elevated risk" sub>{nfmt(risk.data.summary.by_band.elevated ?? 0)} elevated</BandNum> of <Drill entity="riskAssets" scope="none" filters={{ rollup: '1' }} label="Assets scored for risk" variant="text" as="span">{nfmt(risk.data.summary.asset_count)}</Drill></> : 'unavailable'} />
        <Kpi icon={<ClipboardCheck size={15} />} label="CIS benchmark coverage" href="/assets?tab=cis" loading={cis.isLoading} busy={busyOf(cis)} unfiltered
          value={cis.data?.totals?.scanned && cis.data.totals.avg_pass_rate != null
            ? <Drill entity="cisAssets" scope="none" filters={{ coverage: 'scanned', band: '!unscored' }} count={flattenCisAssets(cis.data as Parameters<typeof flattenCisAssets>[0]).filter((a) => cisBand(a) !== 'unscored').length} label="Scanned assets behind the average pass rate (each with its own pass rate)" variant="text" as="span">{`${Math.round(cis.data.totals.avg_pass_rate)}%`}</Drill> : '—'}
          sub={cis.data?.totals
            ? (cis.data.totals.scanned ? <>pass rate · <Drill entity="cisAssets" scope="none" filters={{ coverage: 'scanned' }} count={cis.data.totals.scanned} label="CIS-scanned assets" variant="text" as="span">{nfmt(cis.data.totals.scanned)}</Drill> of <Drill entity="cisAssets" scope="none" filters={{}} count={cis.data.totals.assets} label="Assets in the CIS view" variant="text" as="span">{nfmt(cis.data.totals.assets)}</Drill> assets scanned</> : <Link href="/assets?tab=cis"><Cta>No CIS scan yet · Run a CIS scan</Cta></Link>)
            : 'unavailable'} />
        <Kpi icon={<Landmark size={15} />} label="PCI-scoped assets" href="/assets?tab=inventory&pci=1" loading={inv.isLoading} busy={busyOf(inv)} unfiltered
          value={I ? <AssetNum ids={units && unitIds(units.filter((u) => u.cde))} n={(I.counts as any)?.cde_scoped ?? 0} label="PCI-scoped assets">{nfmt((I.counts as any)?.cde_scoped ?? 0)}</AssetNum> : '—'}
          sub={I ? (assetsN ? `marked PCI of ${nfmt(assetsN)} assets` : 'no assets yet') : 'unavailable'} />
      </nav>

      {/* ── Module lenses ──
         Every 12-col row sums to 12 (no empty cell): row 1 = the four vuln tiles (their own
         full-width sub-grid); row 2 = Most-exposed (8) + Attack-surface (4); row 3 = the three
         mid cards (4·3); row 4 = CIS (4) + CTEM (4) + Health (4); row 5 = Help Desk (12; hidden for viewers
         without Help Desk access); row 6 = AI governance (6) + Software licenses (6), each four parts as 2 × 2 (licenses
         takes all 12 when the viewer has no AI register access). Rows STRETCH (equal heights, common
         baseline, no hole beside a short card) and each Card body is a flex column its content
         fills — lists spread, tables grow, empty / loading / error states centre in the full
         height — so there is no white card bottom either, in any state. */}
      <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-12">
        <VulnExposure q={summary} />
        <TopAssets q={summary} risk={risk} />
        <AttackSurface devices={devices} easm={easm} />
        <InventoryHealth inv={inv} assets={assets} units={units} />
        <RiskDrivers risk={risk} units={units} />
        <PenTest q={summary} />
        <CisCompliance q={cis} />
        <CtemProgramme q={ctem} />
        <HealthLens q={health} />
        <HelpDeskKpisLens q={helpdesk} hideIfNoAccess className="md:col-span-2 xl:col-span-12" />
        {/* one row: AI governance (6) + Software licenses (6); without the AI card, licenses takes the whole row */}
        {showAi && <AiGovernanceLens q={ai} />}
        <LicenseCompliance q={licenses} half={showAi} />
      </div>
      </div>
    </div>
    </OneWindow>
  );
}

/* ---------- executive sentence (plain template over live numbers; every number drills) ---------- */
function SummarySentence({ loading, openN, critHigh, chIds, flow }: {
  loading: boolean; openN: number | null; critHigh: number | null; chIds: number[] | null; flow: Flow | null;
}) {
  if (loading) return <Skel h={16} w="80%" className="my-1" />;
  if (critHigh == null && openN == null) return <>Live posture data is unavailable right now — module cards below show what did load.</>;
  // "across N assets" = the hosts that carry those critical/high findings (not every managed asset)
  const across = chIds ? <> on <AssetNum ids={chIds} n={chIds.length} label="Assets with critical or high findings">{nfmt(chIds.length)}</AssetNum> {chIds.length === 1 ? 'asset' : 'assets'}</> : null;
  const ch = <Num entity="findings" filters={{ severity: 'critical,high' }} count={critHigh ?? 0} label="Critical and high findings">{nfmt(critHigh)}</Num>;
  const lead = critHigh ? <>{ch} critical or high {critHigh === 1 ? 'finding is' : 'findings are'} open{across}</> : <>No critical or high findings are open</>;
  let trend: ReactNode = null;
  if (flow) {
    const { added, resolved } = flow;
    const B = ({ children }: { children: ReactNode }) => <b className="font-semibold">{children}</b>;
    const nw = <Num entity="findings" filters={NEW(flow.from, flow.to)} count={added} label="Findings first detected in the last 90 days" className="!font-normal">{nfmt(added)}</Num>;
    const rs = <Num entity="findings" filters={RES(flow.from, flow.to)} pageDatum={{}} count={resolved} label="Findings resolved in the last 90 days" className="!font-normal">{nfmt(resolved)}</Num>;
    trend = !added && !resolved ? <>; none opened or resolved in 90 days</>
      : !resolved ? <>; <B>none</B> resolved in 90 days ({nw} new)</>
        : resolved >= added ? <>; backlog down <B>{nfmt(resolved - added)}</B> in 90 days ({rs} resolved vs {nw} new)</>
          : <>; backlog up <B>{nfmt(added - resolved)}</B> in 90 days ({nw} new vs {rs} resolved)</>;
  }
  return <>{lead}{trend}.</>;
}

/* ---------- KPI tile ---------- */
const Warn = ({ children }: { children: ReactNode }) => (
  <span className="inline-flex items-center gap-1"><AlertTriangle size={12} aria-hidden style={{ color: T.warning }} />{children}</span>
);
const Cta = ({ children }: { children: ReactNode }) => <span className="font-semibold text-[#005B96]">{children} →</span>;
/** A sub-line number: drills like <Num>, but keeps the sub-line's quiet type. */
const Sub = (p: React.ComponentProps<typeof Num>) => <Num {...p} className="!font-medium !text-inherit" />;
/** Assets in one or more risk bands (rolled-up units). */
function BandNum({ units, bands, n, label, sub, children }: { units: Unit[] | null; bands: string[]; n: number; label: string; sub?: boolean; children: ReactNode }) {
  return <AssetNum ids={units && unitIds(units.filter((u) => bands.includes(u.band)))} n={n} label={label} className={sub ? '!font-medium !text-inherit' : ''}>{children}</AssetNum>;
}

/* The tile is no longer one big link: the value and each sub-number drill on their own, and the corner
   arrow opens the module. `unfiltered` = this number is not about findings, so the page filter cannot
   apply to it — it says so while a filter is active. */
function Kpi({ icon, label, value, sub, href, loading, loadingNote, busy, unfiltered }: {
  icon: ReactNode; label: string; value: ReactNode; sub: ReactNode; href: string; loading?: boolean; loadingNote?: string; busy?: boolean; unfiltered?: boolean;
}) {
  return (
    <div data-tile data-tile-title={label} aria-busy={busy || undefined} className={`ix-hit group relative flex min-w-0 flex-col rounded-[12px] border border-[#E2E5EC] bg-white px-3 py-2.5 ${CARD_SHADOW} transition hover:border-[#C7D2E4] hover:shadow-[0_8px_22px_rgba(16,24,40,.12)]`}>
      <span className="flex items-center gap-2 text-[11.5px] font-medium text-[#64748B]">
        <span aria-hidden className="grid h-[26px] w-[26px] shrink-0 place-items-center rounded-[8px]" style={{ background: alpha(T.base, 0.08), color: T.base }}>{icon}</span>
        {/* two-line slot: 1- and 2-line labels keep every tile's value on the same baseline
            (the corner arrow is out of flow so the label keeps its width at 1366px) */}
        <span className="flex min-h-[29px] min-w-0 flex-1 items-center pr-4 leading-[1.25]">{label}</span>
      </span>
      {/* the whole tile opens its module; the numbers inside keep their own drill on top */}
      <Link href={href} data-cover aria-hidden tabIndex={-1} title={`Open ${label}`} />
      <Link href={href} aria-label={`Open ${label}`} title={`Open ${label}`} className="absolute right-1.5 top-2 grid h-[22px] w-[22px] place-items-center rounded-full text-[#CBD5E1] transition hover:bg-[#F6F7FB] hover:text-[#005B96] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96] group-hover:text-[#64748B]">
        <ArrowRight size={13} aria-hidden />
      </Link>
      {unfiltered && <span className="absolute right-2 top-[42px]"><NotFiltered /></span>}
      {loading ? (
        <span className="mt-2.5 flex flex-col gap-1.5"><Skel h={24} w="45%" /><span className="text-[11px] text-[#94A3B8]">{loadingNote ?? 'loading…'}</span></span>
      ) : (
        <span className={`flex flex-col items-start transition-opacity duration-200 ${busy ? 'opacity-50' : ''}`}>
          <span className="mt-1.5 text-[22px] font-semibold leading-[1.1] text-[#0F172A]">{value}</span>
          <span className="mt-1 text-[11.5px] leading-[1.4] text-[#64748B]">{sub}</span>
        </span>
      )}
    </div>
  );
}

/* ---------- hero: risk posture ---------- */
function PostureHero({ risk, assetsN, units }: { risk: Qs<RiskDash>; assetsN: number | null; units: Unit[] | null }) {
  const router = useRouter();
  const d = risk.data;
  const s = d?.summary;
  const x = useMemo(() => {
    if (!d) return null;
    const avg = (xs: typeof d.assets) => {
      const k = xs.filter((a) => a.score != null);
      return k.length ? k.reduce((t, a) => t + (a.score as number), 0) / k.length : null;
    };
    const int = d.assets.filter((a) => !isExternalAsset(a));
    // External assets roll up by registrable (apex) domain — ONE domain = one
    // asset — so the count matches the register and a domain's 200 subdomains
    // don't dominate the mean. Per the register's domain rule the apex takes the
    // WEAKEST (highest-risk) score among its names; we then average those.
    const extUnits = new Map<string, number | null>();
    let extHosts = 0;
    for (const a of d.assets) {
      if (!isExternalAsset(a)) continue;
      extHosts += 1;
      const k = externalUnitKey(a, dnsName(a));
      const cur = extUnits.get(k);
      if (a.score != null) extUnits.set(k, cur == null ? a.score : Math.max(cur, a.score as number));
      else if (!extUnits.has(k)) extUnits.set(k, null);
    }
    const extScores = Array.from(extUnits.values()).filter((v): v is number => v != null);
    const extAvg = extScores.length ? extScores.reduce((t, v) => t + v, 0) / extScores.length : null;
    // one row per rolled-up asset (its weakest host), the same units the band counts above count
    const row = new Map(d.assets.map((a) => [a.id, a]));
    const top = (units ?? []).map((u) => row.get(u.rep.id)!).filter((a) => a && a.score != null).sort((a, b) => (b.score as number) - (a.score as number)).slice(0, 4);
    return { ext: extUnits.size, extHosts, extAvg, int: int.length, intAvg: avg(int), top };
  }, [d, units]);
  const band: Band = toBand(null, s?.avg_score);
  const tone = BAND[band];
  const parts: Part[] = BAND_ORDER.map((k) => ({ key: k, label: BAND[k].label, n: s?.by_band?.[k] ?? 0, c: BAND[k].c }));
  if (s?.by_band?.unknown) parts.push({ key: 'unknown', label: 'Unscored', n: s.by_band.unknown, c: BAND.unknown.c });
  // Bands drill into the rolled-up assets behind them — only when our roll-up reproduces every band count.
  const inBand = (k: string) => (units ?? []).filter((u) => u.band === k);
  const bandsOk = !!units && parts.every((p) => inBand(p.key).length === p.n);
  const bandData: Datum[] = parts.map((p) => ({ ...p, filters: idFilter(unitIds(inBand(p.key))), title: `Assets in the ${p.label} risk band` }));
  const scored = (units ?? []).filter((u) => u.rep.score != null);

  let body: ReactNode;
  if (risk.isLoading) body = (
    <div className="flex flex-1 flex-wrap items-center gap-6">
      <div className="relative max-w-full shrink-0"><Gauge value={null} color={T.faint} label="Risk posture loading" /></div>
      <div className="min-w-0 flex-1 basis-[220px]"><Loading rows={5} note={`Scoring ${assetsN != null ? plural(assetsN, 'asset') : 'every asset'} live from scan, hardening and business-impact signals — this takes a few seconds.`} /></div>
    </div>
  );
  else if (!d || !s) body = <Unavailable what="Risk posture" href="/risk-posture" />;
  else if (!s.scored_count || s.avg_score == null) body = <Empty icon={<Activity size={16} />} title="No asset has a risk score yet" body="Scores appear once assets carry scan, hardening or business-impact data." href="/risk-posture" cta="Open Risk Posture" />;
  else body = (
    <div className="flex flex-1 flex-wrap items-stretch gap-x-7 gap-y-4">
      <div className="flex max-w-full shrink-0 flex-col items-center justify-center">
        <div className="relative max-w-full">
          <Gauge value={s.avg_score} color={tone.c} label={`Average asset risk ${s.avg_score.toFixed(1)} of 100, band ${tone.label}`} />
          <div className="pointer-events-none absolute inset-x-0 bottom-[24px] flex flex-col items-center">
            <span className="pointer-events-auto text-[30px] font-semibold leading-none text-[#0F172A]">
              <Num entity="riskAssets" scope="none" filters={{ scored: '1' }} label="Scored assets behind the average, highest risk first" title="Scored assets, highest risk first">{s.avg_score.toFixed(1)}</Num>
            </span>
            <span className="mt-1 text-[10.5px] text-[#94A3B8]">avg risk / 100</span>
          </div>
        </div>
        <div className="mt-1 flex items-center gap-2"><Pill tone={tone} /><span className="text-[11.5px] text-[#64748B]">{tone.desc}</span></div>
        {x && (
          <p className="m-0 mt-2 text-center text-[11px] leading-[1.5] text-[#64748B]">
            External <AssetNum ids={unitIds((units ?? []).filter((u) => u.external))} n={x.ext} label="External assets (one per domain)" className="!font-medium !text-inherit">{nfmt(x.ext)}</AssetNum>{x.extHosts > x.ext ? <> · <AssetNum ids={(d?.assets ?? []).filter((a) => isExternalAsset(a)).map((a) => a.id)} n={x.extHosts} label="External hosts (every name)" className="!font-medium !text-inherit">{nfmt(x.extHosts)}</AssetNum> hosts</> : ''} · avg {x.extAvg == null ? '—' : <Num entity="riskAssets" scope="none" filters={{ side: 'external', scored: '1' }} label="External scored assets behind this average" className="!font-medium !text-inherit">{x.extAvg.toFixed(1)}</Num>}<br />Internal <AssetNum ids={unitIds((units ?? []).filter((u) => !u.external))} n={x.int} label="Internal assets" className="!font-medium !text-inherit">{nfmt(x.int)}</AssetNum> · avg {x.intAvg == null ? '—' : <Num entity="riskAssets" scope="none" filters={{ side: 'internal', scored: '1' }} label="Internal scored assets behind this average" className="!font-medium !text-inherit">{x.intAvg.toFixed(1)}</Num>}
          </p>
        )}
      </div>
      <div className="flex min-w-0 flex-1 basis-[250px] flex-col">
        <div className="mb-2 flex items-baseline justify-between gap-2"><Eyebrow>Assets by risk band</Eyebrow><span className="text-[11.5px] text-[#64748B]"><AssetNum ids={unitIds(scored)} n={s.scored_count} label="Scored assets" className="!font-medium !text-inherit">{nfmt(s.scored_count)}</AssetNum> of <AssetNum ids={units ? unitIds(units) : null} n={s.asset_count} label="Assets in the risk register" className="!font-medium !text-inherit">{nfmt(s.asset_count)}</AssetNum> scored</span></div>
        {bandsOk ? <IxStackBar entity="assets" scope="none" parts={bandData} label="Assets by risk band" height={14} /> : <StackBar parts={parts} label="Assets by risk band" height={14} />}
        <div className="mt-2.5">{bandsOk ? <LegendRows entity="assets" scope="none" parts={bandData} total={s.asset_count} cols={2} /> : <PartLegend parts={parts} total={s.asset_count} cols={2} />}</div>
        {x && x.top.length > 0 && (
          <div className="mt-auto pt-4">
            <Eyebrow className="mb-1.5">Highest risk</Eyebrow>
            <ol className="m-0 flex list-none flex-col p-0">
              {x.top.map((a) => {
                const b = BAND[toBand(a.band?.label, a.score)];
                return (
                  /* The row is an ASSET (card: risk posture, list: highest risk), so the click opens that asset;
                     its findings and its risk breakdown are one step away in the menu. */
                  <Drill key={a.id} as="li" variant="row" more entity="assets" scope="none" filters={idFilter([a.id])} count={1} label={a.name} title={`${a.name} · risk ${(a.score as number).toFixed(1)}`}
                    actions={[{ label: 'Open risk breakdown', onSelect: () => router.push(`/risk-posture/asset/${a.id}`) }, { label: 'Open asset page', onSelect: () => router.push(`/assets/${a.id}`) }, { label: 'Open its findings in the register', onSelect: () => router.push(`/vulnerabilities?pane=reg&f.asset=${a.id}`) }]}
                    className="flex items-center gap-2.5 py-[5px] text-[12px]">
                    <span className="min-w-0 flex-1 truncate font-medium text-[#0F172A]" title={a.name}>{a.name}</span>
                    <span className="shrink-0 text-[10.5px] font-medium uppercase tracking-[.04em] text-[#94A3B8]">{isExternalAsset(a) ? 'External' : 'Internal'}</span>
                    <b className="w-[34px] shrink-0 text-right font-semibold tabular-nums text-[#0F172A]">{(a.score as number).toFixed(1)}</b>
                    <span className="w-[74px] shrink-0 text-right"><Pill tone={b} /></span>
                  </Drill>
                );
              })}
            </ol>
          </div>
        )}
      </div>
    </div>
  );
  return (
    <Card title="Risk posture" sub="Mean asset risk · 0–100, higher is worse" href="/risk-posture" cta="Open Risk Posture" busy={busyOf(risk)} className="xl:col-span-7"
      aside={<NotFiltered />} menu={units ? <TileMenu entity="assets" scope="none" filters={idFilter(unitIds(units))} title="Assets by risk" /> : undefined}>
      {body}
    </Card>
  );
}

/* ---------- hero: is it improving? ---------- */
function FlowCard({ q, flow, history, historyLoading }: {
  q: Qs<unknown>; flow: Flow | null;
  history: { date: string; value: number }[] | null; historyLoading: boolean;
}) {
  const pf = usePageFilters();
  const pts = (history ?? []).map((p) => Number(p.value)).filter((n) => Number.isFinite(n));
  const brush = pf.filters.first;   // 'from..to' while a date range filters the page
  const [bFrom, bTo] = brush ? (brush.includes('..') ? brush.split('..') : [brush, brush]) : ['', ''];
  const inBrush = (w: Week) => !!brush && w.from >= bFrom && w.to <= bTo;
  // A week inside the brushed range carries the range itself, so it reads as selected (Ctrl+click clears it).
  const drillOf: FlowDrill = (w, kind) => (kind === 'added'
    ? { filters: NEW(w.from, w.to), pageDatum: { first: inBrush(w) ? brush : span(w.from, w.to) } as Filters, title: `Findings first detected ${fmtRange(w.from, w.to)}` }
    : { filters: RES(w.from, w.to), pageDatum: {} as Filters, title: `Findings resolved ${fmtRange(w.from, w.to)}` });
  let body: ReactNode;
  if (q.isLoading) body = <Loading rows={6} />;
  else if (!flow) body = <Unavailable what="Finding trend" href="/vulnerabilities" />;
  else {
    const all = { from: flow.from, to: flow.to };
    const delta = flow.last30 && flow.prev30 ? flow.last30.added - flow.prev30.added : null;
    body = (
      <div className="flex flex-1 flex-col">
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <Figure label="New" value={<Num entity="findings" filters={NEW(all.from, all.to)} count={flow.added} label="Findings first detected in the last 90 days">{nfmt(flow.added)}</Num>} sub="first detected" />
          <Figure label="Resolved" value={<Num entity="findings" filters={RES(all.from, all.to)} pageDatum={{}} count={flow.resolved} label="Findings resolved in the last 90 days">{nfmt(flow.resolved)}</Num>} sub="closed" />
          <Figure label="Net change" value={<Num entity="findings" filters={NEW(all.from, all.to)} label={`Net change = ${nfmt(flow.added)} new − ${nfmt(flow.resolved)} resolved. Opens the new findings`} title="Findings first detected in the last 90 days">{`${flow.added - flow.resolved > 0 ? '+' : ''}${nfmt(flow.added - flow.resolved)}`}</Num>} sub="open backlog" />
          <Figure label="MTTR" value={flow.mttr == null ? '—' : <Num entity="findings" filters={RES(all.from, all.to)} pageDatum={{}} label="Resolved findings behind the MTTR">{`${Math.round(flow.mttr)}d`}</Num>} sub={flow.mttr == null ? 'none resolved' : 'mean time to fix'} />
        </div>
        <FlowChart weeks={flow.weeks} drillOf={drillOf} inBrush={inBrush}
          onBrush={(from, to) => pf.toggle({ first: span(from, to) })} />
        {/* period compare: the last 30 days against the 30 before, both sides drill */}
        {flow.last30 && flow.prev30 && delta != null && (
          <p className="m-0 mt-2 flex flex-wrap items-baseline gap-x-1.5 text-[11.5px] text-[#64748B]" data-period-compare>
            Last 30 days
            <Num entity="findings" filters={NEW(flow.last30.from, flow.last30.to)} pageDatum={{ first: span(flow.last30.from, flow.last30.to) }} count={flow.last30.added} label="Findings first detected in the last 30 days">{nfmt(flow.last30.added)}</Num>
            new vs
            <Num entity="findings" filters={NEW(flow.prev30.from, flow.prev30.to)} pageDatum={{ first: span(flow.prev30.from, flow.prev30.to) }} count={flow.prev30.added} label="Findings first detected in the 30 days before">{nfmt(flow.prev30.added)}</Num>
            the 30 days before
            <b className="font-semibold tabular-nums" style={{ color: delta > 0 ? SEV_INK_UP : delta < 0 ? T.success : T.muted }} title="Change in newly detected findings, period over period">
              {delta > 0 ? '▲' : delta < 0 ? '▼' : '■'} <Num entity="findings" filters={NEW(flow.last30.from, flow.last30.to)} pageDatum={{ first: span(flow.last30.from, flow.last30.to) }} count={flow.last30.added} label={`Change ${delta > 0 ? '+' : ''}${delta}: the findings new in the last 30 days (against the 30 days before)`}>{`${delta > 0 ? '+' : ''}${nfmt(delta)}`}</Num>
            </b>
          </p>
        )}
        <div className="mt-auto flex flex-wrap items-center gap-x-4 gap-y-1 pt-1 text-[11.5px] text-[#334155]">
          <span className="inline-flex items-center gap-1.5"><Key c={NEW_C} />New findings</span>
          <span className="inline-flex items-center gap-1.5"><Key c={RES_C} />Resolved</span>
          <span className="ml-auto inline-flex items-center gap-2 whitespace-nowrap text-[11px] text-[#64748B]">
            Open backlog history:
            {historyLoading ? <Skel h={10} w={60} /> : pts.length >= 2
              ? <Sparkline points={pts} width={96} height={22} label={`Open findings over the last ${pts.length} daily snapshots, latest ${pts[pts.length - 1]}`} />
              : <span className="italic text-[#94A3B8]">no daily snapshots yet</span>}
          </span>
        </div>
      </div>
    );
  }
  return (
    <Card title="Is it improving?" sub="Opened vs resolved · last 90 days" href="/vulnerabilities" cta="Open register" busy={busyOf(q)} className="xl:col-span-5"
      menu={flow ? <TileMenu entity="findings" filters={NEW(flow.from, flow.to)} title="Findings first detected in the last 90 days" /> : undefined}>
      {body}
    </Card>
  );
}

const SEV_INK_UP = '#9A3412';   // more new findings than the period before = worse (the High ink)
const fmtRange = (from: string, to: string) => {
  const d = (x: string) => { const [y, m, dd] = x.split('-').map(Number); return new Date(y, m - 1, dd).toLocaleDateString(undefined, { day: 'numeric', month: 'short' }); };
  return from === to ? `on ${d(from)}` : `${d(from)} – ${d(to)}`;
};
