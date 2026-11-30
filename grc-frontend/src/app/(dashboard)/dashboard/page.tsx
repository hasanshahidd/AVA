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
 */
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useScrollRestore } from '../helpdesk/_scroll';
import Link from 'next/link';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Activity, AlertTriangle, ArrowRight, Boxes, Bug, ClipboardCheck, Globe, Landmark, RefreshCw, ShieldAlert } from 'lucide-react';
import apiClient, { compliancePluginsApi, discoveryApi, riskPostureApi, type LicenseSummary } from '@/lib/api';
import { SCORECARD_QUERY_KEYS } from '@/components/dashboard/scorecard-query-keys';
import {
  BAND, BAND_ORDER, CARD_SHADOW, Card, Empty, Eyebrow, FONT, Figure, Key, Loading, Pill, Skel, T, Unavailable,
  alpha, nfmt, pctOf, plural, toBand, type Band,
} from './_components/kit';
import { FlowChart, Gauge, NEW_C, PartLegend, RES_C, Sparkline, StackBar, type Part, type Week } from './_components/charts';
import {
  AttackSurface, CisCompliance, CtemProgramme, InventoryHealth, LicenseCompliance, PenTest, RiskDrivers, TopAssets, VulnExposure, busyOf, isExternalAsset,
  type AssetsDash, type CisOverview, type Ctem, type Devices, type Easm, type ExecSummary, type Inventory, type Qs, type RiskDash,
} from './_components/lenses';
import { dnsName, externalUnitKey } from '@/lib/domains';
import { EXTRAS_KEYS, useHelpDeskKpis } from '@/lib/dashboardExtrasApi';
import { HelpDeskKpisLens } from './_components/HelpDeskKpisLens';
import { periodRange } from '@/lib/helpdeskPeriod';

type Trends = {
  buckets?: (string | { date: string })[];
  discovered?: (number | { count: number })[];
  resolved?: (number | { count: number })[];
  summary?: { total_discovered?: number; total_resolved?: number; mttr_days_within_window?: number | null };
};

// Keys shared with the module pages (same fetcher + payload) so their caches, refetches
// and invalidations (e.g. tuning risk weights) flow straight into this view.
const KEYS = {
  summary: ['exec-dashboard.summary'],
  trends: ['exec-dashboard.trends-90d'],
  history: ['exec-dashboard.vuln-open-history'],
  risk: ['risk-posture.dashboard'],
  inv: [...SCORECARD_QUERY_KEYS.assets],
  assets: ['exec-dashboard.assets'],
  cis: ['compliance-plugins.assets-overview'],
  easm: ['exec-dashboard.easm'],
  devices: ['disc-discovered-devices', 'all'],
  ctem: ['exec-dashboard.ctem'],
  licenses: ['licenses', 'summary'], // same key as the Licenses register's KPI strip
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
  const trends = useQuery<Trends>({ queryKey: KEYS.trends, queryFn: get('/vuln-management/dashboard/trends?period=90d'), retry: 1, ...shared });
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
  const licenses = useQuery<LicenseSummary>({ queryKey: KEYS.licenses, queryFn: get('/licenses/summary'), retry: 1, ...shared });
  // Same 30-day window as the Help Desk dashboard's default, so both show identical numbers.
  // Recomputed each render (cheap) so the window rolls over at midnight; the date-based key dedupes.
  const helpdesk = useHelpDeskKpis(shared, periodRange(30));
  const mine = [summary, trends, history, risk, inv, assets, cis, easm, devices, ctem, licenses, helpdesk];
  const fetching = mine.some((q) => q.isFetching);
  // Sources that failed on their last attempt (inventory's fetcher returns null instead of throwing).
  const failed = mine.filter((q) => q.isError).length + (inv.isSuccess && inv.data === null ? 1 : 0);

  const F = summary.data?.findings;
  const I = inv.data;
  const assetsN = I?.counts?.assets ?? assets.data?.total_assets ?? null;
  const openN = F?.open ?? I?.counts?.open_vulnerabilities ?? null;
  const critHigh = F ? F.by_severity.critical + F.by_severity.high : I?.attention_queue?.open_critical_high_vulns ?? null;

  /* 90-day flow: daily buckets → weeks ending today (the only always-real series). */
  const flow = useMemo(() => {
    const t = trends.data;
    if (!t?.buckets?.length) return null;
    const cnt = (x: unknown) => (typeof x === 'number' ? x : Number((x as { count?: number })?.count) || 0);
    const dates = t.buckets.map((b) => (typeof b === 'string' ? b : b?.date));
    const weeks: Week[] = [];
    for (let end = dates.length; end > 0; end -= 7) {
      const start = Math.max(0, end - 7);
      let added = 0, resolved = 0;
      for (let i = start; i < end; i++) { added += cnt(t.discovered?.[i]); resolved += cnt(t.resolved?.[i]); }
      weeks.unshift({ from: dates[start], to: dates[end - 1], added, resolved });
    }
    const added = t.summary?.total_discovered ?? weeks.reduce((s, w) => s + w.added, 0);
    const resolved = t.summary?.total_resolved ?? weeks.reduce((s, w) => s + w.resolved, 0);
    return { weeks, added, resolved, mttr: t.summary?.mttr_days_within_window ?? null };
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
    <div ref={rootRef} data-exec-dash className="mx-auto flex w-full max-w-[1950px] flex-col gap-3 pb-5 text-[#0F172A]" style={{ fontFamily: FONT, zoom: 0.8 /* one knob: page at 80% so a window shows more; max-w = 1560/0.8 */ }}>
      {/* Slightly greyer canvas on this page only, so the white cards lift off it. */}
      <style>{'main:has([data-exec-dash]){background:#EDF0F5}'}</style>
      <h1 className="sr-only">Performance — executive cyber posture</h1>

      {/* ── Executive summary ── */}
      <section aria-label="Executive summary" className={`flex flex-wrap items-center gap-x-6 gap-y-2 rounded-[14px] border border-[#E2E5EC] bg-white px-4 py-3 ${CARD_SHADOW}`} style={{ borderLeft: `3px solid ${T.base}` }}>
        <div className="min-w-0 flex-1 basis-[260px]">
          <Eyebrow>Executive summary</Eyebrow>
          <p className="m-0 mt-0.5 text-[13.5px] leading-[1.5] text-[#0F172A]" aria-live="polite">
            {summarySentence({ loading: inv.isLoading || summary.isLoading || trends.isLoading, assetsN, openN, critHigh, flow })}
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
        <PostureHero risk={risk} assetsN={assetsN} />
        <FlowCard q={trends} flow={flow} history={history.data?.series ?? null} historyLoading={history.isLoading} />
      </div>

      {/* ── KPI strip ── */}
      <nav aria-label="Key indicators" className="grid grid-cols-1 gap-2.5 min-[480px]:grid-cols-2 md:grid-cols-3 xl:grid-cols-7">
        <Kpi icon={<Boxes size={15} />} label="Assets under management" href="/assets" loading={inv.isLoading && assets.isLoading} busy={busyOf(inv, assets)}
          value={nfmt(assetsN)}
          sub={I?.attention_queue ? (I.attention_queue.assets_without_owner ? <Warn>{nfmt(I.attention_queue.assets_without_owner)} without an owner</Warn> : 'every asset has an owner') : 'in the IT asset inventory'} />
        <Kpi icon={<Bug size={15} />} label="Open critical & high" href="/vulnerabilities" loading={summary.isLoading && inv.isLoading} busy={busyOf(summary)}
          value={nfmt(critHigh)}
          sub={F ? `${nfmt(F.by_severity.critical)} critical · ${nfmt(F.by_severity.high)} high` : openN != null ? `of ${nfmt(openN)} open findings` : 'findings unavailable'} />
        <Kpi icon={<Globe size={15} />} label="Internet-exposed findings" href="/vulnerabilities" loading={summary.isLoading} busy={busyOf(summary)}
          value={F ? nfmt(F.internet_exposed) : '—'}
          sub={F ? (F.open ? `${pctOf(F.internet_exposed, F.open)}% of ${nfmt(F.open)} open findings` : 'no open findings') : 'unavailable'} />
        <Kpi icon={<ShieldAlert size={15} />} label="External posture grade" href="/asset-discovery" loading={easm.isLoading} busy={busyOf(easm)}
          value={easm.data?.summary?.graded ? (easm.data.summary.avg_grade ?? '—') : '—'}
          sub={easm.data?.summary?.graded
            ? `avg ${easm.data.summary.avg_score ?? '—'}/100 · ${nfmt(easm.data.summary.graded)} of ${nfmt(easm.data.summary.total)} hosts graded`
            : easm.data ? <Cta>No external scan yet · Run one</Cta> : 'unavailable'} />
        <Kpi icon={<Activity size={15} />} label="Severe & elevated risk" href="/risk-posture" loading={risk.isLoading} loadingNote="scoring assets…" busy={busyOf(risk)}
          value={risk.data?.summary ? nfmt((risk.data.summary.by_band.severe ?? 0) + (risk.data.summary.by_band.elevated ?? 0)) : '—'}
          sub={risk.data?.summary ? `${nfmt(risk.data.summary.by_band.severe ?? 0)} severe · ${nfmt(risk.data.summary.by_band.elevated ?? 0)} elevated of ${nfmt(risk.data.summary.asset_count)}` : 'unavailable'} />
        <Kpi icon={<ClipboardCheck size={15} />} label="CIS benchmark coverage" href="/assets?tab=cis" loading={cis.isLoading} busy={busyOf(cis)}
          value={cis.data?.totals?.scanned ? `${Math.round(cis.data.totals.avg_pass_rate)}%` : '—'}
          sub={cis.data?.totals
            ? (cis.data.totals.scanned ? `pass rate · ${nfmt(cis.data.totals.scanned)} of ${nfmt(cis.data.totals.assets)} assets scanned` : <Cta>No CIS scan yet · Run a CIS scan</Cta>)
            : 'unavailable'} />
        <Kpi icon={<Landmark size={15} />} label="PCI-scoped assets" href="/assets?tab=inventory&pci=1" loading={inv.isLoading} busy={busyOf(inv)}
          value={I ? nfmt((I.counts as any)?.cde_scoped ?? 0) : '—'}
          sub={I ? (assetsN ? `marked PCI of ${nfmt(assetsN)} assets` : 'no assets yet') : 'unavailable'} />
      </nav>

      {/* ── Module lenses ──
         Every 12-col row sums to 12 (no empty cell): row 1 = the four vuln tiles (their own
         full-width sub-grid); row 2 = Most-exposed (8) + Attack-surface (4); row 3 = the three
         mid cards (4·3); row 4 = CIS (6) + CTEM (6); row 5 = Help Desk (12; hidden for viewers
         without Help Desk access); row 6 = Software licenses (12, its own four-part band). Rows STRETCH (equal heights, common
         baseline, no hole beside a short card) and each Card body is a flex column its content
         fills — lists spread, tables grow, empty / loading / error states centre in the full
         height — so there is no white card bottom either, in any state. */}
      <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-12">
        <VulnExposure q={summary} />
        <TopAssets q={summary} risk={risk} />
        <AttackSurface devices={devices} easm={easm} />
        <InventoryHealth inv={inv} assets={assets} />
        <RiskDrivers risk={risk} />
        <PenTest q={summary} />
        <CisCompliance q={cis} />
        <CtemProgramme q={ctem} />
        <HelpDeskKpisLens q={helpdesk} hideIfNoAccess className="md:col-span-2 xl:col-span-12" />
        <LicenseCompliance q={licenses} />
      </div>
    </div>
  );
}

/* ---------- executive sentence (plain template over live numbers) ---------- */
function summarySentence({ loading, assetsN, openN, critHigh, flow }: {
  loading: boolean; assetsN: number | null; openN: number | null; critHigh: number | null;
  flow: { added: number; resolved: number } | null;
}): ReactNode {
  if (loading) return <Skel h={16} w="80%" className="my-1" />;
  if (critHigh == null && openN == null) return 'Live posture data is unavailable right now — module cards below show what did load.';
  const B = ({ children }: { children: ReactNode }) => <b className="font-semibold">{children}</b>;
  const across = assetsN != null ? <> across <B>{nfmt(assetsN)}</B> assets</> : null;
  const lead = critHigh ? <><B>{nfmt(critHigh)}</B> critical or high {critHigh === 1 ? 'finding is' : 'findings are'} open{across}</> : <>No critical or high findings are open{across}</>;
  let trend: ReactNode = null;
  if (flow) {
    const { added, resolved } = flow;
    trend = !added && !resolved ? <>; none opened or resolved in 90 days</>
      : !resolved ? <>; <B>none</B> resolved in 90 days ({nfmt(added)} new)</>
        : resolved >= added ? <>; backlog down <B>{nfmt(resolved - added)}</B> in 90 days ({nfmt(resolved)} resolved vs {nfmt(added)} new)</>
          : <>; backlog up <B>{nfmt(added - resolved)}</B> in 90 days ({nfmt(added)} new vs {nfmt(resolved)} resolved)</>;
  }
  return <>{lead}{trend}.</>;
}

/* ---------- KPI tile ---------- */
const Warn = ({ children }: { children: ReactNode }) => (
  <span className="inline-flex items-center gap-1"><AlertTriangle size={12} aria-hidden style={{ color: T.warning }} />{children}</span>
);
const Cta = ({ children }: { children: ReactNode }) => <span className="font-semibold text-[#005B96]">{children} →</span>;

function Kpi({ icon, label, value, sub, href, loading, loadingNote, busy }: {
  icon: ReactNode; label: string; value: ReactNode; sub: ReactNode; href: string; loading?: boolean; loadingNote?: string; busy?: boolean;
}) {
  return (
    <Link href={href} aria-busy={busy || undefined} className={`group relative flex min-w-0 flex-col rounded-[12px] border border-[#E2E5EC] bg-white px-3 py-2.5 ${CARD_SHADOW} transition hover:-translate-y-px hover:border-[#C7D2E4] hover:shadow-[0_8px_22px_rgba(16,24,40,.12)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#005B96]`}>
      <span className="flex items-center gap-2 text-[11.5px] font-medium text-[#64748B]">
        <span aria-hidden className="grid h-[26px] w-[26px] shrink-0 place-items-center rounded-[8px]" style={{ background: alpha(T.base, 0.08), color: T.base }}>{icon}</span>
        {/* two-line slot: 1- and 2-line labels keep every tile's value on the same baseline
            (the corner arrow is out of flow so the label keeps its width at 1366px) */}
        <span className="flex min-h-[29px] min-w-0 flex-1 items-center pr-3 leading-[1.25]">{label}</span>
      </span>
      <ArrowRight size={13} aria-hidden className="absolute right-2.5 top-3 text-[#CBD5E1] transition group-hover:translate-x-0.5 group-hover:text-[#64748B]" />
      {loading ? (
        <span className="mt-2.5 flex flex-col gap-1.5"><Skel h={24} w="45%" /><span className="text-[11px] text-[#94A3B8]">{loadingNote ?? 'loading…'}</span></span>
      ) : (
        <span className={`flex flex-col transition-opacity duration-200 ${busy ? 'opacity-50' : ''}`}>
          <span className="mt-1.5 text-[22px] font-semibold leading-[1.1] text-[#0F172A]">{value}</span>
          <span className="mt-1 text-[11.5px] leading-[1.4] text-[#64748B]">{sub}</span>
        </span>
      )}
    </Link>
  );
}

/* ---------- hero: risk posture ---------- */
function PostureHero({ risk, assetsN }: { risk: Qs<RiskDash>; assetsN: number | null }) {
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
    const top = d.assets.filter((a) => a.score != null).sort((a, b) => (b.score as number) - (a.score as number)).slice(0, 4);
    return { ext: extUnits.size, extHosts, extAvg, int: int.length, intAvg: avg(int), top };
  }, [d]);
  const band: Band = toBand(null, s?.avg_score);
  const tone = BAND[band];
  const parts: Part[] = BAND_ORDER.map((k) => ({ key: k, label: BAND[k].label, n: s?.by_band?.[k] ?? 0, c: BAND[k].c }));
  if (s?.by_band?.unknown) parts.push({ key: 'unknown', label: 'Unscored', n: s.by_band.unknown, c: BAND.unknown.c });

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
            <span className="text-[30px] font-semibold leading-none text-[#0F172A]">{s.avg_score.toFixed(1)}</span>
            <span className="mt-1 text-[10.5px] text-[#94A3B8]">avg risk / 100</span>
          </div>
        </div>
        <div className="mt-1 flex items-center gap-2"><Pill tone={tone} /><span className="text-[11.5px] text-[#64748B]">{tone.desc}</span></div>
        {x && (
          <p className="m-0 mt-2 text-center text-[11px] leading-[1.5] text-[#64748B]">
            External {nfmt(x.ext)}{x.extHosts > x.ext ? ` · ${nfmt(x.extHosts)} hosts` : ''} · avg {x.extAvg == null ? '—' : x.extAvg.toFixed(1)}<br />Internal {nfmt(x.int)} · avg {x.intAvg == null ? '—' : x.intAvg.toFixed(1)}
          </p>
        )}
      </div>
      <div className="flex min-w-0 flex-1 basis-[250px] flex-col">
        <div className="mb-2 flex items-baseline justify-between gap-2"><Eyebrow>Assets by risk band</Eyebrow><span className="text-[11.5px] text-[#64748B]">{nfmt(s.scored_count)} of {nfmt(s.asset_count)} scored</span></div>
        <StackBar parts={parts} label="Assets by risk band" height={14} />
        <div className="mt-2.5"><PartLegend parts={parts} total={s.asset_count} cols={2} /></div>
        {x && x.top.length > 0 && (
          <div className="mt-auto pt-4">
            <Eyebrow className="mb-1.5">Highest risk</Eyebrow>
            <ol className="m-0 flex list-none flex-col p-0">
              {x.top.map((a) => {
                const b = BAND[toBand(a.band?.label, a.score)];
                return (
                  <li key={a.id}>
                    <Link href={`/risk-posture/asset/${a.id}`} className="flex items-center gap-2.5 rounded-[8px] px-1.5 py-[5px] text-[12px] hover:bg-[#F6F7FB]">
                      <span className="min-w-0 flex-1 truncate font-medium text-[#0F172A]" title={a.name}>{a.name}</span>
                      <span className="shrink-0 text-[10.5px] font-medium uppercase tracking-[.04em] text-[#94A3B8]">{isExternalAsset(a) ? 'External' : 'Internal'}</span>
                      <b className="w-[34px] shrink-0 text-right font-semibold tabular-nums text-[#0F172A]">{(a.score as number).toFixed(1)}</b>
                      <span className="w-[74px] shrink-0 text-right"><Pill tone={b} /></span>
                    </Link>
                  </li>
                );
              })}
            </ol>
          </div>
        )}
      </div>
    </div>
  );
  return (
    <Card title="Risk posture" sub="Mean asset risk · 0–100, higher is worse" href="/risk-posture" cta="Open Risk Posture" busy={busyOf(risk)} className="xl:col-span-7">
      {body}
    </Card>
  );
}

/* ---------- hero: is it improving? ---------- */
function FlowCard({ q, flow, history, historyLoading }: {
  q: Qs<Trends>; flow: { weeks: Week[]; added: number; resolved: number; mttr: number | null } | null;
  history: { date: string; value: number }[] | null; historyLoading: boolean;
}) {
  const pts = (history ?? []).map((p) => Number(p.value)).filter((n) => Number.isFinite(n));
  let body: ReactNode;
  if (q.isLoading) body = <Loading rows={6} />;
  else if (!flow) body = <Unavailable what="Finding trend" href="/vulnerabilities" />;
  else body = (
    <div className="flex flex-1 flex-col">
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Figure label="New" value={nfmt(flow.added)} sub="first detected" />
        <Figure label="Resolved" value={nfmt(flow.resolved)} sub="closed" />
        <Figure label="Net change" value={`${flow.added - flow.resolved > 0 ? '+' : ''}${nfmt(flow.added - flow.resolved)}`} sub="open backlog" />
        <Figure label="MTTR" value={flow.mttr == null ? '—' : `${Math.round(flow.mttr)}d`} sub={flow.mttr == null ? 'none resolved' : 'mean time to fix'} />
      </div>
      <FlowChart weeks={flow.weeks} />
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
  return (
    <Card title="Is it improving?" sub="Opened vs resolved · last 90 days" href="/vulnerabilities" cta="Open register" busy={busyOf(q)} className="xl:col-span-5">
      {body}
    </Card>
  );
}
