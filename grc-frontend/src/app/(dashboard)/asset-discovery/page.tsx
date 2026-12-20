'use client';

/**
 * IT Asset Discovery — the real, wired screen.
 *
 * Replaces the former static design mock. Every number, row and action here is
 * backed by the /discovery API: campaigns + scopes, scheduled/manual runs, the
 * resolution inbox, and the encrypted credential store that powers authenticated
 * deep-collection (OS / software / antivirus on discovered hosts).
 */
import { useState, useEffect, useRef, Fragment } from 'react';
import Link from 'next/link';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import {
  Radar, Inbox, Network, History, Play, Plus, Trash2, X,
  ShieldCheck, RefreshCw, Check, Plug, Pencil,
} from 'lucide-react';
import { DB_LOGIN_KINDS, EditDbLogin, type DbLogin } from '@/components/assets/EditDbLogin';
import apiClient, { discoveryApi } from '@/lib/api';
import { useToast } from '@/components/ui/ToastProvider';
import { useTabParam } from '@/lib/useTabParam';
import { Drill, FilterChips, SavedViews, SmartSearch, merge, updateUrl, usePageFilters, useUrlSmartSearch, type Filters } from '@/components/interactive';
import { writeNs } from '@/lib/interactive/filters';
import { useUrlFilters } from '@/lib/interactive/useUrlFilters';
import { HOST_VIEWS, applyHostFilters, credInv, hostValueLabel, hostValues, isExternalHost, subnetOf } from '@/lib/interactive/entities/hosts';
import { obsKind, setObsTierRule } from '@/lib/interactive/entities/discoveryObservations';
import ConnectWizardPage, { PLATFORMS, PLATFORM_GROUPS, type Platform } from '../admin/integrations/connect/page';
import AgentLibrary from '../admin/agents/_library';
import { usePermissions } from '@/hooks/usePermissions';
import '../assets/_suite/asset-suite.css';
import './discovery-antimetal.css';
import './discovery-command.css';

// Tabs are kept. Only Campaigns + host logins + Connectors are consolidated
// into ONE "Discover → Connect" tab, shown as a numbered pipeline inside it.
// Overview, Inbox and Scan history stay as their own separate tabs.
// 'score' (the standalone attack-surface scorecard) was removed — external
// assets and their hygiene grade live in the IT Asset Inventory and on the
// asset's own Overview, not in a separate Discovery page.
type Tab = 'overview' | 'discover' | 'connections' | 'inbox' | 'runs';

const TABS: { id: Tab; label: string }[] = [
  { id: 'overview',    label: 'Overview' },
  { id: 'discover',    label: 'Discovery' },
  { id: 'runs',        label: 'Scan history' },
  { id: 'connections', label: 'Connections' },
  { id: 'inbox',       label: 'Review queue' },
];

/* ─── shared bits ──────────────────────────────────────────────────── */

// Live view of the credential sweep. Without this the operator clicks "try my
// login on 18 devices" and gets one line of text, then silence — no way to tell
// running from finished from crashed. Polls while work is in flight and keeps
// showing the result once it stops.
function SweepProgress({ active, onIdle }: { active: boolean; onIdle?: () => void }) {
  const p = useQuery({
    queryKey: ['disc-connect-progress'],
    queryFn: async () => (await discoveryApi.connectProgress()).data as any,
    // Always enabled, and paced by what the SERVER says is running — not by
    // local state. Two bugs came from the old `enabled: active` version:
    //  1. React Query pauses refetchInterval when the tab loses focus, so
    //     looking away froze the counter mid-sweep and it never resumed —
    //     the numbers only moved again after a manual refresh.
    //  2. After any page reload `active` is false, so a sweep still running
    //     server-side showed nothing at all.
    // Polling the server's own `running` flag fixes both, and survives a
    // refresh. The endpoint is an in-memory dict read — cheap to poll.
    refetchInterval: (q: any) => ((q?.state?.data?.running || active) ? 1500 : false),
    refetchIntervalInBackground: true,
  });
  const s = p.data;
  useEffect(() => { if (s && !s.running && s.total > 0) onIdle?.(); }, [s?.running, s?.total]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!s || !s.total) return null;
  const pct = s.percent ?? 0;
  return (
    <div style={{ marginTop: 12, padding: '12px 14px', border: '1px solid var(--as-border)', borderRadius: 10, background: 'var(--as-subtle)' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', gap: 10, flexWrap: 'wrap' }}>
        <strong style={{ fontSize: 12.5, color: 'var(--as-ink)' }}>
          {s.running ? 'Trying your login…' : s.error ? 'Discovery stopped' : 'Finished'}
        </strong>
        <span className="as-mono" style={{ fontSize: 12, color: 'var(--as-secondary)' }}>
          {s.done} / {s.total}
        </span>
      </div>
      <div style={{ height: 6, borderRadius: 3, background: 'var(--as-track, #e5e7eb)', marginTop: 8, overflow: 'hidden' }}>
        <div style={{ width: `${pct}%`, height: '100%', background: s.error ? 'var(--as-danger-text)' : 'var(--as-green)', transition: 'width .4s ease' }} />
      </div>
      <div style={{ display: 'flex', gap: 14, marginTop: 9, fontSize: 12, flexWrap: 'wrap' }}>
        <span style={{ color: 'var(--as-good)' }}><strong>{s.connected}</strong> connected</span>
        <span style={{ color: 'var(--as-danger-text)' }}><strong>{s.rejected}</strong> rejected the login</span>
        {s.unreachable > 0 && (
          <span style={{ color: 'var(--as-blue)' }} title="The host answered network discovery, but WinRM/SSH is not listening — the login was never tested">
            <strong>{s.unreachable}</strong> service not reachable
          </span>
        )}
        {s.no_login > 0 && (
          <span style={{ color: 'var(--as-blue)' }} title="No saved login of the right kind covers these devices">
            <strong>{s.no_login}</strong> no login for their type
          </span>
        )}
        {s.unknown_type > 0 && (
          <span style={{ color: 'var(--as-faint)' }} title="Network discovery saw no Windows or Linux port, so no login type applies">
            <strong>{s.unknown_type}</strong> type unknown
          </span>
        )}
        {s.running && s.current && (
          <span style={{ color: 'var(--as-faint)' }}>now: <span className="as-mono">{s.current}</span></span>
        )}
      </div>
      {s.error && <div style={{ fontSize: 12, color: 'var(--as-danger-text)', marginTop: 7 }}>{s.error}</div>}
      {!s.running && !s.error && (
        <div style={{ fontSize: 11.5, color: 'var(--as-faint)', marginTop: 7 }}>
          {s.connected > 0
            ? <>The {s.connected} that accepted it were scanned in depth and are now in IT Asset Inventory.</>
            : <>Nothing accepted this login. Check the Status column for each device&apos;s reason — a local account only works on the machine it exists on.</>}
          {s.no_login > 0 && <> {s.no_login} device{s.no_login === 1 ? '' : 's'} were never tried because no login of their type covers them — add one and run this again.</>}
          {s.unreachable > 0 && <> {s.unreachable} answered network discovery but had no WinRM/SSH service listening — that is not a password problem: enable remote management on those machines, or onboard them with an agent.</>}
        </div>
      )}
    </div>
  );
}

function fmt(ts?: string | null): string {
  if (!ts) return '—';
  const d = new Date(ts);
  if (isNaN(d.getTime())) return '—';
  return d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
}

function everySeconds(s?: number | null): string {
  if (!s) return 'Manual only';
  if (s % 86400 === 0) return `Every ${s / 86400}d`;
  if (s % 3600 === 0) return `Every ${s / 3600}h`;
  if (s % 60 === 0) return `Every ${s / 60}m`;
  return `Every ${s}s`;
}

const STATUS_TONE: Record<string, { c: string; bg: string }> = {
  succeeded: { c: 'var(--as-good)', bg: 'var(--as-good-bg)' },
  running:   { c: 'var(--as-blue)', bg: 'var(--as-blue-bg)' },
  queued:    { c: 'var(--as-slate)', bg: 'var(--as-slate-bg)' },
  failed:    { c: 'var(--as-danger-text)', bg: 'var(--as-danger-bg)' },
  cancelled: { c: 'var(--as-muted)', bg: 'var(--as-track)' },
};

function StatusPill({ status }: { status: string }) {
  const t = STATUS_TONE[status] || STATUS_TONE.queued;
  return <span className="as-pill" style={{ background: t.bg, color: t.c, textTransform: 'capitalize' }}>{status}</span>;
}

function SectionHead({ title, note, right }: { title: string; note?: string; right?: React.ReactNode }) {
  return (
    <div style={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', gap: 12, marginBottom: 14 }}>
      <div>
        <div style={{ fontSize: 15, fontWeight: 700, color: 'var(--as-ink)' }}>{title}</div>
        {note && <div style={{ fontSize: 12.5, color: 'var(--as-faint)', marginTop: 2, maxWidth: 620 }}>{note}</div>}
      </div>
      {right}
    </div>
  );
}

function Empty({ text, hint }: { text: string; hint?: string }) {
  return (
    <div style={{ padding: '30px 18px', textAlign: 'center', border: '1px dashed var(--as-border)', borderRadius: 12, background: 'var(--as-subtle)' }}>
      <div style={{ fontSize: 13.5, color: 'var(--as-muted)', fontWeight: 500 }}>{text}</div>
      {hint && <div style={{ fontSize: 12, color: 'var(--as-faint)', marginTop: 5 }}>{hint}</div>}
    </div>
  );
}

const th: React.CSSProperties = {
  textAlign: 'left', padding: '9px 12px', fontSize: 10.5, letterSpacing: '.5px',
  textTransform: 'uppercase', color: 'var(--as-muted)', fontWeight: 600,
  background: 'var(--as-subtle)', borderBottom: '1px solid var(--as-border)', whiteSpace: 'nowrap',
};
const td: React.CSSProperties = { padding: '9px 12px', borderBottom: '1px solid var(--as-row)', color: 'var(--as-secondary)', verticalAlign: 'top' };

/* ─── Overview ─────────────────────────────────────────────────────── */

/* Live discovery radar — ported verbatim from the antimetal mockup canvas loop. */
function Overview({ go }: { go: (t?: string) => void }) {
  const campaigns = useQuery({ queryKey: ['disc-campaigns'], queryFn: async () => (await discoveryApi.listCampaigns()).data.campaigns as any[] });
  // Pull enough run history that EVERY campaign's latest run is present — a small
  // slice made coverage/observed undercount once runs scrolled past the window.
  const runs = useQuery({ queryKey: ['disc-runs'], queryFn: async () => (await discoveryApi.listRuns(undefined, 200)).data.runs as any[] });
  const inbox = useQuery({ queryKey: ['disc-inbox'], queryFn: async () => (await discoveryApi.inbox('open')).data.observations as any[] });
  const radarDevQ = useQuery({ queryKey: ['disc-discovered-devices', 'all'], queryFn: async () => (await discoveryApi.discoveredDevices()).data as any });
  // Authoritative managed-estate composition — the SAME source the IT Asset
  // Inventory Overview uses, so external/internal counts match what the operator
  // sees there (the discovered-devices feed classifies external differently).
  // The page search and Filters (?pf.*, hosts facets) narrow the devices; the managed-estate numbers then count the
  // assets those devices became (POST /estate-overview with their ids). Runs, scopes and the review inbox are not
  // devices: they say so while a filter is on.
  const pf = usePageFilters();
  const rawDevices: any[] = radarDevQ.data?.devices ?? [];
  const allDevices: any[] = pf.active ? applyHostFilters(rawDevices, pf.filters) : rawDevices;
  const assetIds: number[] | undefined = pf.active ? Array.from(new Set(allDevices.map((d) => d.asset_id).filter((x): x is number => !!x))) : undefined;
  const idF: Filters = assetIds ? { id: assetIds.join(',') || '0' } : {};
  const estateQ = useQuery({
    queryKey: ['assets', 'estate-overview', ...(assetIds ? [assetIds] : [])], enabled: !pf.active || radarDevQ.isSuccess,
    queryFn: async () => (assetIds ? await apiClient.post('/estate-overview', { ids: assetIds }) : await apiClient.get('/estate-overview')).data as any,
  });
  const NF = ({ what, why }: { what: string; why: string }) => (pf.active ? <span data-not-filtered={what} title={`Not filtered by the page search and filters: ${why}`} style={{ fontSize: 10.5, fontWeight: 500, color: '#94A3B8', marginLeft: 6, whiteSpace: 'nowrap' }}>not filtered: {what}</span> : null);

  const camps = campaigns.data ?? [];
  const runList = runs.data ?? [];
  const inboxRows = inbox.data ?? [];
  const inboxCount = inboxRows.length;
  const active = camps.filter((c) => c.is_active && c.schedule_seconds).length;
  const lastRun = runList[0];

  // Split runs/campaigns by method so the two surfaces (owned-LAN sweep vs external EASM) read apart.
  const methodOf = (r: any) => camps.find((c) => c.id === r.campaign_id)?.method || 'network';
  const netRuns = runList.filter((r) => methodOf(r) !== 'external');
  const easmRuns = runList.filter((r) => methodOf(r) === 'external');
  const netCamps = camps.filter((c) => c.method !== 'external');
  const easmCamps = camps.filter((c) => c.method === 'external');

  // 4-week cadence, from real run history, split by method.
  const nowMs = Date.now();
  const weeks = [3, 2, 1, 0].map((w) => {
    const hi = nowMs - w * 7 * 864e5, lo = hi - 7 * 864e5;
    const inWk = (r: any) => { const t = new Date(r.finished_at || r.created_at).getTime(); return t > lo && t <= hi; };
    return { label: `W${4 - w}`, net: netRuns.filter((r) => r.status === 'succeeded' && inWk(r)).length, easm: easmRuns.filter((r) => r.status === 'succeeded' && inWk(r)).length };
  });
  const wkMax = Math.max(1, ...weeks.map((w) => w.net + w.easm));

  // Faithful port of the antimetal command-center Overview, wired to real data.
  const scopeText = (c: any) => {
    if (!c) return '—';
    if (Array.isArray(c.scopes) && c.scopes.length) return c.scopes.map((z: any) => (z.exclude ? '−' : '') + (z.value ?? '')).filter(Boolean).join(', ');
    if (Array.isArray(c.applies_to_cidrs) && c.applies_to_cidrs.length) return c.applies_to_cidrs.join(', ');
    return '—';
  };
  const netRun = netRuns[0], easmRun = easmRuns[0];
  const netScope = netCamps[0], easmScope = easmCamps[0];
  // "Observed entities" = the cumulative distinct-device backlog (deduped across
  // all runs), NOT the latest run's hosts_seen — a partial re-run or an in-progress
  // scan would otherwise collapse the whole estate to one run's count (the "reports
  // 1 entity" bug). Split internal vs external by discovery source.
  const easmSeen = allDevices.filter(isExternalHost).length;
  const netSeen = allDevices.length - easmSeen;
  // Subnet heat: internal devices per /24 (the hosts entity's own `subnet` rule), so the cells add up to netSeen.
  const subnetCount = new Map<string, number>();
  allDevices.filter((d) => !isExternalHost(d)).forEach((d) => { const k = subnetOf(d); subnetCount.set(k, (subnetCount.get(k) ?? 0) + 1); });
  const subnetCells = Array.from(subnetCount.entries()).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], undefined, { numeric: true }));
  const subnetMax = Math.max(1, ...subnetCells.map(([, n]) => n));
  const observed = allDevices.length;
  const linkedTotal = allDevices.filter((d: any) => d.in_inventory).length;
  const linkage = observed ? Math.round((linkedTotal / observed) * 100) : 0;
  // Managed estate (authoritative, matches the IT Asset Inventory Overview).
  const estate = estateQ.data ?? {};
  const estHosts = Number(estate.total ?? 0);
  const estAssets = Number(estate.rolled_total ?? 0);
  const estExt = Number(estate.external?.total ?? 0);
  const estInt = Number(estate.internal?.total ?? 0);
  const covered = camps.filter((c) => runList.some((r) => r.campaign_id === c.id && r.status === 'succeeded')).length;
  const coverage = camps.length ? Math.round((covered / camps.length) * 100) : 0;
  // network status composition (real): connected vs awaiting-login vs evidence-only
  // All four on the SAME basis as "Hosts seen" (internal devices of the backlog), so they add up and each
  // one opens its devices. They used to mix the latest run's observation counts into the backlog total,
  // and "Need review" printed the awaiting-login number.
  const internalDevs = allDevices.filter((d) => !isExternalHost(d));
  const netConn = internalDevs.filter(credInv).length;
  const netWait = internalDevs.filter(HOST_VIEWS.login).length;
  const netReview = internalDevs.filter((d) => !d.in_inventory && d.resolution === 'review').length;
  const netEvid = Math.max(0, netSeen - netConn - netWait);
  const F_CONN = { side: 'internal', managed: '1' }, F_WAIT = { side: 'internal', view: 'login' }, F_EVID = { side: 'internal', managed: '0', view: '!login' };
  const compTot = Math.max(1, netConn + netWait + netEvid);
  // attention queue: aggregate the real inbox by kind so it reads like the mockup's category rows
  const attnGroups: [string, number][] = (() => {
    const g: Record<string, number> = {};
    inboxRows.forEach((o: any) => { const k = obsKind(o); g[k] = (g[k] || 0) + 1; });
    return Object.entries(g).sort((a, b) => b[1] - a[1]).slice(0, 3);
  })();
  const sevClass = (n: number) => (n >= 5 ? 'high' : n >= 2 ? 'medium' : 'low');

  const KPIS = [
    { span: 'Observed entities', b: <H hit n={observed} label="Observed entities" />, em: 'live', emC: 'up', cap: <><H f={{ side: 'internal' }} n={netSeen} label="Internal hosts" /> internal hosts · <H f={{ side: 'external' }} n={easmSeen} label="Public hostnames" /> public hostnames</>, risk: false },
    { span: <>Coverage freshness<NF what="scopes" why="this counts discovery scopes and their runs, which have no host fields." /></>, go: 'discover', b: coverage + '%', em: coverage >= 80 ? 'Healthy' : 'Watch', emC: coverage >= 80 ? 'up' : 'risk', cap: `${covered} of ${camps.length} scopes scanned in policy`, risk: coverage < 80 },
    { span: 'Inventory linkage', b: <H hit f={{ in_inventory: '1' }} n={linkedTotal} label="Discovered devices already in the inventory">{linkage}%</H>, em: <><H f={{ in_inventory: '1' }} n={linkedTotal} label="Already an inventory asset" /> linked</>, emC: 'neutral', cap: <><O f={{ inbox: 'open' }} n={inboxCount} label="Observations awaiting a decision" /> findings still need a decision</>, risk: false },
    { span: <>Exposure changes<NF what="review inbox" why="this counts observations waiting for a decision; they are not resolved to a device yet, so host fields cannot apply." /></>, b: <O hit f={{ inbox: 'open' }} n={inboxCount} label="Observations awaiting a decision" />, em: inboxCount ? 'Review' : 'Clear', emC: inboxCount ? 'risk' : 'up', cap: <><H f={F_WAIT} n={netWait} label="Internal hosts awaiting a login" /> awaiting login · <H f={{ side: 'external' }} n={easmSeen} label="Public hostnames" /> public hostnames</>, risk: !!inboxCount },
  ];
  const SPARKS = [
    'M0,22 20,20 40,15 60,16 80,10 100,8 120,4',
    'M0,9 20,8 40,10 60,6 80,8 100,5 120,6',
    'M0,20 20,18 40,18 60,13 80,12 100,9 120,7',
    'M0,17 20,18 40,16 60,17 80,15 100,7 120,11',
  ];

  return (
    <div className="disc-cc">
      {/* command header — full width */}
      <div className="ovtop">
        <div>
          <span className="eyebrow">Command center</span>
          <h2>Discovery posture</h2>
        </div>
        <div className="actions">
          <select className="select" defaultValue="Last 30 days"><option>Last 30 days</option><option>Last 7 days</option><option>Today</option></select>
          <button className="btn btn-secondary" onClick={() => runs.refetch()}>↻ Refresh</button>
          <button className="btn btn-primary" onClick={() => go('discover')}>+ Start discovery</button>
        </div>
      </div>
      {/* KPIs (left) · live radar (right) — equal height */}
      <div className="ovhero">
        <div className="ovhero-l">
          <section className="command-kpis">
            {KPIS.map((k, i) => (
              <article key={i} className="ix-hit" {...((k as any).go ? { role: 'button', tabIndex: 0, title: 'Open the discovery scopes', onClick: () => go((k as any).go), onKeyDown: (e: React.KeyboardEvent) => { if (e.key === 'Enter') go((k as any).go); } } : {})}>
                <span>{k.span}</span>
                <div><b>{k.b}</b><em className={k.emC}>{k.em}</em></div>
                <svg className={'spark' + (k.risk ? ' risk' : '')} viewBox="0 0 120 26" preserveAspectRatio="none">
                  <path className="area" d={SPARKS[i] + ' L120,26 0,26Z'} /><path d={SPARKS[i]} />
                </svg>
                <small>{k.cap}</small>
              </article>
            ))}
          </section>
        </div>
        <div className="ovhero-r">
          <div className="radar-card estate-card">
            <div className="rc-head"><span className="estate-eyebrow">Managed estate</span><code><H entity="assets" f={{ scope: 'all', ...idF }} n={estHosts} label="Inventory hosts" /> hosts · <H entity="assets" f={{ scope: 'all', rollup: '1', ...idF }} n={estAssets} label="Inventory assets" /> assets</code></div>
            <div className="estate">
              {([
                { label: 'External hosts', n: estExt, cls: 'bar-easm', side: 'external' },
                { label: 'Internal hosts', n: estInt, cls: 'bar-net', side: 'internal' },
              ] as { label: string; n: number; cls: string; side: string }[]).map((r) => (
                <div className="estate-row ix-hit" key={r.label}>
                  <div className="estate-top"><span>{r.label}</span><b><H hit entity="assets" f={{ scope: 'all', side: r.side, ...idF }} n={r.n} label={r.label} /></b></div>
                  <div className="estate-track"><i className={r.cls} style={{ width: `${estHosts ? Math.max(r.n > 0 ? 4 : 0, Math.round((r.n / estHosts) * 100)) : 0}%` }}></i></div>
                </div>
              ))}
              <div className="estate-row ix-hit">
                <div className="estate-top"><span>Onboarded from discovery</span><b><H hit f={{ in_inventory: '1' }} n={linkedTotal} label="Onboarded from discovery" /><em>{linkage}%</em></b></div>
                <div className="estate-track"><i className="bar-linked" style={{ width: `${observed ? Math.max(linkedTotal > 0 ? 4 : 0, Math.round((linkedTotal / observed) * 100)) : 0}%` }}></i></div>
              </div>
              <div className="estate-row ix-hit">
                <div className="estate-top"><span>Awaiting a decision<NF what="review inbox" why="these are observations waiting for a decision, not resolved devices, so host fields cannot apply." /></span><b><O hit f={{ inbox: 'open' }} n={inboxCount} label="Observations awaiting a decision" /></b></div>
                <div className="estate-track"><i className="bar-wait" style={{ width: `${observed ? Math.max(inboxCount > 0 ? 4 : 0, Math.round((inboxCount / observed) * 100)) : 0}%` }}></i></div>
              </div>
            </div>
            <div className="rc-foot"><b><H n={observed} label="Discovered devices" /></b> discovered across this estate · <a role="button" tabIndex={0} title={`${covered} of ${camps.length} scopes scanned — open the scopes`} style={{ cursor: 'pointer', color: 'inherit' }} onClick={() => go('discover')} onKeyDown={(e) => { if (e.key === 'Enter') go('discover'); }}><b>{coverage}%</b> scope coverage</a></div>
          </div>
        </div>
      </div>

      {/* two discovery surfaces */}
      <section className="surface-grid">
        <article className="surface-card surface-network">
          <header>
            <div><span className="surface-label"><i></i> INTERNAL DISCOVERY</span><h3>Network discovery</h3><p>Owned CIDR ranges, devices, services and authenticated enrichment.</p></div>
            <button className="btn btn-sm btn-secondary" onClick={() => go('discover')}>Open network</button>
          </header>
          {!netScope ? <Empty text="No network campaign yet." hint="Create one in Discover → Connect." /> : (<>
            <div className="surface-scope" role="button" tabIndex={0} title="Open this scope in Discovery" style={{ cursor: 'pointer' }} onClick={() => go('discover')} onKeyDown={(e) => { if (e.key === 'Enter') go('discover'); }}>
              <div><span>Active scope</span><b>{netScope.name || netScope.label || 'Network discovery'}</b><code>{scopeText(netScope)}</code></div>
              <div className="run-state"><i></i><span>{netRun ? `Latest run ${netRun.status}` : 'Never run'}<small>{netRun ? fmt(netRun.finished_at || netRun.created_at) : '—'}</small></span></div>
            </div>
            <div className="surface-numbers">
              <div className="ix-hit"><b><H hit f={{ side: 'internal' }} n={netSeen} label="Internal hosts seen" /></b><span>Hosts seen</span></div>
              <div className="ix-hit"><b><H hit f={F_EVID} n={netEvid} label="Evidence-only internal hosts" /></b><span>Evidence-only</span></div>
              <div className="ix-hit"><b><H hit f={F_CONN} n={netConn} label="Connected (credential-managed) internal hosts" /></b><span>Connected</span></div>
              <div className="ix-hit"><b style={{ color: 'var(--amber)' }}><H hit f={{ side: 'internal', status: 'review' }} n={netReview} label="Internal hosts that need review" /></b><span>Need review</span></div>
            </div>
            <div className="composition">
              <div className="composition-label"><span>Status composition</span><small><H f={{ side: 'internal' }} n={netSeen} label="Internal hosts seen" /> total</small></div>
              <div className="segments">
                <Drill as="i" variant="mark" entity="hosts" filters={F_CONN} count={netConn} label="Connected internal hosts" className="seg-connected" style={{ width: `${(netConn / compTot) * 100}%` }} />
                <Drill as="i" variant="mark" entity="hosts" filters={F_WAIT} count={netWait} label="Internal hosts awaiting a login" className="seg-review" style={{ width: `${(netWait / compTot) * 100}%` }} />
                <Drill as="i" variant="mark" entity="hosts" filters={F_EVID} count={netEvid} label="Evidence-only internal hosts" className="seg-evidence" style={{ width: `${(netEvid / compTot) * 100}%` }} />
              </div>
              <div className="legend"><span className="ix-hit"><i className="connected"></i>Connected <H hit f={F_CONN} n={netConn} label="Connected internal hosts" /></span><span className="ix-hit"><i className="review"></i>Awaiting login <H hit f={F_WAIT} n={netWait} label="Internal hosts awaiting a login" /></span><span className="ix-hit"><i className="evidence"></i>Evidence-only <H hit f={F_EVID} n={netEvid} label="Evidence-only internal hosts" /></span></div>
            </div>
          </>)}
        </article>

        <article className="surface-card surface-easm">
          <header>
            <div><span className="surface-label"><i></i> EXTERNAL DISCOVERY</span><h3>EASM domain map</h3><p>Owned apex domains expanded through CT, DNS and public services.</p></div>
            <button className="btn btn-sm btn-secondary" onClick={() => go('discover')}>Open EASM</button>
          </header>
          {!easmScope ? <Empty text="No external scope monitored yet." hint="Add a domain campaign in Discover → Connect." /> : (<>
            <div className="surface-scope ix-hit">
              <div><span>Monitored apex</span><b>{scopeText(easmScope)}</b><code><H hit f={{ side: 'external' }} n={easmSeen} label="Public hostnames seen" /> hostnames seen</code></div>
              <div className="run-state"><i></i><span>{easmRun ? `Run ${easmRun.status}` : 'Never run'}<small>{easmRun ? fmt(easmRun.finished_at || easmRun.created_at) : '—'}</small></span></div>
            </div>
            <div className="domain-preview">
              <div className="apex-preview" role="button" tabIndex={0} title="Open the domain tree" style={{ cursor: 'pointer' }} onClick={() => go('discover')} onKeyDown={(e) => { if (e.key === 'Enter') go('discover'); }}><span className="domain-icon">◎</span><div><b>{scopeText(easmScope)}</b><small>Apex · certificate + DNS evidence</small></div><em>Owned</em></div>
              <div className="child-preview ix-hit"><span>↳</span><b><H hit f={{ side: 'external' }} n={easmSeen} label="Public hostnames discovered" /> hostname(s) discovered</b><em>{easmRun ? <O f={{ run: String(easmRun.id), resolution: 'created' }} n={easmRun.in_inventory ?? 0} label="Added to inventory by the latest EASM run" /> : 0} adopted in the latest run</em></div>
              <div className="child-preview ix-hit"><span>↳</span><b>{easmRun ? <O hit f={{ run: String(easmRun.id), resolution: 'unclaimed' }} n={easmRun.awaiting_login ?? 0} label="Left waiting by the latest EASM run" /> : 0} left waiting by the latest run</b><em className="attention">Review</em></div>
              <div className="child-preview muted" onClick={() => go('discover')}><span>↳</span><b>Open the full domain tree</b><em>View tree →</em></div>
            </div>
          </>)}
        </article>
      </section>

      {/* attention queue + cadence */}
      <section className="command-bottom">
        <article className="panel attention-panel">
          <div className="panel-head"><div><h3>Attention queue<NF what="review inbox" why="these are observations waiting for a decision, not resolved devices, so host fields cannot apply." /></h3><span>Findings that block clean inventory onboarding.</span></div><a role="button" tabIndex={0} title={`The ${inboxCount} hosts in the review queue`} onClick={() => go('inbox')} onKeyDown={(e) => { if (e.key === 'Enter') go('inbox'); }}>View all {inboxCount} →</a></div>
          {inboxCount === 0 ? <div style={{ padding: '18px' }}><Empty text="Nothing waiting." hint="Devices needing a decision show up here." /></div> : (
            <div className="attention-list">
              {attnGroups.map(([k, n]) => (
                <div key={k} className="ix-hit"><span className={'severity ' + sevClass(n)}><O hit f={{ inbox: 'open', kind: k.toLowerCase() }} n={n} label={`Awaiting a decision: ${k}`} /></span><div><b>{k}</b><small>Review or connect these in the queue</small></div><em>Discovery</em><a onClick={() => go('inbox')}>Resolve</a></div>
              ))}
            </div>
          )}
        </article>
        <article className="panel cadence-panel">
          <div className="panel-head"><div><h3>30-day cadence<NF what="runs" why="this counts discovery runs, which have no host fields." /></h3><span>Successful discovery runs by method.</span></div></div>
          <div className="mini-chart">
            {weeks.map((w) => (
              <div key={w.label} role="button" tabIndex={0} style={{ cursor: 'pointer' }} title={`${w.label}: ${w.net} network + ${w.easm} EASM successful runs — open the scan history`} aria-label={`${w.label}: ${w.net} network and ${w.easm} EASM successful runs. Open the scan history.`}
                onClick={() => go('runs')} onKeyDown={(e) => { if (e.key === 'Enter') go('runs'); }}><i style={{ height: `${Math.round((w.net / wkMax) * 100)}%` }}></i><em style={{ height: `${Math.round((w.easm / wkMax) * 100)}%` }}></em><span>{w.label}</span></div>
            ))}
          </div>
          <div className="chart-legend"><span><i></i>Network discovery</span><span><i></i>EASM runs</span></div>
        </article>
      </section>

      {/* subnet heat grid: every internal /24 the sweeps have seen, shaded by how many devices sit in it */}
      {subnetCells.length > 0 && (
        <section style={{ marginBottom: 18 }}>
          <article className="panel" data-tile>
            <div className="panel-head"><div><h3>Subnet heat</h3><span>Internal devices per /24 — darker = more devices. A cell opens the devices in that subnet.</span></div><span style={{ fontSize: 12, color: 'var(--muted)' }}>{subnetCells.length} subnet{subnetCells.length === 1 ? '' : 's'} · <H f={{ side: 'internal' }} n={netSeen} label="Internal hosts seen" /> devices</span></div>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(118px, 1fr))', gap: 6, padding: '12px 18px 16px', maxHeight: 210, overflowY: 'auto' }}>
              {subnetCells.map(([sn, n]) => {
                const heat = n / subnetMax;
                return (
                  <div key={sn} className="ix-hit" title={`${sn === 'none' ? 'No IPv4 address' : sn}: ${n} device${n === 1 ? '' : 's'}`}
                    style={{ borderRadius: 8, padding: '7px 9px', background: `rgba(1,74,129,${(0.08 + heat * 0.82).toFixed(2)})`, color: heat > 0.45 ? '#fff' : '#0F172A', display: 'flex', alignItems: 'baseline', justifyContent: 'space-between', gap: 6 }}>
                    <code style={{ fontSize: 10.5, background: 'none', color: 'inherit', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{sn === 'none' ? 'No IPv4' : sn.replace('.0/24', '.x')}</code>
                    <b style={{ fontSize: 13 }}><H hit f={{ side: 'internal', subnet: sn }} n={n} label={`Internal devices in ${sn === 'none' ? 'no IPv4 subnet' : sn}`} /></b>
                  </div>
                );
              })}
            </div>
          </article>
        </section>
      )}

      {/* recent scans — kept, the audit trail */}
      <div className="panel" style={{ marginTop: 16, padding: '18px 20px' }}>
        <SectionHead title="Recent scans" note="Every run is recorded — the audit trail a regulator asks for first."
          right={<button className="as-btn as-btn-secondary" onClick={() => go('runs')}>View all</button>} />
        {runs.isLoading ? <Empty text="Loading…" /> : runList.length === 0 ? (
          <Empty text="No scans yet." hint="Create a campaign and run it, or let a schedule fire." />
        ) : (
          <div style={{ overflowX: 'auto' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
              <thead><tr>{['When', 'Trigger', 'Status', 'Devices found', 'Awaiting login', 'Added to inventory', 'Matched existing'].map((h) => <th key={h} style={th}>{h}</th>)}</tr></thead>
              <tbody>
                {runList.map((r) => (
                  <tr key={r.id} className="ix-hit">
                    <td style={{ ...td, color: 'var(--as-ink)' }}>{fmt(r.finished_at || r.created_at)}</td>
                    <td style={td}>{r.trigger}</td>
                    <td style={td}><StatusPill status={r.status} /></td>
                    <td className="as-mono" style={td}><O hit f={{ run: String(r.id) }} n={r.hosts_seen ?? 0} label={`Devices found by run #${r.id}`} /></td>
                    <td className="as-mono" style={{ ...td, color: (r.awaiting_login ?? 0) > 0 ? 'var(--as-blue)' : undefined }}><O f={{ run: String(r.id), resolution: 'unclaimed' }} n={r.awaiting_login ?? 0} label={`Awaiting login, run #${r.id}`} /></td>
                    <td className="as-mono" style={{ ...td, color: 'var(--as-good)' }}><O f={{ run: String(r.id), resolution: 'created' }} n={r.in_inventory ?? 0} label={`Added to inventory, run #${r.id}`} /></td>
                    <td className="as-mono" style={td}><O f={{ run: String(r.id), resolution: 'merged' }} n={r.matched_existing ?? 0} label={`Matched an existing asset, run #${r.id}`} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}

/* ─── Campaigns ────────────────────────────────────────────────────── */

function Campaigns({ onConnect }: { onConnect?: () => void }) {
  const qc = useQueryClient();
  const [showNew, setShowNew] = useState(false);
  const [editId, setEditId] = useState<number | null>(null);
  const campaigns = useQuery({ queryKey: ['disc-campaigns'], queryFn: async () => (await discoveryApi.listCampaigns()).data.campaigns as any[] });
  const refresh = () => { qc.invalidateQueries({ queryKey: ['disc-campaigns'] }); qc.invalidateQueries({ queryKey: ['disc-runs'] }); qc.invalidateQueries({ queryKey: ['disc-runs-all'] }); qc.invalidateQueries({ queryKey: ['disc-runs-active'] }); };

  // Poll for in-flight runs so a scanning campaign shows a LIVE progress bar
  // instead of the static "a run is already in progress" error.
  const activeRuns = useQuery({
    queryKey: ['disc-runs-active'],
    queryFn: async () => (await discoveryApi.listRuns(undefined, 30)).data.runs as any[],
    refetchInterval: 2500,
  });
  const activeByCampaign = new Map<number, any>();
  (activeRuns.data ?? []).forEach((r: any) => {
    if ((r.status === 'running' || r.status === 'queued') && !activeByCampaign.has(r.campaign_id)) {
      activeByCampaign.set(r.campaign_id, r);
    }
  });
  // When the last in-flight run finishes, refresh the list + history so the
  // "Last run" column and Scan history update on their own.
  const activeCount = activeByCampaign.size;
  const prevActive = useRef(0);
  useEffect(() => {
    if (prevActive.current > 0 && activeCount === 0) refresh();
    prevActive.current = activeCount;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeCount]);

  const run = useMutation({ mutationFn: (id: number) => discoveryApi.runNow(id), onSuccess: () => qc.invalidateQueries({ queryKey: ['disc-runs-active'] }) });
  const del = useMutation({ mutationFn: (id: number) => discoveryApi.deleteCampaign(id), onSuccess: refresh });
  const stop = useMutation({ mutationFn: (runId: number) => discoveryApi.cancelRun(runId), onSuccess: refresh });

  const list = campaigns.data ?? [];
  const [methodView, setMethodView] = useState<'network' | 'easm'>('network');
  const recentRuns = activeRuns.data ?? [];
  const isEasm = (c: any) => c.method === 'external';
  const scopeText = (c: any) => (Array.isArray(c?.scopes) && c.scopes.length) ? c.scopes.map((z: any) => z.value).filter(Boolean).join(', ') : `${c?.scope_count ?? 0} scope(s)`;
  const netCount = list.filter((c) => !isEasm(c)).length;
  const easmCount = list.filter((c) => isEasm(c)).length;
  const viewCamps = list.filter((c) => (methodView === 'easm' ? isEasm(c) : !isEasm(c)));
  const lastRunOf = (cid: number) => recentRuns.find((r: any) => r.campaign_id === cid);
  const insightRun: any = viewCamps.map((c) => lastRunOf(c.id)).find(Boolean);
  const nameOf = (r: any) => list.find((c) => c.id === r.campaign_id)?.name || `#${r.campaign_id}`;
  const durOf = (r: any) => {
    if (!r.finished_at || !r.created_at) return '';
    const x = Math.max(0, Math.round((new Date(r.finished_at).getTime() - new Date(r.created_at).getTime()) / 1000));
    return x >= 60 ? `${Math.floor(x / 60)}m ${x % 60}s` : `${x}s`;
  };
  const pctW = (a: number, b: number) => `${Math.min(100, Math.round(((a || 0) / (b || 1)) * 100))}%`;
  return (
    <div className="disc-cc" style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <style>{`@keyframes discScan{0%{left:-42%}100%{left:100%}}.disc-scan-bar{animation:discScan 1.05s ease-in-out infinite}`}</style>
      <div className="page-line">
        <div><span className="eyebrow">Discovery operations</span><h2>Choose a discovery method</h2></div>
        <button className="btn btn-primary" onClick={() => setShowNew((v) => !v)}>{showNew ? '× Close' : '+ New campaign'}</button>
      </div>

      {showNew && (
        <div onClick={() => setShowNew(false)}
          style={{ position: 'fixed', inset: 0, zIndex: 200, background: 'rgba(18,53,44,.30)', backdropFilter: 'blur(4px)', WebkitBackdropFilter: 'blur(4px)', display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 24 }}>
          <div onClick={(e) => e.stopPropagation()}
            style={{ width: 'min(760px, 96vw)', maxHeight: '88vh', overflowY: 'auto', background: '#fff', borderRadius: 18, padding: 6, boxShadow: '0 30px 80px -20px rgba(18,53,44,.45)' }}>
            <NewCampaignForm onDone={() => { setShowNew(false); refresh(); }} />
          </div>
        </div>
      )}

      {editId != null && <EditCampaignModal campaignId={editId} onClose={() => setEditId(null)} onChanged={refresh} />}

      <div className="discovery-switch">
        <button className={'network' + (methodView === 'network' ? ' active' : '')} onClick={() => setMethodView('network')}>
          <span className="method-symbol">⌁</span><span><b>Network discovery</b><small>Owned CIDRs · devices · ports · services</small></span><em>{netCount} campaign{netCount === 1 ? '' : 's'}</em>
        </button>
        <button className={'easm' + (methodView === 'easm' ? ' active' : '')} onClick={() => setMethodView('easm')}>
          <span className="method-symbol">↗</span><span><b>External EASM</b><small>Apex domains · subdomains · DNS · TLS</small></span><em>{easmCount} domain{easmCount === 1 ? '' : 's'}</em>
        </button>
      </div>

      <div className="method-workbench">
        <div className={'workbench-head' + (methodView === 'easm' ? ' easm' : '')}>
          <div><span className="surface-label"><i></i> {methodView === 'easm' ? 'EXTERNAL ATTACK SURFACE' : 'INTERNAL NETWORK'}</span><h3>{methodView === 'easm' ? 'EASM domain workspace' : 'Network discovery workspace'}</h3><p>{methodView === 'easm' ? 'Owned apex → subdomains via CT & DNS.' : 'Devices found here move to Connect or Review.'}</p></div>
          <div className="actions"><button className="btn btn-secondary" onClick={refresh}>↻ Refresh</button></div>
        </div>
        <div className="workbench-grid">
          <div className="campaign-panel">
            {viewCamps.length === 0 ? <div style={{ padding: 20 }}><Empty text={`No ${methodView === 'easm' ? 'domain' : 'network'} campaign yet.`} hint="Create one to start discovering." /></div> : viewCamps.map((c) => {
              const active = activeByCampaign.get(c.id); const lr = lastRunOf(c.id);
              return (
                <div key={c.id} className="campaign-card selected">
                  <div className="campaign-main"><span className="campaign-icon">{methodView === 'easm' ? '↗' : '⌁'}</span><div><b>{c.name}</b><code>{scopeText(c)}</code><small>{c.is_active ? everySeconds(c.schedule_seconds) : 'paused'}</small></div></div>
                  <div className="campaign-meta"><div><span>Schedule</span><b>{everySeconds(c.schedule_seconds)}</b></div><div><span>Latest run</span><b>{fmt(c.last_run_at)}</b></div><div><span>Result</span><b className="good">{lr ? <><O f={{ run: String(lr.id) }} n={lr.hosts_seen ?? 0} label={`Devices found by run #${lr.id}`} /> host{lr.hosts_seen === 1 ? '' : 's'}</> : '—'}</b></div></div>
                  <div className="campaign-actions">
                    <span className={'pill ' + (lr?.status === 'succeeded' ? 'pill-green' : lr?.status === 'failed' ? 'pill-red' : 'pill-gray')}>{lr ? lr.status : 'Idle'}</span>
                    {active ? (
                      <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}><span style={{ position: 'relative', display: 'inline-block', width: 90, height: 6, borderRadius: 3, background: 'var(--line)', overflow: 'hidden' }}><span className="disc-scan-bar" style={{ position: 'absolute', top: 0, height: '100%', width: '42%', borderRadius: 3, background: 'var(--slate)' }} /></span><span style={{ fontSize: 11, color: 'var(--slate)', fontWeight: 700 }}>Scanning… {active?.live_found ?? 0} found{(active?.live_total ?? 0) > 0 ? ` · ${active?.live_scanned ?? 0}/${active?.live_total} scanned` : ''}</span><button className="btn btn-sm btn-secondary" disabled={stop.isPending} onClick={() => { const rid = active?.id; if (rid && confirm('Stop this scan? Hosts already found are kept.')) stop.mutate(rid); }} title="Stop this scan" style={{ color: 'var(--red)', fontWeight: 700 }}>■ Stop</button></span>
                    ) : (
                      <button className="btn btn-sm btn-secondary" disabled={run.isPending} onClick={() => run.mutate(c.id)}><Play size={11} style={{ marginRight: 4, verticalAlign: -1 }} />Run now</button>
                    )}
                    <button className="btn btn-sm btn-secondary" onClick={() => setEditId(c.id)}>Edit</button>
                    <button className="more-btn" disabled={del.isPending} onClick={() => { if (confirm(`Delete campaign "${c.name}"? Its scan history is removed too.`)) del.mutate(c.id); }} title="Delete campaign"><Trash2 size={12} /></button>
                  </div>
                </div>
              );
            })}
            <button className="empty-campaign" onClick={() => setShowNew(true)}><span>+</span><b>Add another {methodView === 'easm' ? 'domain' : 'network scope'}</b><small>Create a separate campaign for each owned {methodView === 'easm' ? 'apex domain' : 'range'}.</small></button>
          </div>
          <aside className="panel network-insight">
            <div className="panel-head"><div><h3>Latest {methodView === 'easm' ? 'EASM' : 'network discovery'} result</h3><span>{insightRun ? nameOf(insightRun) : 'No runs yet'}</span></div></div>
            {!insightRun ? <div style={{ padding: 16 }}><Empty text="No runs yet." hint="Run a campaign to see results here." /></div> : (<>
              <div className="big-result"><b><O f={{ run: String(insightRun.id) }} n={insightRun.hosts_seen ?? 0} label={`Devices found by run #${insightRun.id}`} /></b><span>{methodView === 'easm' ? 'hostnames' : 'live hosts'}</span><em>{durOf(insightRun)}</em></div>
              <div className="result-breakdown">
                <div><span>Resolved</span><b><O f={{ run: String(insightRun.id), resolution: '!unclaimed' }} n={Math.max(0, (insightRun.hosts_seen ?? 0) - (insightRun.awaiting_login ?? 0))} label={`Resolved (not awaiting a login), run #${insightRun.id}`} /></b><i><em style={{ width: pctW((insightRun.hosts_seen ?? 0) - (insightRun.awaiting_login ?? 0), insightRun.hosts_seen) }}></em></i></div>
                <div><span>Awaiting login</span><b><O f={{ run: String(insightRun.id), resolution: 'unclaimed' }} n={insightRun.awaiting_login ?? 0} label={`Awaiting login, run #${insightRun.id}`} /></b><i><em style={{ width: pctW(insightRun.awaiting_login ?? 0, insightRun.hosts_seen) }}></em></i></div>
                <div><span>Added to inventory</span><b><O f={{ run: String(insightRun.id), resolution: 'created' }} n={insightRun.in_inventory ?? 0} label={`Added to inventory, run #${insightRun.id}`} /></b><i><em style={{ width: pctW(insightRun.in_inventory ?? 0, insightRun.hosts_seen) }}></em></i></div>
              </div>
              <div className="next-action"><span>Recommended next action</span><b>{(insightRun.awaiting_login ?? 0) > 0 ? `Give ${insightRun.awaiting_login} device(s) a login in Connect` : 'All discovered devices are handled'}</b><button className="btn btn-sm btn-primary" onClick={() => onConnect?.()}>Open connections</button></div>
            </>)}
          </aside>
        </div>
      </div>
      {run.isError && <p style={{ fontSize: 12.5, color: 'var(--red)' }}>{(run.error as any)?.response?.data?.detail || 'Could not start the run.'}</p>}
      {run.isSuccess && <p style={{ fontSize: 12.5, color: 'var(--mint2)' }}>Scan started — the <strong>Scanning…</strong> bar shows on the campaign; results land under Scan history.</p>}
    </div>
  );
}

function NewCampaignForm({ onDone }: { onDone: () => void }) {
  const [name, setName] = useState('');
  const [method, setMethod] = useState('network');
  const [schedule, setSchedule] = useState('0');
  const [cidr, setCidr] = useState('');
  const [domain, setDomain] = useState('');
  const [snmp, setSnmp] = useState('');
  // External (EASM) scans a bare domain, not a CIDR. A bare hostname only —
  // reject a pasted URL so the server never sees "https://…/path".
  const isExternal = method === 'external';
  const domainVal = domain.trim();
  const domainOk = /^(?!-)[a-z0-9-]+(\.[a-z0-9-]+)+$/i.test(domainVal);
  const create = useMutation({
    mutationFn: () => discoveryApi.createCampaign({
      name, method, schedule_seconds: Number(schedule) > 0 ? Number(schedule) : null,
      snmp_communities: isExternal ? null : (snmp.trim() || null),
      scopes: isExternal
        ? (domainVal ? [{ kind: 'domain', value: domainVal }] : [])
        : (cidr.trim() ? [{ kind: 'cidr', value: cidr.trim() }] : []),
    }),
    onSuccess: onDone,
  });
  const label: React.CSSProperties = { fontSize: 11.5, fontWeight: 600, color: 'var(--as-secondary)', display: 'block', marginBottom: 4 };
  return (
    <div style={{ padding: '16px', border: '1px solid var(--as-border)', borderRadius: 12, background: 'var(--as-subtle)', marginBottom: 6 }}>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 12 }}>
        <div><label style={label}>Name</label><input className="as-input" value={name} onChange={(e) => setName(e.target.value)} placeholder="Corp network" /></div>
        <div><label style={label}>Method</label>
          <select className="as-input" value={method} onChange={(e) => setMethod(e.target.value)}>
            <option value="network">Network discovery</option>
            {/* Active Directory is NOT a discovery method here — it's a Connect
                login type (Connect → Add connection → Identity → Active Directory /
                LDAP), run against devices that Discover already found. Listing it as
                a campaign method duplicated that flow and confused the Discover →
                Connect story. Hidden, not deleted: restore the option if a standalone
                directory-import campaign is ever wanted. */}
            <option value="external">External (domain)</option>
          </select>
        </div>
        <div><label style={label}>Schedule</label>
          <select className="as-input" value={schedule} onChange={(e) => setSchedule(e.target.value)}>
            <option value="0">Manual only</option>
            <option value="3600">Every hour</option>
            <option value="21600">Every 6 hours</option>
            <option value="86400">Every day</option>
          </select>
        </div>
        {isExternal ? (
          <div><label style={label}>Domain</label>
            <input className="as-input" value={domain} onChange={(e) => setDomain(e.target.value)} placeholder="example.com" />
            {domainVal && !domainOk && <div style={{ fontSize: 11, color: 'var(--as-danger-text)', marginTop: 4 }}>Enter a bare domain like example.com — not a URL.</div>}
          </div>
        ) : (
          <div><label style={label}>First range (CIDR)</label><input className="as-input" value={cidr} onChange={(e) => setCidr(e.target.value)} placeholder="10.0.0.0/24" />
            {!cidr.trim() && <div style={{ fontSize: 11, color: 'var(--as-faint)', marginTop: 4 }}>Required — a campaign with no range can’t run.</div>}
          </div>
        )}
        {!isExternal && <div><label style={label}>SNMP community <span style={{ color: 'var(--as-faint)', fontWeight: 400 }}>(optional)</span></label><input className="as-input" value={snmp} onChange={(e) => setSnmp(e.target.value)} placeholder="public, private" /></div>}
      </div>
      <div style={{ display: 'flex', gap: 8, marginTop: 14, alignItems: 'center', flexWrap: 'wrap' }}>
        <button className="as-btn as-btn-primary" disabled={!name.trim() || create.isPending || (isExternal ? !domainOk : !cidr.trim())} onClick={() => create.mutate()}>
          {create.isPending ? 'Creating…' : 'Create campaign'}
        </button>
        <span style={{ fontSize: 11.5, color: 'var(--as-faint)' }}>A scheduled campaign first runs one interval from now — never at creation.</span>
        {create.isError && <span style={{ width: '100%', fontSize: 13, fontWeight: 600, color: 'var(--as-danger-text)', marginTop: 2 }}>{(create.error as any)?.response?.data?.detail || 'Could not create the campaign.'}</span>}
      </div>
    </div>
  );
}

function EditCampaignModal({ campaignId, onClose, onChanged }: { campaignId: number; onClose: () => void; onChanged: () => void }) {
  const qc = useQueryClient();
  const cq = useQuery({ queryKey: ['disc-campaign', campaignId], queryFn: async () => (await discoveryApi.getCampaign(campaignId)).data as any });
  const c = cq.data;
  const isExternal = c?.method === 'external';
  const [name, setName] = useState('');
  const [range, setRange] = useState('');
  useEffect(() => { if (c?.name != null) setName(c.name); }, [c?.name]);
  const scopes: any[] = Array.isArray(c?.scopes) ? c.scopes : [];
  const bump = () => { qc.invalidateQueries({ queryKey: ['disc-campaign', campaignId] }); onChanged(); };
  const addS = useMutation({ mutationFn: () => discoveryApi.addScope(campaignId, { kind: isExternal ? 'domain' : 'cidr', value: range.trim() }), onSuccess: () => { setRange(''); bump(); } });
  const delS = useMutation({ mutationFn: (sid: number) => discoveryApi.deleteScope(sid), onSuccess: bump });
  const save = useMutation({ mutationFn: (patch: Record<string, unknown>) => discoveryApi.updateCampaign(campaignId, patch), onSuccess: bump });
  const label: React.CSSProperties = { fontSize: 11.5, fontWeight: 600, color: 'var(--as-secondary)', display: 'block', marginBottom: 4 };
  return (
    <div onClick={onClose} style={{ position: 'fixed', inset: 0, zIndex: 200, background: 'rgba(18,53,44,.30)', backdropFilter: 'blur(4px)', WebkitBackdropFilter: 'blur(4px)', display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 24 }}>
      <div onClick={(e) => e.stopPropagation()} style={{ width: 'min(620px, 96vw)', maxHeight: '88vh', overflowY: 'auto', background: '#fff', borderRadius: 18, boxShadow: '0 30px 80px -20px rgba(18,53,44,.45)' }}>
        <div style={{ padding: '15px 18px', borderBottom: '1px solid var(--as-border)', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <b style={{ fontSize: 15 }}>Edit campaign</b>
          <button onClick={onClose} className="as-btn as-btn-secondary" style={{ padding: '4px 8px' }}><X size={14} /></button>
        </div>
        {!c ? <div style={{ padding: 22 }}><Empty text="Loading…" /></div> : (
          <div style={{ padding: 18, display: 'grid', gap: 15 }}>
            <div>
              <label style={label}>Name</label>
              <div style={{ display: 'flex', gap: 8 }}>
                <input className="as-input" value={name} onChange={(e) => setName(e.target.value)} style={{ flex: 1 }} />
                <button className="as-btn as-btn-secondary" disabled={!name.trim() || name.trim() === c.name || save.isPending} onClick={() => save.mutate({ name: name.trim() })}>Save</button>
              </div>
            </div>
            <div>
              <label style={label}>Schedule</label>
              <select className="as-input" value={String(c.schedule_seconds ?? 0)} onChange={(e) => save.mutate({ schedule_seconds: Number(e.target.value) > 0 ? Number(e.target.value) : null })}>
                <option value="0">Manual only</option>
                <option value="3600">Every hour</option>
                <option value="21600">Every 6 hours</option>
                <option value="86400">Every day</option>
              </select>
            </div>
            <div>
              <label style={label}>{isExternal ? 'Domains' : 'Ranges (CIDR)'}</label>
              {scopes.length === 0 ? <div style={{ fontSize: 12, color: 'var(--as-danger-text)', marginBottom: 8 }}>No {isExternal ? 'domains' : 'ranges'} yet — this campaign can’t run until you add one.</div> : (
                <div style={{ display: 'grid', gap: 6, marginBottom: 8 }}>
                  {scopes.map((s) => (
                    <div key={s.id} style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '7px 10px', border: '1px solid var(--as-border)', borderRadius: 9, background: 'var(--as-subtle)' }}>
                      <code style={{ flex: 1, fontSize: 12.5 }}>{s.exclude ? '−' : ''}{s.value}</code>
                      <button className="more-btn" disabled={delS.isPending} onClick={() => delS.mutate(s.id)} title="Remove"><Trash2 size={12} /></button>
                    </div>
                  ))}
                </div>
              )}
              <div style={{ display: 'flex', gap: 8 }}>
                <input className="as-input" value={range} onChange={(e) => setRange(e.target.value)} placeholder={isExternal ? 'sub.example.com' : '10.11.10.0/24'} style={{ flex: 1 }} onKeyDown={(e) => { if (e.key === 'Enter' && range.trim() && !addS.isPending) addS.mutate(); }} />
                <button className="as-btn as-btn-primary" disabled={!range.trim() || addS.isPending} onClick={() => addS.mutate()}>Add</button>
              </div>
              {addS.isError && <div style={{ fontSize: 12, color: 'var(--as-danger-text)', marginTop: 6 }}>{(addS.error as any)?.response?.data?.detail || 'Could not add that — check the format.'}</div>}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

/* ─── DHCP enrichment ─────────────────────────────────────────────── */

// Reads the DHCP server's REAL lease table (over a saved SSH/WinRM login) and
// fills the blank names of silent devices from it. No fabrication: a device the
// router holds no name for stays unnamed. Nothing runs until you pick a saved
// login and press Enrich — this is a live read of the router, not demo data.
function DhcpEnrichPanel() {
  const qc = useQueryClient();
  const creds = useQuery({ queryKey: ['disc-creds'], queryFn: async () => (await discoveryApi.listCredentials()).data.credentials as any[] });
  const [credId, setCredId] = useState<string>('');
  const [ip, setIp] = useState('');
  const [stype, setStype] = useState<'mikrotik' | 'dnsmasq' | 'isc' | 'windows'>('mikrotik');
  const [open, setOpen] = useState(false);
  const run = useMutation({
    mutationFn: () => discoveryApi.dhcpEnrich({ credential_id: Number(credId), dhcp_ip: ip, source_type: stype }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['disc-inbox'] });
      qc.invalidateQueries({ queryKey: ['disc-run-obs'] });
    },
  });
  const credList = creds.data ?? [];
  const res = run.data?.data as any;
  const label: React.CSSProperties = { fontSize: 10.5, fontWeight: 600, letterSpacing: 0.4, textTransform: 'uppercase', color: 'var(--as-faint)' };
  const inp: React.CSSProperties = { border: '1px solid var(--as-row)', borderRadius: 6, padding: '6px 9px', fontSize: 12.5, background: 'var(--as-card)', color: 'var(--as-ink)', fontFamily: 'inherit' };
  return (
    <div className="as-card" style={{ padding: '14px 18px', marginBottom: 14 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, cursor: 'pointer' }} onClick={() => setOpen(!open)}>
        <Network size={15} style={{ color: 'var(--as-blue)' }} />
        <div style={{ fontWeight: 600, fontSize: 13.5 }}>Enrich names from DHCP</div>
        <div style={{ fontSize: 11.5, color: 'var(--as-faint)', flex: 1 }}>Reads your DHCP server&apos;s real lease table to name the silent devices — never invents a name.</div>
        <span style={{ color: 'var(--as-faint)' }}>{open ? '▾' : '▸'}</span>
      </div>
      {open && (
        <div style={{ marginTop: 12 }}>
          <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'flex-end' }}>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
              <span style={label}>Login (saved)</span>
              <select value={credId} onChange={(e) => setCredId(e.target.value)} style={{ ...inp, minWidth: 170 }}>
                <option value="">Select a saved login…</option>
                {credList.map((c) => <option key={c.id} value={c.id}>{c.name} ({c.kind})</option>)}
              </select>
            </div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
              <span style={label}>DHCP server IP</span>
              <input value={ip} onChange={(e) => setIp(e.target.value)} placeholder="10.11.10.1" style={{ ...inp, width: 130 }} />
            </div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
              <span style={label}>Server type</span>
              <select value={stype} onChange={(e) => setStype(e.target.value as any)} style={inp}>
                <option value="mikrotik">MikroTik (RouterOS)</option>
                <option value="dnsmasq">Linux dnsmasq</option>
                <option value="isc">ISC dhcpd</option>
                <option value="windows">Windows DHCP</option>
              </select>
            </div>
            <button className="as-btn as-btn-primary" disabled={!credId || !ip || run.isPending}
              onClick={() => run.mutate()} style={{ height: 32 }}>
              {run.isPending ? 'Reading lease table…' : 'Enrich from DHCP'}
            </button>
          </div>
          {creds.data && credList.length === 0 && (
            <div style={{ marginTop: 10, fontSize: 11.5, color: 'var(--as-muted)' }}>
              No saved login yet. Add one under Connect first — an SSH login for your router lets us read its lease table.
            </div>
          )}
          {res && (
            <div style={{ marginTop: 12, fontSize: 12.5, background: 'var(--as-subtle)', borderRadius: 8, padding: '9px 12px' }}>
              Read <b>{res.leases_total ?? 0}</b> leases · matched <b>{res.matched ?? 0}</b> devices · named <b style={{ color: 'var(--as-good)' }}>{res.named ?? 0}</b> · typed <b>{res.typed ?? 0}</b>.
              {res.named === 0 && res.matched > 0 && <span style={{ color: 'var(--as-muted)' }}> (matched devices already had names, or the server holds none for them.)</span>}
            </div>
          )}
          {run.isError && <div style={{ marginTop: 10, fontSize: 12, color: 'var(--as-danger-text)' }}>Could not read the DHCP source — check the login and the server IP.</div>}
        </div>
      )}
    </div>
  );
}

/* ─── Inbox ────────────────────────────────────────────────────────── */

function InboxView() {
  const qc = useQueryClient();
  const inbox = useQuery({ queryKey: ['disc-inbox'], queryFn: async () => (await discoveryApi.inbox('open')).data.observations as any[] });
  const refresh = () => { qc.invalidateQueries({ queryKey: ['disc-inbox'] }); };
  const [mergeFor, setMergeFor] = useState<number | null>(null);
  const [mergeId, setMergeId] = useState('');

  const act = useMutation({
    mutationFn: (v: { id: number; action: 'adopt' | 'merge' | 'ignore'; target?: number }) =>
      discoveryApi.resolve(v.id, v.action, v.target),
    onSuccess: () => { setMergeFor(null); setMergeId(''); refresh(); },
  });

  const rows0 = inbox.data ?? [];
  const [q, setQ] = useState('');
  const [ftype, setFtype] = useState('all');
  const excOf = (o: any) => {
    if (o.resolution === 'review') return { label: 'Ambiguous match', cls: 'pill-blue' };
    if ((o.resolution_note || '').toLowerCase().startsWith('login failed')) return { label: 'Connection failed', cls: 'pill-red' };
    if (o.resolution === 'unclaimed' || o.resolution === 'pending') return { label: 'Needs login', cls: 'pill-amber' };
    return { label: String(o.resolution || '—'), cls: 'pill-gray' };
  };
  // Count by the same label the rows show, so the header can never disagree with the table.
  const needsLogin = (o: any) => excOf(o).label === 'Needs login';
  const unclaimed = rows0.filter(needsLogin).length;
  const review = rows0.filter((o: any) => o.resolution === 'review').length;
  const other = Math.max(0, rows0.length - unclaimed - review);
  const loginRaw = rows0.filter((o: any) => o.resolution === 'unclaimed' || o.resolution === 'pending').length;
  const recOf = (o: any) => o.resolution === 'review' ? 'Compare then merge' : (o.resolution_note || '').toLowerCase().startsWith('login failed') ? 'Choose another login' : 'Give it a login in Connect';
  const iconOf = (o: any) => o.resolution === 'review' ? '⇄' : (o.resolution_note || '').toLowerCase().startsWith('login failed') ? '!' : '?';
  const rows = rows0.filter((o: any) => {
    if (ftype === 'unclaimed' && !needsLogin(o)) return false;
    if (ftype === 'review' && o.resolution !== 'review') return false;
    if (q && !(String(o.host_name || '') + ' ' + String(o.ip_address || '') + ' ' + String(o.source || '')).toLowerCase().includes(q.toLowerCase())) return false;
    return true;
  });
  const mergeRow: any = mergeFor != null ? rows0.find((o: any) => o.id === mergeFor) : null;
  return (
    <div className="disc-cc">
      <div className="page-line"><div><h2>Exceptions inbox</h2><p>Only findings that automation cannot safely settle. Decisions persist across future scans.</p></div></div>
      <DhcpEnrichPanel />
      <div className="stat-strip">
        {/* every tile opens the inbox rows it counts; a filter that would not reproduce the count opens the inbox register instead */}
        <div className="stat ix-hit"><b className="warn"><O hit f={{ inbox: 'open' }} n={rows0.length} label="Open exceptions" /></b><span>Open exceptions</span><small>Waiting on a decision</small></div>
        <div className="stat ix-hit"><b><O hit f={{ inbox: 'open', resolution: 'unclaimed,pending' }} n={unclaimed} off={loginRaw !== unclaimed} label="Exceptions that need a login" /></b><span>Need a login</span><small>Give them a login in Connect</small></div>
        <div className="stat ix-hit"><b><O hit f={{ inbox: 'open', resolution: 'review' }} n={review} label="Possible duplicates" /></b><span>Possible duplicates</span><small>Human merge decision</small></div>
        <div className="stat ix-hit"><b className="good"><O hit f={{ inbox: 'open', resolution: '!unclaimed,!pending,!review' }} n={other} off={rows0.length - loginRaw - review !== other} label="Other exceptions" /></b><span>Other exceptions</span><small>Adopt or ignore</small></div>
      </div>
      <section className="panel">
        <div className="toolbar">
          <input className="input" placeholder="Search hostname, IP or evidence" value={q} onChange={(e) => setQ(e.target.value)} />
          <select className="select" value={ftype} onChange={(e) => setFtype(e.target.value)}>
            <option value="all">All exception types</option><option value="review">Ambiguous match</option><option value="unclaimed">Needs login</option>
          </select>
          <button className="btn btn-secondary push" onClick={refresh}>↻ Refresh</button>
        </div>
        <div className="table-wrap">
          {inbox.isLoading ? <div style={{ padding: 24 }}><Empty text="Loading…" /></div> : rows.length === 0 ? <div style={{ padding: 24 }}><Empty text="Inbox clear." hint="Nothing found and unresolved. Run a campaign under Discover to populate it." /></div> : (
            <table className="data-table">
              <thead><tr>{['Finding', 'Exception', 'Source', 'Why it needs you', 'Recommended action', ''].map((h) => <th key={h}>{h}</th>)}</tr></thead>
              <tbody>
                {rows.map((o: any) => { const e = excOf(o); return (
                  <tr key={o.id} className="clickable">
                    <td><div className="device-cell"><div className="device-icon">{iconOf(o)}</div><div><b>{o.host_name || o.ip_address || '—'}</b><span className="sub mono">{o.ip_address || ''}</span></div></div></td>
                    <td><span className={'pill ' + e.cls}>{e.label}</span></td>
                    <td>{o.source || '—'}</td>
                    <td style={{ color: 'var(--muted)', maxWidth: 240 }}>{o.resolution_note || (o.resolution === 'unclaimed' ? 'Found on the network; needs a login to be scanned.' : 'Ambiguous match')}</td>
                    <td>{recOf(o)}</td>
                    <td style={{ whiteSpace: 'nowrap' }}>
                      <button className="btn btn-sm btn-secondary" disabled={act.isPending} onClick={() => act.mutate({ id: o.id, action: 'adopt' })} title="Record as an unmanaged evidence-only asset">Adopt</button>
                      <button className="btn btn-sm btn-primary" style={{ marginLeft: 6 }} onClick={() => setMergeFor(o.id)}>Resolve</button>
                    </td>
                  </tr>
                ); })}
              </tbody>
            </table>
          )}
        </div>
      </section>
      {mergeRow && (
        <section className="panel" style={{ marginTop: 16 }}>
          <div className="panel-head"><div><h3>Resolve · {mergeRow.host_name || mergeRow.ip_address}</h3><span>Merge into an existing asset, keep it separate, or ignore it.</span></div><button className="btn btn-sm btn-secondary" onClick={() => { setMergeFor(null); setMergeId(''); }}>Close</button></div>
          <div className="pad">
            <div className="detail-grid">
              <div className="kv"><span>Finding</span><b>{mergeRow.host_name || mergeRow.ip_address || '—'}</b></div>
              <div className="kv"><span>IP</span><b className="mono">{mergeRow.ip_address || '—'}</b></div>
              <div className="kv"><span>Source</span><b>{mergeRow.source || '—'}</b></div>
              <div className="kv"><span>State</span><b>{excOf(mergeRow).label}</b></div>
              <div className="kv"><span>Note</span><b>{mergeRow.resolution_note || '—'}</b></div>
            </div>
            <div className="actions" style={{ marginTop: 14 }}>
              <input className="input" style={{ maxWidth: 150, flex: 'none' }} value={mergeId} onChange={(e) => setMergeId(e.target.value)} placeholder="Existing asset #" />
              <button className="btn btn-primary" disabled={!mergeId || act.isPending} onClick={() => act.mutate({ id: mergeFor!, action: 'merge', target: Number(mergeId) })}>Merge with #{mergeId || '…'}</button>
              <button className="btn btn-secondary" disabled={act.isPending} onClick={() => act.mutate({ id: mergeFor!, action: 'adopt' })}>Keep separate</button>
              <button className="btn btn-danger" disabled={act.isPending} onClick={() => act.mutate({ id: mergeFor!, action: 'ignore' })}>Ignore finding</button>
            </div>
          </div>
        </section>
      )}
    </div>
  );
}

/* ─── Scan history ─────────────────────────────────────────────────── */

// The devices a single run found — shown when a Scan history row is expanded.
// Scan-history results: a structured, professional asset table. Every field is
// its OWN column (never concatenated); secondary fields live in an expandable
// details drawer. Reads the flattened API fields — no string-parsing of `raw`.
const RD_DTYPE: Record<string, string> = {
  network_device: 'Network device', dns_server: 'DNS server', appliance: 'Appliance',
  printer: 'Printer', camera: 'Camera', voip: 'VoIP phone', host: 'Host',
  hypervisor: 'Hypervisor', storage: 'Storage', ups: 'UPS',
  // Service ports the sweep now probes (5432/3306/1433/1521/27017/6443/389…).
  database: 'Database', directory: 'Directory', cluster: 'Cluster',
};
const _cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);
const RD_OS: Record<string, string> = { windows: 'Windows', linux: 'Linux', macos: 'macOS', ios: 'iOS', android: 'Android' };
// Display-time OS inference from the hostname (mirror of the backend rule) so
// every DESKTOP-*/MacBook-*/Android-* reads consistently, even on older scans.
function rdOsFromName(name?: string | null): string | null {
  const n = (name || '').trim();
  if (!n) return null;
  const low = n.toLowerCase();
  if (/^(desktop|laptop|win|pc|wks)[-_]/i.test(n)) return 'windows';
  if (low.includes('macbook') || low.includes('imac') || /^mac[-_]/i.test(n) || /[-_]mac$/i.test(n)) return 'macos';
  if (low.includes('iphone') || low.includes('ipad')) return 'ios';
  if (/^android[-_ ]/i.test(n)) return 'android';
  return null;
}
// Service-role device types describe what a host RUNS, not what it IS — a Windows
// box running SQL Server is still a Windows host, not a "Database". So a known OS
// wins over these; true device identities (printer/camera/switch…) still win.
const RD_SERVICE_ROLE = new Set(['database', 'directory', 'cluster']);
function rdType(o: any): string {
  const dt = o.device_type;
  if (dt === 'firewall_echo') return 'Firewall echo';   // SIP/IPS proxy echo — not a real device
  const os = o.os_guess || o.asset_os_family || rdOsFromName(o.device_name || o.host_name);
  const osl = os ? (RD_OS[os] || _cap(os)) : null;
  if (dt && RD_DTYPE[dt] && dt !== 'host' && !(RD_SERVICE_ROLE.has(dt) && osl)) return RD_DTYPE[dt];
  if (os === 'android' || os === 'ios') return osl!;   // a phone, not a "host"
  if (osl) return `${osl} host`;                       // Windows/macOS/Linux host
  if (dt === 'host') return 'Host';
  if (dt === 'unknown' || o.mac_address) return 'Unknown';
  return '—';
}
type RdTier = 'identified' | 'partial' | 'dark';
// Green = we actually know WHAT the device is (a real type/OS). A hostname, a
// vendor (OUI), or an open port is evidence we FOUND it — not proof of its
// type — so those are "partial" (amber), never green. This keeps the dot and
// the Type badge from ever disagreeing (no more green "Unknown").
function rdTier(o: any): RdTier {
  if (o.device_type === 'firewall_echo') return 'dark';                // proxy echo — always de-emphasised, never green
  const t = rdType(o);
  if (t !== 'Unknown' && t !== '—') return 'identified';               // type/OS confirmed
  if (o.host_name || o.device_name || o.vendor || (o.open_ports || []).length) return 'partial';  // found, type unknown
  return 'dark';                                                        // IP/MAC only
}
setObsTierRule(rdTier); // the drawer's `tier` filter is this same rule
// Device Name = the REAL hostname only. Vendor is a separate field — never
// synthesize "Intel Corporate device" into the name column.
function rdName(o: any): { txt: string; real: boolean } {
  const nm = o.device_name || o.host_name;
  return nm ? { txt: nm, real: true } : { txt: '—', real: false };
}
// A friendly heading for the details popup (a label, not the Name field).
function rdHeading(o: any): string {
  const t = rdType(o);
  return o.device_name || o.host_name || o.vendor || (t !== '—' && t !== 'Unknown' ? t : `Device ${o.ip_address}`);
}
const RD_MGMT: Record<string, string> = {
  unclaimed: 'Needs login', pending: 'Needs login', review: 'Needs review',
  created: 'In inventory (managed)', merged: 'In inventory (managed)', ignored: 'Ignored',
};
// Rich device type for the connect queue — same labels as Scan history, from the
// queue's own fields. mac_address:true means a present-but-evidenceless device
// reads "Unknown" (not "—").
function discType(d: any): string {
  return rdType({
    device_type: d.device_type,
    os_guess: d.os_guess || rdOsFromName(d.host_name || d.name),
    asset_os_family: d.os_family,
    host_name: d.host_name || d.name,
    device_name: d.host_name,
    mac_address: true,
    ip_address: d.ip_address,
  });
}
const RD_RES: Record<string, string> = {
  created: 'New asset', merged: 'Updated', review: 'Needs review',
  ignored: 'Ignored', pending: 'Pending', unclaimed: 'Waiting to connect',
};
// Main table: IP · Device Name · Vendor · Type · Ports · Result. MAC and the rest
// live in the details popup. Vendor kept visible because it's often the only
// identity for a "—" name; it truncates within its own column (never merges).
const RD_GRID = '34px 128px minmax(180px,1.5fr) minmax(140px,1.1fr) minmax(115px,0.95fr) 96px minmax(140px,1.05fr)';
const RD_MINW = 1000;                 // scrolls rather than squeezing columns
const RD_HOVER = '#EFF5FA';           // indigo tint on hover
const RD_TIER_DOT: Record<RdTier, string> = { identified: '#014A81', partial: '#a06a12', dark: '#a1a79f' };

function RunDeviceRow({ o, onOpen }: { o: any; onOpen: () => void }) {
  const dn = rdName(o);
  const tier = rdTier(o);
  const resultCell = o.resolved_asset_id
    ? <a href={`/assets/${o.resolved_asset_id}`} onClick={(e) => e.stopPropagation()} style={{ color: C.green, fontWeight: 600 }}>{RD_RES[o.resolution] || o.resolution} · #{o.resolved_asset_id}</a>
    : <span style={{ color: o.resolution === 'review' ? '#a06a12' : C.muted }}>{RD_RES[o.resolution] || o.resolution}</span>;
  return (
    <div onClick={onOpen} title="Open full device details"
      onMouseEnter={(e) => (e.currentTarget.style.background = RD_HOVER)}
      onMouseLeave={(e) => (e.currentTarget.style.background = 'transparent')}
      style={{ display: 'grid', gridTemplateColumns: RD_GRID, alignItems: 'center', gap: 16, padding: '15px 18px', borderBottom: `1px solid ${C.bRow}`, cursor: 'pointer', transition: 'background .12s' }}>
      <div style={{ color: C.muted, fontSize: 13 }}>⤢</div>
      <div style={{ font: `500 13px ${MONO}`, color: C.mono }}>{o.ip_address || '—'}</div>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 5, minWidth: 0 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, minWidth: 0 }}>
          <span title={tier === 'partial' ? 'Found on the network — device type not yet identified' : tier === 'dark' ? 'Unidentified — IP/MAC only' : 'Identified device type'}
            style={{ width: 8, height: 8, borderRadius: '50%', background: RD_TIER_DOT[tier], flex: 'none' }} />
          <span style={{ font: `${dn.real ? 600 : 400} 13.5px ${FONT}`, color: dn.real ? C.ink : C.faint, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{dn.txt}</span>
        </div>
        {/* Provenance: WHERE the sweep found this device (Shodan / Censys / CT …).
            Meaningful for external (EASM) assets; empty for most LAN devices → renders nothing. */}
        {(o.discovery_sources || []).length > 0 && (
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, paddingLeft: 16 }}>
            {o.discovery_sources.map((src: string) => (
              <span key={src} title={`Found via ${src}`}
                style={{ font: `500 10.5px ${FONT}`, color: C.muted, background: C.fillNeutral, padding: '2px 8px', borderRadius: 6, whiteSpace: 'nowrap' }}>{src}</span>
            ))}
          </div>
        )}
      </div>
      <div style={{ font: `500 12.5px ${FONT}`, color: o.vendor ? C.ink : C.faint, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={o.vendor || ''}>{o.vendor || '—'}</div>
      <div>
        <span style={{ display: 'inline-block', font: `500 12px ${FONT}`, color: tier === 'identified' ? C.green : C.faint, background: tier === 'identified' ? C.fillKnown : C.fillNeutral, padding: '3px 10px', borderRadius: 7, whiteSpace: 'nowrap' }}>{rdType(o)}</span>
      </div>
      <div style={{ font: `500 12px ${MONO}`, color: (o.open_ports || []).length ? C.mono : C.faint }}>{(o.open_ports || []).length ? o.open_ports.join(', ') : '—'}</div>
      <div style={{ font: `500 12.5px ${FONT}` }}>{resultCell}</div>
    </div>
  );
}

// Full device details as a centered popup over a blurred backdrop.
function RunDeviceModal({ o, onClose }: { o: any; onClose: () => void }) {
  useEffect(() => {
    const h = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose(); };
    document.addEventListener('keydown', h);
    const prev = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    return () => { document.removeEventListener('keydown', h); document.body.style.overflow = prev; };
  }, [onClose]);
  const dash = (v: any) => (v === 0 || (v != null && v !== '')) ? v : '—';
  const tier = rdTier(o);
  const confColor = o.confidence_label === 'High' ? C.green : o.confidence_label === 'Medium' ? '#a06a12' : C.faint;
  const Field = ({ label, value, mono }: { label: string; value: React.ReactNode; mono?: boolean }) => (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
      <span style={{ font: `600 10px ${FONT}`, letterSpacing: '.06em', textTransform: 'uppercase', color: C.label }}>{label}</span>
      <span style={{ font: `500 13px ${mono ? MONO : FONT}`, color: C.ink, wordBreak: 'break-word' }}>{value}</span>
    </div>
  );
  return (
    <div onClick={onClose}
      style={{ position: 'fixed', inset: 0, zIndex: 200, background: 'rgba(18,53,44,.30)', backdropFilter: 'blur(4px)', WebkitBackdropFilter: 'blur(4px)', display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 24 }}>
      <div onClick={(e) => e.stopPropagation()}
        style={{ width: 'min(700px, 96vw)', maxHeight: '88vh', overflowY: 'auto', background: '#fff', border: `1px solid ${C.bCard}`, borderRadius: 18, boxShadow: '0 30px 80px -20px rgba(18,53,44,.45)' }}>
        <div style={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', gap: 16, padding: '22px 24px 16px', borderBottom: `1px solid ${C.bLine}` }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 11, minWidth: 0 }}>
            <span title={tier === 'partial' ? 'Found — device type not yet identified' : tier === 'dark' ? 'Unidentified — IP/MAC only' : 'Identified device type'} style={{ width: 10, height: 10, borderRadius: '50%', background: RD_TIER_DOT[tier], flex: 'none' }} />
            <div style={{ minWidth: 0 }}>
              <div style={{ font: `700 18px ${FONT}`, color: C.ink, overflow: 'hidden', textOverflow: 'ellipsis' }}>{rdHeading(o)}</div>
              <div style={{ font: `500 12.5px ${MONO}`, color: C.mono, marginTop: 2 }}>{o.ip_address}</div>
            </div>
          </div>
          <button onClick={onClose} aria-label="Close"
            style={{ border: 'none', background: C.fillNeutral, color: C.muted, width: 30, height: 30, borderRadius: 8, cursor: 'pointer', fontSize: 15, flex: 'none' }}>✕</button>
        </div>
        <div style={{ padding: '20px 24px 24px', display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(200px, 1fr))', gap: '18px 22px' }}>
          <Field label="Device name" value={dash(o.device_name || o.host_name)} />
          <Field label="Device type" value={<span style={{ display: 'inline-block', font: `600 12px ${FONT}`, color: tier === 'identified' ? C.green : C.faint, background: tier === 'identified' ? C.fillKnown : C.fillNeutral, padding: '3px 10px', borderRadius: 7 }}>{rdType(o)}</span>} />
          <Field label="Confidence" value={o.confidence_label ? <span style={{ color: confColor, fontWeight: 700 }}>{o.confidence_label}{o.confidence != null ? ` (${o.confidence})` : ''}</span> : '—'} />
          <Field label="MAC address" mono value={<>{o.mac_address || '—'}{o.mac_randomized ? <span style={{ font: `600 9px ${FONT}`, color: '#a06a12', background: '#fbf1dc', borderRadius: 5, padding: '1px 6px', marginLeft: 6 }}>RANDOMIZED</span> : null}</>} />
          <Field label="Vendor" value={dash(o.vendor)} />
          <Field label="Open ports" mono value={(o.open_ports || []).length ? o.open_ports.join(', ') : '—'} />
          <Field label="Services" value={(o.services || []).length ? o.services.join(', ') : '—'} />
          <Field label="OS" value={dash(o.asset_os_family ? _cap(o.asset_os_family) : (o.os_guess ? (RD_OS[o.os_guess] || _cap(o.os_guess)) : null))} />
          <Field label="Model / Firmware" value={dash(o.product)} />
          <Field label="Discovery sources" value={(o.discovery_sources || []).length ? o.discovery_sources.join(' + ') : '—'} />
          <Field label="Evidence" value={(o.evidence || []).length ? o.evidence.join(', ') : '—'} />
          <Field label="Vendor source" value={o.vendor_source === 'ieee_oui' ? 'IEEE OUI (MAC vendor)' : dash(o.vendor_source)} />
          <Field label="FQDN" value={dash(o.fqdn)} />
          <Field label="First seen" value={dash(o.created_at ? fmt(o.created_at) : null)} />
          <Field label="Last seen" value={dash(o.observed_at ? fmt(o.observed_at) : null)} />
          <Field label="Management status" value={RD_MGMT[o.resolution] || o.resolution} />
          <Field label="Result" value={RD_RES[o.resolution] || o.resolution} />
          <Field label="Asset ID" value={o.resolved_asset_id ? <a href={`/assets/${o.resolved_asset_id}`} style={{ color: C.green, fontWeight: 600 }}>#{o.resolved_asset_id}</a> : '—'} />
        </div>
      </div>
    </div>
  );
}

function RunDevices({ runId }: { runId: number }) {
  const q = useQuery({
    queryKey: ['disc-run-obs', runId],
    queryFn: async () => (await discoveryApi.runObservations(runId)).data.observations as any[],
  });
  const [query, setQuery] = useState('');
  const [ftype, setFtype] = useState('');
  const [openDark, setOpenDark] = useState(false);
  const [modal, setModal] = useState<any | null>(null);
  if (q.isLoading) return <div style={{ padding: '16px 20px', font: `500 13px ${FONT}`, color: C.muted2 }}>Loading devices…</div>;
  const obs = q.data ?? [];
  if (!obs.length) return <div style={{ padding: '16px 20px', font: `500 13px ${FONT}`, color: C.muted2 }}>No devices recorded for this run.</div>;

  const types = Array.from(new Set(obs.map(rdType))).sort();
  const matches = (o: any) => {
    if (ftype && rdType(o) !== ftype) return false;
    if (query) {
      const hay = [o.device_name, o.host_name, o.ip_address, o.mac_address, o.vendor, rdType(o), ...(o.services || [])].filter(Boolean).join(' ').toLowerCase();
      if (!hay.includes(query.toLowerCase())) return false;
    }
    return true;
  };
  const shown = obs.filter(matches);
  const bright = shown.filter((o) => rdTier(o) !== 'dark');
  const dark = shown.filter((o) => rdTier(o) === 'dark');
  const counts = { identified: 0, partial: 0, dark: 0 } as Record<RdTier, number>;
  obs.forEach((o) => { counts[rdTier(o)]++; });

  const inputStyle: React.CSSProperties = { border: `1px solid ${C.bInput}`, background: '#fff', color: C.ink, font: `500 13px ${FONT}`, padding: '9px 12px', borderRadius: 10, outline: 'none' };
  const HEAD = ['', 'IP Address', 'Device Name', 'Vendor', 'Type', 'Ports', 'Result'];

  return (
    <div style={{ background: '#fff', borderTop: `1px solid ${C.bLine}` }}>
      {/* filter bar (search + type) — preserved */}
      <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center', padding: '12px 20px', background: C.toolbarBg, borderBottom: `1px solid ${C.bLine}` }}>
        <div style={{ position: 'relative', display: 'flex', alignItems: 'center' }}>
          <span style={{ position: 'absolute', left: 11, color: '#9aa19a', fontSize: 12, pointerEvents: 'none' }}>{CS_ICONS.search}</span>
          <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search IP, name, MAC, vendor, service…" style={{ ...inputStyle, padding: '9px 12px 9px 30px', minWidth: 250 }} />
        </div>
        <select value={ftype} onChange={(e) => setFtype(e.target.value)} style={{ ...inputStyle, cursor: 'pointer' }}>
          <option value="">All types</option>
          {types.map((t) => <option key={t} value={t}>{t}</option>)}
        </select>
        <span style={{ font: `500 11.5px ${FONT}`, color: C.muted, marginLeft: 'auto' }}>
          <b style={{ color: C.green }}><O f={{ run: String(runId), tier: 'identified' }} n={counts.identified} label={`Run #${runId}: identified devices`} /></b> identified · <b style={{ color: '#a06a12' }}><O f={{ run: String(runId), tier: 'partial' }} n={counts.partial} label={`Run #${runId}: found, type unknown`} /></b> found · type unknown · <b style={{ color: C.faint }}><O f={{ run: String(runId), tier: 'dark' }} n={counts.dark} label={`Run #${runId}: unidentified devices`} /></b> unidentified
        </span>
      </div>

      {/* table — horizontally scrollable so every column stays separate & readable */}
      <div style={{ overflowX: 'auto' }}>
        <div style={{ minWidth: RD_MINW }}>
          <div style={{ display: 'grid', gridTemplateColumns: RD_GRID, alignItems: 'center', gap: 14, padding: '12px 18px', background: C.headBg, borderBottom: `1px solid ${C.bLine}`, font: `600 10.5px ${FONT}`, letterSpacing: '.05em', color: C.label, textTransform: 'uppercase' }}>
            {HEAD.map((h, i) => <div key={i}>{h}</div>)}
          </div>
          {bright.map((o) => <RunDeviceRow key={o.id} o={o} onOpen={() => setModal(o)} />)}
          {!bright.length && <div style={{ padding: 20, textAlign: 'center', color: C.faint, font: `500 12.5px ${FONT}` }}>No device matches these filters.</div>}
        </div>
      </div>

      {/* unidentified group — collapsed by default */}
      {dark.length > 0 && (
        <div style={{ margin: '10px 20px 16px', border: `1px dashed ${C.bInput}`, borderRadius: 12, overflow: 'hidden' }}>
          <div onClick={() => setOpenDark(!openDark)} style={{ padding: '10px 14px', cursor: 'pointer', display: 'flex', alignItems: 'center', gap: 9, font: `500 12px ${FONT}` }}>
            <span style={{ width: 8, height: 8, borderRadius: '50%', background: C.faint, flex: 'none' }} />
            <b>{dark.length} unidentified device{dark.length === 1 ? '' : 's'}</b>
            <span style={{ color: C.faint }}>— privacy-randomized MAC / answered no probe. IP + MAC is all a scan can learn.</span>
            <span style={{ marginLeft: 'auto', color: C.faint }}>{openDark ? '▾' : '▸'}</span>
          </div>
          {openDark && (
            <div style={{ overflowX: 'auto', borderTop: `1px solid ${C.bLine}` }}>
              <div style={{ minWidth: RD_MINW }}>
                {dark.map((o) => <RunDeviceRow key={o.id} o={o} onOpen={() => setModal(o)} />)}
              </div>
            </div>
          )}
        </div>
      )}
      {modal && <RunDeviceModal o={modal} onClose={() => setModal(null)} />}
    </div>
  );
}

function Runs() {
  const runs = useQuery({ queryKey: ['disc-runs-all'], queryFn: async () => (await discoveryApi.listRuns(undefined, 100)).data.runs as any[] });
  // Campaign names for the scan-history rows (reuses the cached campaigns query,
  // so no extra fetch) — a run was previously identifiable only by timestamp.
  const campaigns = useQuery({ queryKey: ['disc-campaigns'], queryFn: async () => (await discoveryApi.listCampaigns()).data.campaigns as any[] });
  const nameById = new Map((campaigns.data ?? []).map((c: any) => [c.id, c.name]));
  const methodById = new Map((campaigns.data ?? []).map((c: any) => [c.id, c.method]));
  const [open, setOpen] = useState<number | null>(null);
  const [method, setMethod] = useState<'all' | 'network' | 'easm'>('all');
  const [q, setQ] = useState('');
  const qc = useQueryClient();
  const delRun = useMutation({
    mutationFn: (id: number) => discoveryApi.deleteRun(id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['disc-runs-all'] });
      qc.invalidateQueries({ queryKey: ['disc-discovered-devices'] });
      qc.invalidateQueries({ queryKey: ['disc-inbox'] });
    },
  });
  const rowMethod = (r: any) => (methodById.get(r.campaign_id) === 'external' ? 'easm' : 'network');
  const dur = (r: any) => {
    if (!r.finished_at || !r.created_at) return '—';
    const s = Math.max(0, Math.round((new Date(r.finished_at).getTime() - new Date(r.created_at).getTime()) / 1000));
    return s >= 60 ? `${Math.floor(s / 60)}m ${s % 60}s` : `${s}s`;
  };
  const rows = (runs.data ?? []).filter((r: any) =>
    (method === 'all' || rowMethod(r) === method) &&
    (!q || (String(nameById.get(r.campaign_id) || '') + ' ' + r.id).toLowerCase().includes(q.toLowerCase())));
  return (
    <div className="disc-cc">
      <div className="page-line"><div><h2>Scan history</h2><p>Network discovery brings devices. EASM brings apex domains, subdomains and public exposure evidence.</p></div></div>
      <section className="panel">
        <div className="toolbar">
          <div className="method-filter">
            {(['all', 'network', 'easm'] as const).map((m) => (
              <button key={m} className={method === m ? 'active' : ''} onClick={() => setMethod(m)}>{m === 'all' ? 'All' : m === 'network' ? 'Network' : 'EASM'}</button>
            ))}
          </div>
          <input className="input" placeholder="Search run or campaign" value={q} onChange={(e) => setQ(e.target.value)} />
          <select className="select"><option>Any status</option><option>Succeeded</option><option>Failed</option><option>Running</option></select>
        </div>
        <div className="table-wrap">
          {runs.isLoading ? <div style={{ padding: 24 }}><Empty text="Loading…" /></div> : rows.length === 0 ? <div style={{ padding: 24 }}><Empty text="No scans match this filter." /></div> : (
            <table className="data-table">
              <thead><tr>{['', 'When', 'Campaign', 'Method', 'Status', 'Observed', 'Inventory action', 'Exceptions', 'Duration'].map((h) => <th key={h}>{h}</th>)}</tr></thead>
              <tbody>
                {rows.map((r: any) => {
                  const m = rowMethod(r);
                  return (
                    <Fragment key={r.id}>
                      <tr className="clickable" onClick={() => setOpen(open === r.id ? null : r.id)}>
                        <td data-arrow>{open === r.id ? '▾' : '▸'}</td>
                        <td>{fmt(r.finished_at || r.created_at)}</td>
                        <td><b>{nameById.get(r.campaign_id) || `#${r.campaign_id}`}</b><span className="sub">Run #{r.id}</span></td>
                        <td><span className={'pill ' + (m === 'easm' ? 'pill-amber' : 'pill-blue')}>{m === 'easm' ? 'External EASM' : 'Network discovery'}</span></td>
                        <td><span className={'pill ' + (r.status === 'succeeded' ? 'pill-green' : r.status === 'failed' ? 'pill-red' : r.status === 'running' ? 'pill-blue' : 'pill-gray')}>{r.status}</span></td>
                        <td><O f={{ run: String(r.id) }} n={r.hosts_seen ?? 0} label={`Found by run #${r.id}`} /> {m === 'easm' ? 'hostnames' : 'devices'}</td>
                        <td>{(r.in_inventory ?? 0) > 0 ? <><O f={{ run: String(r.id), resolution: 'created' }} n={r.in_inventory} label={`Added to inventory, run #${r.id}`} /> adopted</> : (r.assets_new ?? 0) > 0 ? `${r.assets_new} new` : 'Connect or adopt'}</td>
                        <td><O f={{ run: String(r.id), resolution: 'unclaimed' }} n={r.awaiting_login ?? 0} label={`Awaiting login, run #${r.id}`} /></td>
                        <td>{dur(r)}
                          <button title="Delete this scan"
                            onClick={(e) => { e.stopPropagation(); if (confirm(`Delete run #${r.id}? This removes the scan record and its discovered devices — adopted assets stay in inventory.`)) delRun.mutate(r.id); }}
                            style={{ marginLeft: 10, border: 'none', background: 'transparent', cursor: 'pointer', color: '#b91c1c', fontSize: 14 }}>🗑</button>
                        </td>
                      </tr>
                      {open === r.id && (
                        <tr className="row-detail"><td colSpan={9} style={{ padding: 0 }}>
                          {r.error ? <div className="notice" style={{ margin: 12 }}><div>!</div><div><b>Run note</b><p>{r.error}</p></div></div> : <RunDevices runId={r.id} />}
                        </td></tr>
                      )}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          )}
        </div>
      </section>
    </div>
  );
}

/* ─── Credentials ──────────────────────────────────────────────────── */

// The saved-logins ledger. Adding a login happens in ONE place — the
// "＋ Add connection → Agentless" popup — so this is management only: see what
// exists, see what it covers, revoke it.
// Saved logins, grouped by the kind of thing they log into so the list stays
// readable as every asset type starts saving here (not just Windows/Linux).
const CRED_CATEGORIES: { key: string; label: string; hint: string }[] = [
  { key: 'host',     label: 'Hosts',           hint: 'Windows & Linux servers (WinRM / SSH)' },
  { key: 'database', label: 'Databases',       hint: 'PostgreSQL · MySQL · SQL Server · Oracle' },
  { key: 'cloud',    label: 'Cloud accounts',  hint: 'AWS · Azure · DigitalOcean' },
  { key: 'network',  label: 'Network devices', hint: 'Cisco / SSH network gear' },
  { key: 'identity', label: 'Identity',        hint: 'Active Directory / LDAP' },
  { key: 'cluster',  label: 'Clusters',        hint: 'Kubernetes' },
];

function Credentials() {
  const qc = useQueryClient();
  const [editing, setEditing] = useState<DbLogin | null>(null);
  const creds = useQuery({ queryKey: ['disc-creds'], queryFn: async () => (await discoveryApi.listCredentials()).data.credentials as any[] });
  const refresh = () => qc.invalidateQueries({ queryKey: ['disc-creds'] });
  const del = useMutation({ mutationFn: (id: number) => discoveryApi.deleteCredential(id), onSuccess: refresh,
    onError: (e: any) => alert(e?.response?.data?.detail || 'Could not delete this login.') });
  const list = creds.data ?? [];
  const byCat: Record<string, any[]> = {};
  for (const c of list) { const k = c.category || 'host'; (byCat[k] ||= []).push(c); }

  return (
    <div className="as-card" style={{ padding: '18px 20px' }}>
      <SectionHead title="Saved logins"
        note="Reusable logins for every kind of asset. You enter one once when you connect — it's kept here so you never re-type it. Secrets are encrypted and never shown again." />

      {creds.isLoading ? <Empty text="Loading…" /> : list.length === 0 ? (
        <Empty text="No saved logins yet." hint="Connect anything via ＋ Add connection and its login is saved here automatically — Windows, Linux, database, cloud, all of it." />
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
          {CRED_CATEGORIES.filter((cat) => (byCat[cat.key] || []).length > 0).map((cat) => (
            <div key={cat.key}>
              <div style={{ display: 'flex', alignItems: 'baseline', gap: 8, marginBottom: 6 }}>
                <span style={{ fontWeight: 700, fontSize: 13, color: 'var(--as-ink)' }}>{cat.label}</span>
                <span style={{ fontSize: 11.5, color: 'var(--as-faint)' }}>{cat.hint}</span>
                <span style={{ marginLeft: 'auto', fontSize: 11.5, color: 'var(--as-faint)' }}>{byCat[cat.key].length}</span>
              </div>
              <div style={{ overflowX: 'auto', border: '1px solid var(--as-line, #e8e4dc)', borderRadius: 8 }}>
                <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
                  <thead><tr>{['Name', 'Type', 'Username', 'Applies to', ''].map((h) => <th key={h} style={th}>{h}</th>)}</tr></thead>
                  <tbody>
                    {byCat[cat.key].map((c) => (
                      <tr key={c.id}>
                        <td style={{ ...td, fontWeight: 600, color: 'var(--as-ink)' }}>
                          {c.name}
                          {c.has_secret && <ShieldCheck size={12} style={{ marginLeft: 6, verticalAlign: -1, color: 'var(--as-good)' }} />}
                        </td>
                        <td style={{ ...td, textTransform: 'uppercase', fontSize: 11.5 }}>{c.kind}</td>
                        <td className="as-mono" style={td}>{c.username || '—'}</td>
                        <td style={td}>{(c.applies_to_cidrs && c.applies_to_cidrs.length) ? c.applies_to_cidrs.join(', ') : c.tried_on_every_device ? <span style={{ color: 'var(--as-orange, #b45309)', fontWeight: 600 }} title="Edit or re-save this login with subnets to limit it">Tried on every device</span> : (cat.key === 'host' ? 'Any host' : 'Account-wide')}</td>
                        <td style={{ ...td, whiteSpace: 'nowrap' }}>
                          <button className="as-btn as-btn-secondary" style={{ padding: '4px 8px', fontSize: 11.5, marginRight: 6 }} data-edit-login={c.id}
                            title={`Edit login "${c.name}": change ${DB_LOGIN_KINDS.includes(c.kind) ? 'host, port, user or password' : 'user, password or port'} (tested before saving)`}
                            aria-label={`Edit login ${c.name}`} onClick={() => setEditing(c)}><Pencil size={11} /> Edit</button>
                          <button className="as-btn as-btn-secondary" style={{ padding: '4px 8px', fontSize: 11.5 }} data-delete-login={c.id}
                            title={`Delete login "${c.name}"`} aria-label={`Delete login ${c.name}`}
                            disabled={del.isPending} onClick={() => { if (confirm(`Delete login "${c.name}"?`)) del.mutate(c.id); }}><Trash2 size={11} aria-hidden /></button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          ))}
        </div>
      )}
      {editing && <EditDbLogin login={editing} onClose={() => { setEditing(null); refresh(); }} />}
    </div>
  );
}

// Agentless → Windows / Linux. This is the discovery→inventory bridge: the
// campaign already swept the range and parked the devices, so this form asks
// for the ONE thing still missing — the login — and then runs it against what
// discovery found. Devices that accept it get profiled (OS, hardware, software,
// posture) and a CIS-capable connection off the same credential; devices that
// reject it are skipped and stay in the queue.
//
// The subnet restriction is NOT asked for: it is derived from the campaign
// scopes that produced the devices. It stays available under Advanced because
// an unscoped domain credential is tried against every discovered device, and
// enough failures in a row trips AD account-lockout policy.
function HostLoginForm({ platform, onSaved }: { platform: 'windows' | 'linux'; onSaved: () => void }) {
  const isWin = platform === 'windows';
  const kind = isWin ? 'winrm' : 'ssh';
  const qc = useQueryClient();

  const campaigns = useQuery({
    queryKey: ['disc-campaigns'],
    queryFn: async () => (await discoveryApi.listCampaigns()).data.campaigns as any[],
  });
  const devices = useQuery({
    queryKey: ['disc-discovered-devices'],
    queryFn: async () => (await discoveryApi.discoveredDevices()).data.devices as any[],
  });
  // Only devices of THIS transport that are not yet in inventory are candidates
  // — that is the number this credential can actually change.
  const waiting = (devices.data ?? []).filter(
    (d: any) => !d.asset_id && d.transport === platform,
  ).length;

  // Every non-excluded CIDR the tenant's campaigns already sweep.
  const campaignCidrs: string[] = Array.from(new Set(
    (campaigns.data ?? []).flatMap((c: any) => (c.scopes ?? [])
      .filter((s: any) => s.kind === 'cidr' && !s.exclude)
      .map((s: any) => s.value as string)),
  ));

  const [f, setF] = useState({
    name: isWin ? 'Windows domain login' : 'Linux SSH login',
    username: '', secret: '', domain: '', cidrs: '', priority: '100',
  });
  const set = (k: string, v: string) => setF((p) => ({ ...p, [k]: v }));
  const [advanced, setAdvanced] = useState(false);
  // Subnets by default (the campaign ranges); trying the login on every device is an explicit choice.
  const [everywhere, setEverywhere] = useState(false);
  const restrict = !everywhere;
  const noSubnets = restrict && !f.cidrs.trim() && campaignCidrs.length === 0;
  const [saved, setSaved] = useState(false);
  const [sweepMsg, setSweepMsg] = useState<string | null>(null);

  const create = useMutation({
    mutationFn: () => discoveryApi.createCredential({
      name: f.name.trim(), kind, username: f.username.trim(), secret: f.secret,
      domain: f.domain.trim() || undefined,
      // Scoped to the campaign ranges unless the operator chose every device (the server refuses an empty list otherwise).
      applies_to_cidrs: restrict
        ? (f.cidrs.trim() ? f.cidrs.split(',').map((s) => s.trim()).filter(Boolean) : campaignCidrs)
        : undefined,
      try_every_device: everywhere,
      priority: Number(f.priority) || 100,
    }),
    onSuccess: () => {
      setSaved(true);
      qc.invalidateQueries({ queryKey: ['disc-creds'] });
      qc.invalidateQueries({ queryKey: ['disc-discovered-devices'] });
      onSaved();
    },
  });

  const [sweeping, setSweeping] = useState(false);
  const sweep = useMutation({
    // Scoped to what was just saved: a Windows login is only ever offered to
    // Windows devices, a Linux one only to Linux.
    mutationFn: () => discoveryApi.connectAllDiscovered(kind as 'winrm' | 'ssh'),
    onSuccess: (r: any) => {
      setSweepMsg(r.data?.message || 'Trying your login on the discovered devices…');
      setSweeping(true);
      qc.invalidateQueries({ queryKey: ['disc-discovered-devices'] });
    },
    onError: (e: any) => setSweepMsg(e?.response?.data?.detail || 'Could not start the sweep.'),
  });

  const label: React.CSSProperties = { fontSize: 11.5, fontWeight: 600, color: 'var(--as-secondary)', display: 'block', marginBottom: 4 };

  if (saved) {
    return (
      <div style={{ padding: '20px 4px' }}>
        <div style={{ fontSize: 15, fontWeight: 700, color: 'var(--as-ink)', marginBottom: 6 }}>
          <Check size={16} style={{ marginRight: 6, verticalAlign: -3, color: 'var(--as-good)' }} />Login saved
        </div>
        <p style={{ fontSize: 12.5, color: 'var(--as-secondary)', lineHeight: 1.6, margin: '0 0 14px', maxWidth: 620 }}>
          {waiting > 0 ? (
            <>
              <strong>{waiting}</strong> discovered {waiting === 1 ? 'device is' : 'devices are'} still unprofiled.
              Run the login against them now — the ones that accept it are read for OS, hardware,
              software and posture, and land in IT Asset Inventory fully populated. The ones that
              reject it are skipped and stay in the queue.
            </>
          ) : (
            <>No unprofiled devices are waiting right now. The login is stored and will be applied automatically the next time a campaign finds something.</>
          )}
        </p>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          {waiting > 0 && (
            <button className="as-btn as-btn-primary" disabled={sweep.isPending} onClick={() => sweep.mutate()}>
              {sweep.isPending ? 'Starting…' : `Try it on ${waiting} discovered ${waiting === 1 ? 'device' : 'devices'}`}
            </button>
          )}
          <button className="as-btn as-btn-secondary" onClick={() => { setSaved(false); setSweepMsg(null); setF({ ...f, username: '', secret: '' }); }}>
            Add another login
          </button>
          {sweepMsg && <span style={{ fontSize: 12.5, color: 'var(--as-secondary)' }}>{sweepMsg}</span>}
        </div>
        <SweepProgress active={sweeping} onIdle={() => {
          setSweeping(false);
          qc.invalidateQueries({ queryKey: ['disc-discovered-devices'] });
        }} />
      </div>
    );
  }

  return (
    <div style={{ padding: '4px 4px 8px' }}>
      <p style={{ fontSize: 12.5, color: 'var(--as-secondary)', lineHeight: 1.6, margin: '0 0 14px', maxWidth: 620 }}>
        Discovery has already found the devices — this is the login it uses to read them.
        {waiting > 0 && <> <strong>{waiting}</strong> {isWin ? 'Windows' : 'Linux'} {waiting === 1 ? 'device is' : 'devices are'} waiting for one.</>}
      </p>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))', gap: 12 }}>
        <div><label style={label}>Name</label><input className="as-input" value={f.name} onChange={(e) => set('name', e.target.value)} /></div>
        <div><label style={label}>Username</label><input className="as-input" value={f.username} onChange={(e) => set('username', e.target.value)} placeholder={isWin ? 'svc_scan' : 'root'} /></div>
        <div><label style={label}>{isWin ? 'Password' : 'Password or key'}</label><input className="as-input" type="password" value={f.secret} onChange={(e) => set('secret', e.target.value)} /></div>
        {isWin && <div><label style={label}>Domain (optional)</label><input className="as-input" value={f.domain} onChange={(e) => set('domain', e.target.value)} placeholder="CORP" /></div>}
      </div>

      <button
        onClick={() => setAdvanced((v) => !v)}
        style={{ marginTop: 12, background: 'none', border: 'none', padding: 0, cursor: 'pointer', fontSize: 12, fontWeight: 600, color: 'var(--as-blue)' }}>
        {advanced ? '− Hide advanced' : '+ Advanced — which devices this login is tried on'}
      </button>

      {advanced && (
        <div style={{ marginTop: 10, padding: 14, border: '1px solid var(--as-border)', borderRadius: 10, background: 'var(--as-subtle)' }}>
          <label style={{ display: 'flex', gap: 8, alignItems: 'flex-start', fontSize: 12.5, color: 'var(--as-secondary)', cursor: 'pointer' }}>
            <input type="checkbox" checked={everywhere} style={{ marginTop: 3 }}
              onChange={(e) => setEverywhere(e.target.checked)} />
            <span>
              Try this login on every device discovery finds.
              <span style={{ display: 'block', color: 'var(--as-faint)', fontSize: 11.5, marginTop: 3, lineHeight: 1.5 }}>
                Off by default: the login is only tried on the subnets below. A domain account that
                fails on many devices can trip account-lockout policy, and the password is offered to
                every device found.
              </span>
            </span>
          </label>
          {restrict && (
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 12, marginTop: 12 }}>
              <div>
                <label style={label}>Subnets</label>
                <input className="as-input" value={f.cidrs} onChange={(e) => set('cidrs', e.target.value)} placeholder="10.0.0.0/24, 10.1.0.0/24" />
                <div style={{ fontSize: 11, color: 'var(--as-faint)', marginTop: 4 }}>
                  {campaignCidrs.length > 0
                    ? <>Pre-filled from your campaign scopes ({campaignCidrs.join(', ')}).</>
                    : <>No campaign CIDR scopes found — enter them manually.</>}
                </div>
              </div>
              <div><label style={label}>Priority</label><input className="as-input" value={f.priority} onChange={(e) => set('priority', e.target.value)} />
                <div style={{ fontSize: 11, color: 'var(--as-faint)', marginTop: 4 }}>Lower number wins when two logins cover the same device.</div>
              </div>
            </div>
          )}
        </div>
      )}

      <div style={{ display: 'flex', gap: 8, marginTop: 16, alignItems: 'center', flexWrap: 'wrap' }}>
        <button className="as-btn as-btn-primary"
          disabled={!f.name.trim() || !f.username.trim() || !f.secret || noSubnets || create.isPending}
          onClick={() => create.mutate()}>
          {create.isPending ? 'Saving…' : 'Save login'}
        </button>
        <span style={{ fontSize: 11.5, color: 'var(--as-faint)' }}>Encrypted on save and never shown again.</span>
        {noSubnets && (
          <button onClick={() => setAdvanced(true)} style={{ background: 'none', border: 'none', padding: 0, cursor: 'pointer', fontSize: 12.5, color: 'var(--as-danger-text)' }}>
            Add the subnets this login is for, or choose every device (Advanced).
          </button>
        )}
        {create.isError && <span style={{ fontSize: 12.5, color: 'var(--as-danger-text)' }}>{(create.error as any)?.response?.data?.detail || 'Could not save.'}</span>}
      </div>
    </div>
  );
}

/* ─── Shell ────────────────────────────────────────────────────────── */

/* ─── Pipeline shell ───────────────────────────────────────────────────
   One page, three numbered steps in order, instead of scattered tabs:
     ① Discover  (Campaigns + host logins)   → find the devices
     ② Review    (Inbox + Scan history)       → see what was found
     ③ Connect   (Connect wizard)             → add what a scan can't find
   Each step just reuses the same components the tabs used to hold. */

// A discovered device's pre-filled connect form: IP + platform come from the
// scan, the operator only adds a login and approves.
function ConnectDeviceForm({ device, onDone }: { device: any; onDone: () => void }) {
  const qc = useQueryClient();
  const [f, setF] = useState({ username: '', password: '', domain: '', port: '', database: '' });
  const [err, setErr] = useState<string | null>(null);
  const isWin = device.transport === 'windows';
  // Doors this device actually exposes: a host login (WinRM/SSH) and/or a typed
  // service the sweep saw listening (PostgreSQL on 5432, LDAP on 389…). Each kind
  // connects through its OWN door with its OWN credential.
  const svcs: any[] = device.service_suggestions || [];
  // SNMP (v2c) is always offered as a connect option: it is UDP/161, so the TCP
  // sweep never suggests it, but network gear / printers speak it. Community
  // string only, no username.
  const SNMP_SVC = { kind: 'snmp', integration_type: 'snmp_v2c', label: 'SNMP', port: 161, default_port: 161 };
  const svcsAll: any[] = svcs.some((s) => s.kind === 'snmp') ? svcs : [...svcs, SNMP_SVC];
  const hostOk = device.transport === 'windows' || device.transport === 'linux';
  const [mode, setMode] = useState<string>(hostOk ? 'host' : (svcsAll[0]?.kind || 'host'));
  const svc = svcsAll.find((s) => s.kind === mode);
  // WMI is an alternate Windows transport (DCOM) — same Windows login, routed to
  // the WMI collector when WinRM is off. 'wmi' mode goes through the host path.
  const isWmi = mode === 'wmi';
  const hostTransport = isWmi ? 'wmi' : (device.transport || undefined);
  // What the panel calls the current door (host modes have no svc entry).
  const hostLabel = isWmi ? 'WMI (Windows · DCOM)' : (isWin ? 'WinRM (Windows)' : 'SSH (Linux)');
  const hostCredLabel = isWmi ? 'Windows' : (isWin ? 'WinRM' : 'SSH');
  // Saved logins that fit this host — so siblings sharing a domain account
  // reuse the login instead of re-typing it (the "Window B/C use Window A's
  // account" case). Kind = the credential type for the current mode.
  const credKind = svc ? svc.kind : (isWin ? 'winrm' : 'ssh');
  const applicableQ = useQuery({
    queryKey: ['disc-applicable', device.ip_address, credKind],
    queryFn: async () => (await discoveryApi.applicableCredentials(device.ip_address, credKind)).data,
    enabled: !!device.ip_address,
  });
  const saved = applicableQ.data?.credentials || [];
  const [addNew, setAddNew] = useState(false);
  // Show the credential form only when there's no saved login to reuse, or the
  // operator explicitly chose to enter a different one.
  const showForm = addNew || (!applicableQ.isLoading && saved.length === 0);
  const m = useMutation({
    // Typed service → its own collector. Otherwise the host path:
    // already in inventory → re-collect onto that asset; not yet → promote the
    // observation, which only creates the asset if the login succeeds. A
    // credential_id reuses a saved login (no username/password needed).
    mutationFn: (opts?: { credential_id?: number }) => {
      const cid = opts?.credential_id;
      const port = f.port ? Number(f.port) : (svc?.default_port || undefined);
      return svc
        ? discoveryApi.connectService(device.observation_id, cid
            ? { kind: svc.kind, credential_id: cid, port, database: f.database || undefined }
            : { kind: svc.kind, username: f.username || undefined, password: f.password, port, database: f.database || undefined })
        : device.asset_id
        ? discoveryApi.reconnectAsset(device.asset_id, cid
            ? { credential_id: cid, transport: hostTransport }
            : { username: f.username, password: f.password, domain: f.domain || undefined, transport: hostTransport })
        : discoveryApi.connectDevice(device.observation_id, cid
            ? { credential_id: cid, transport: hostTransport }
            : { username: f.username, password: f.password, domain: f.domain || undefined, transport: hostTransport });
    },
    onSuccess: (res: any) => {
      // Refresh the queue AND inventory on every success — a connect can create/
      // update the asset even when the deep read only partially completes, so the
      // row must reflect the new state without a manual reload.
      qc.invalidateQueries({ queryKey: ['disc-discovered-devices'] });
      qc.invalidateQueries({ queryKey: ['disc-inbox'] });
      qc.invalidateQueries({ queryKey: ['inventory-assets'] });
      qc.invalidateQueries({ queryKey: ['assets'] });
      if (res.data?.collected) onDone();
      else setErr(res.data?.error || 'Login saved, but the device could not be read. Check it and retry.');
    },
    onError: (e: any) => setErr(e?.response?.data?.detail || 'Could not connect.'),
  });
  const label: React.CSSProperties = { fontSize: 11.5, fontWeight: 600, color: 'var(--as-secondary)', display: 'block', marginBottom: 4 };
  return (
    <div style={{ padding: '14px 16px', background: 'var(--as-subtle)', borderTop: '1px solid var(--as-row)' }}>
      <div style={{ fontSize: 12.5, color: 'var(--as-secondary)', marginBottom: 10 }}>
        Connecting <strong style={{ color: 'var(--as-ink)' }}>{device.name || device.ip_address}</strong>
        {' · '}<span className="as-mono">{device.ip_address}</span>
        {' · '}{svc ? `${svc.label} (port ${svc.default_port})` : hostLabel}
        {' '}<span style={{ color: 'var(--as-faint)' }}>— pre-filled from the scan</span>
      </div>
      {/* "Connect as" — the sweep may have found MORE than one door on this box
          (a Windows host that also runs PostgreSQL). Each choice uses its own
          credential kind and produces a different asset model. */}
      {(svcsAll.length > 0) && (
        <div style={{ marginBottom: 10 }}>
          <label style={label}>Connect as</label>
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
            {(hostOk ? [{ kind: 'host', label: isWin ? 'Windows host (WinRM)' : 'Linux host (SSH)' }] : [])
              .concat(isWin ? [{ kind: 'wmi', label: 'WMI (Windows · DCOM)' }] : [])
              .concat(svcsAll.map((s: any) => ({ kind: s.kind, label: `${s.label} · ${s.port}` }))).map((o: any) => (
              <button key={o.kind} onClick={() => setMode(o.kind)}
                style={{ border: `1px solid ${mode === o.kind ? 'var(--as-good)' : 'var(--as-border)'}`,
                  background: mode === o.kind ? 'var(--as-good-bg, #EFF5FA)' : '#fff',
                  color: mode === o.kind ? 'var(--as-good)' : 'var(--as-secondary)',
                  font: '600 12px inherit', padding: '6px 12px', borderRadius: 8, cursor: 'pointer' }}>
                {o.label}
              </button>
            ))}
          </div>
        </div>
      )}
      {/* Reuse: saved logins that fit this host — one click, no re-entry. This
          is the sibling case (Window B/C reuse Window A's domain account). */}
      {saved.length > 0 && !showForm && (
        <div style={{ marginBottom: 12 }}>
          <label style={label}>Saved {svc ? svc.label : hostCredLabel} login{saved.length > 1 ? 's' : ''} — reuse, no re-entry <span style={{ color: 'var(--as-faint)', fontWeight: 500 }}>(only {svc ? svc.label : hostCredLabel} logins are ever shown here)</span></label>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            {saved.map((c: any) => (
              <button key={c.id} disabled={m.isPending} onClick={() => { setErr(null); m.mutate({ credential_id: c.id }); }}
                style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, border: '1px solid var(--as-border)', background: '#fff', borderRadius: 8, padding: '8px 12px', cursor: 'pointer', textAlign: 'left' }}>
                <span style={{ minWidth: 0 }}>
                  <span style={{ display: 'block', fontWeight: 600, fontSize: 12.5, color: 'var(--as-ink)' }}>{c.username || c.name}</span>
                  <span style={{ display: 'block', fontSize: 11, color: 'var(--as-faint)' }}>{c.name}{c.covers_host ? ' · covers this host' : c.tenant_wide ? ' · applies to any host' : ' · same account, saved elsewhere'}</span>
                </span>
                <span style={{ fontSize: 11.5, fontWeight: 600, color: 'var(--as-good)' }}>{m.isPending ? '…' : 'Use →'}</span>
              </button>
            ))}
          </div>
          <button onClick={() => setAddNew(true)} style={{ marginTop: 8, background: 'none', border: 'none', color: 'var(--as-link, #005B96)', font: '600 11.5px inherit', cursor: 'pointer', padding: 0 }}>＋ Enter a different login</button>
        </div>
      )}
      {showForm && (
        <>
          {!device.asset_id && (
            <div style={{ fontSize: 11.5, color: 'var(--as-faint)', marginBottom: 10, maxWidth: 620, lineHeight: 1.5 }}>
              {svc
                ? `This device is not in IT Asset Inventory yet. If the ${svc.label} login works it is inventoried as a ${svc.label} asset with its own component detail. If it fails, nothing is added.`
                : 'This device is not in IT Asset Inventory yet. If the login works it is scanned in depth and added with its OS, hardware and software. If it fails, nothing is added.'}
            </div>
          )}
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: 12 }}>
            {svc?.kind === 'snmp' ? (
              <div><label style={label}>Community string</label><input className="as-input" value={f.password} onChange={(e) => setF({ ...f, password: e.target.value })} placeholder="public" /></div>
            ) : (
              <>
                <div><label style={label}>{svc?.kind === 'k8s' ? 'Username (optional)' : 'Username'}</label><input className="as-input" value={f.username} onChange={(e) => setF({ ...f, username: e.target.value })} placeholder={svc ? (svc.kind === 'postgres' ? 'postgres' : svc.kind === 'mysql' ? 'root' : svc.kind === 'ldap' ? 'CN=svc,DC=corp,DC=local' : 'user') : (isWin ? 'Administrator' : 'root')} /></div>
                <div><label style={label}>{svc?.kind === 'k8s' ? 'Token' : 'Password'}</label><input className="as-input" type="password" value={f.password} onChange={(e) => setF({ ...f, password: e.target.value })} /></div>
                {!svc && isWin && <div><label style={label}>Domain (optional)</label><input className="as-input" value={f.domain} onChange={(e) => setF({ ...f, domain: e.target.value })} placeholder={device.host_name || 'CORP'} /></div>}
                {svc && <div><label style={label}>Port</label><input className="as-input" value={f.port} onChange={(e) => setF({ ...f, port: e.target.value })} placeholder={String(svc.default_port)} /></div>}
                {svc && ['postgres', 'mysql', 'mssql', 'oracle'].includes(svc.kind) && (
                  <div><label style={label}>Database (optional)</label><input className="as-input" value={f.database} onChange={(e) => setF({ ...f, database: e.target.value })} placeholder={svc.kind === 'postgres' ? 'postgres' : 'default'} /></div>
                )}
              </>
            )}
          </div>
          <div style={{ display: 'flex', gap: 8, marginTop: 12, alignItems: 'center', flexWrap: 'wrap' }}>
            <button className="as-btn as-btn-primary" disabled={!f.password || (!f.username && svc?.kind !== 'k8s' && svc?.kind !== 'snmp') || m.isPending} onClick={() => { setErr(null); m.mutate({}); }}>
              {m.isPending ? 'Connecting…' : (svc ? `Connect as ${svc.label}` : 'Approve & connect')}
            </button>
            <span style={{ fontSize: 11.5, color: 'var(--as-faint)' }}>
              {svc ? `Saves a ${svc.kind} login for this host and reads its ${svc.label} inventory.` : 'Saves a login for this one host and reads its OS + software.'}
            </span>
          </div>
        </>
      )}
      {err && <div style={{ marginTop: 10, fontSize: 12, color: 'var(--as-danger-text)' }}>{err}</div>}
    </div>
  );
}

// AI-assisted explainer for ONE device, shown as a POPUP. Two-phase for speed:
// the deterministic diagnosis (instant, backend rule engine) renders immediately;
// the AI-reworded prose swaps in when it arrives — so there is never a wait. The
// fix steps are always the deterministic, trusted ones.
function DeviceExplainerModal({ device, onClose }: { device: any; onClose: () => void }) {
  const det = useQuery({
    queryKey: ['disc-explain', device.observation_id, 'det'],
    queryFn: async () => (await discoveryApi.explainDevice(device.observation_id, false)).data,
    staleTime: 60_000,
  });
  const ai = useQuery({
    queryKey: ['disc-explain', device.observation_id, 'ai'],
    queryFn: async () => (await discoveryApi.explainDevice(device.observation_id, true)).data,
    staleTime: 60_000,
  });
  const d: any = ai.data ?? det.data;   // prefer AI once ready; steps are identical
  const sevColor = !d ? C.muted : d.severity === 'blocked' ? '#b4232a' : d.severity === 'ok' ? C.teal : d.severity === 'info' ? C.faint : C.amber;
  return (
    <div onClick={onClose} style={{ position: 'fixed', inset: 0, zIndex: 80, background: 'rgba(15,23,42,0.45)', backdropFilter: 'blur(2px)', display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 16 }}>
      <div onClick={(e) => e.stopPropagation()} style={{ width: '100%', maxWidth: 560, maxHeight: '85vh', overflow: 'auto', background: '#fff', borderRadius: 16, boxShadow: '0 20px 60px rgba(18,45,36,0.35)' }}>
        <div style={{ padding: '15px 20px', borderBottom: `1px solid ${C.bLine}`, display: 'flex', alignItems: 'center', gap: 10 }}>
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ font: `700 15px ${FONT}`, color: C.ink, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{device.host_name || device.name || device.ip_address}</div>
            <div style={{ font: `500 12px ${MONO}`, color: C.faint }}>{device.ip_address}</div>
          </div>
          <button onClick={onClose} aria-label="Close" style={{ background: 'none', border: 'none', cursor: 'pointer', fontSize: 22, color: C.muted, lineHeight: 1, padding: '0 2px' }}>×</button>
        </div>
        <div style={{ padding: '16px 20px' }}>
          {!d ? <div style={{ font: `500 13px ${FONT}`, color: C.muted }}>Reading this device…</div> : (
            <>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8, flexWrap: 'wrap' }}>
                <span style={{ width: 9, height: 9, borderRadius: 999, background: sevColor, flexShrink: 0 }} />
                <strong style={{ fontSize: 15, color: C.ink }}>{d.headline}</strong>
                {ai.data
                  ? <span style={{ fontSize: 10, fontWeight: 700, letterSpacing: .3, color: C.teal, border: `1px solid ${C.teal}`, borderRadius: 6, padding: '1px 6px' }}>AI</span>
                  : <span title="Ava’s built-in diagnosis. The AI wording is loading (or OPENAI_API_KEY is unset)." style={{ fontSize: 10, fontWeight: 700, letterSpacing: .3, color: C.faint, border: `1px solid ${C.bInput}`, borderRadius: 6, padding: '1px 6px' }}>RULES</span>}
              </div>
              <div style={{ fontSize: 13, color: C.muted2, lineHeight: 1.6, marginBottom: 14 }}>{d.why}</div>
              {Array.isArray(d.steps) && d.steps.length > 0 && (
                <ol style={{ margin: 0, paddingLeft: 18, display: 'flex', flexDirection: 'column', gap: 7 }}>
                  {d.steps.map((s: string, i: number) => (
                    <li key={i} style={{ fontSize: 13, color: C.ink, lineHeight: 1.55 }} dangerouslySetInnerHTML={{ __html: fmtStep(s) }} />
                  ))}
                </ol>
              )}
              <div style={{ marginTop: 14 }}>
                {d.lockout_risk
                  ? <span style={{ fontSize: 12, fontWeight: 600, color: '#b4232a' }}>⚠ Wrong-secret risk — each retry counts toward account lockout. Verify the login before trying again.</span>
                  : d.safe_to_retry
                    ? <span style={{ fontSize: 12, fontWeight: 600, color: C.teal }}>✓ Safe to retry — your login was never sent, so nothing can lock.</span>
                    : null}
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
}

// Render `code` spans in a step (anything in backticks) as monospace chips.
function fmtStep(s: string): string {
  const esc = s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  return esc.replace(/`([^`]+)`/g, '<code style="font-family:var(--mono, monospace);background:var(--as-row,#eee);padding:1px 5px;border-radius:5px;font-size:11.5px">$1</code>');
}

// Connect ONE device — shown as a POPUP (not an inline table expansion). The
// form inside already has the "Connect as" method picker (WinRM / WMI / SNMP),
// so this is where you choose the method + login for a single device.
function ConnectDeviceModal({ device, onClose, onDone }: { device: any; onClose: () => void; onDone: () => void }) {
  return (
    <div onClick={onClose} style={{ position: 'fixed', inset: 0, zIndex: 80, background: 'rgba(15,23,42,0.45)', backdropFilter: 'blur(2px)', display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 16 }}>
      <div onClick={(e) => e.stopPropagation()} style={{ width: '100%', maxWidth: 620, maxHeight: '88vh', overflow: 'auto', background: '#fff', borderRadius: 16, boxShadow: '0 20px 60px rgba(18,45,36,0.35)' }}>
        <div style={{ padding: '14px 18px', borderBottom: `1px solid ${C.bLine}`, display: 'flex', alignItems: 'center', gap: 10 }}>
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ font: `700 15px ${FONT}`, color: C.ink, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>Connect {device.host_name || device.name || device.ip_address}</div>
            <div style={{ font: `500 12px ${MONO}`, color: C.faint }}>{device.ip_address}</div>
          </div>
          <button onClick={onClose} aria-label="Close" style={{ background: 'none', border: 'none', cursor: 'pointer', fontSize: 22, color: C.muted, lineHeight: 1, padding: '0 2px' }}>×</button>
        </div>
        <ConnectDeviceForm device={device} onDone={onDone} />
      </div>
    </div>
  );
}

// The review-and-approve queue: every device discovery found, with IP + type
// pre-filled. Approve one → it's profiled. This is the discovery-driven Connect.
// Design tokens from the Connect-screen handoff (high-fidelity light theme).
// ── Connect-screen design tokens + primitives (exact React handoff) ──────────
const C = {
  pageBg: '#eceae3', card: '#fff', toolbarBg: '#faf9f5', headBg: '#f7f6f1',
  green: '#014A81', link: '#005B96', linkHover: '#014A81', ink: '#0F172A',
  teal: '#3279A3', tealDim: '#B3CDE0', amber: '#e0a92e', amberText: '#a06a12', amberFill: '#fbf1dc',
  dimDate: '#c98a5a', muted: '#67766f', muted2: '#5f6f69', muted3: '#7a8a84', label: '#8a9089',
  faint: '#a1a79f', mono: '#4a5a53', chipBg: '#e6e4db', fillKnown: '#EFF5FA', fillUnknown: '#eef0ea',
  fillNeutral: '#f0eee6', bCard: '#e4e2d9', bToggle: '#e0ded5', bTab: '#dddbd2', bInput: '#d8d6cc',
  bLine: '#ece9e0', bRow: '#f0eee6', bCheck: '#c3c1b6',
};
const FONT = "'Sora', sans-serif";
const MONO = "'IBM Plex Mono', monospace";
const CS_ICONS = { discover: '⊹', connect: '⚡', add: '+', search: '⌕', chevron: '▾', host: '🖥', ip: '⧉' };
const CS_GRID = '44px 1.7fr 1.15fr .95fr 1.35fr 1.15fr 118px';

const CsCheckbox = ({ checked, onChange }: { checked: boolean; onChange: () => void }) => (
  <span role="checkbox" aria-checked={checked} onClick={onChange}
    style={{ display: 'inline-block', width: 17, height: 17, borderRadius: 5, cursor: 'pointer',
      border: `1.5px solid ${checked ? C.teal : C.bCheck}`, background: checked ? C.teal : '#fff' }} />
);
const CsSelect = ({ value, onChange, children, style }: any) => (
  <div style={{ position: 'relative', ...style }}>
    <select value={value} onChange={onChange}
      style={{ appearance: 'none', WebkitAppearance: 'none', border: `1px solid ${C.bInput}`, background: '#fff',
        color: C.ink, font: `500 13.5px ${FONT}`, padding: '10px 36px 10px 14px', borderRadius: 11, cursor: 'pointer' }}>
      {children}
    </select>
    <span style={{ position: 'absolute', right: 14, top: '50%', transform: 'translateY(-50%)', pointerEvents: 'none', color: C.muted, fontSize: 11 }}>{CS_ICONS.chevron}</span>
  </div>
);
const CsPrimary = ({ children, onClick, disabled, style }: any) => (
  <button onClick={onClick} disabled={disabled}
    style={{ display: 'flex', alignItems: 'center', gap: 9, border: 'none', color: '#fff', font: `700 14px ${FONT}`,
      padding: '12px 22px', borderRadius: 11, cursor: disabled ? 'default' : 'pointer',
      background: disabled ? C.tealDim : C.teal, boxShadow: '0 2px 8px rgba(0,91,150,.28)', ...style }}>
    {children}
  </button>
);
function CsStat({ value, color, label }: { value: number; color: string; label: string }) {
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 2, alignItems: 'flex-end' }}>
      <span style={{ font: `700 24px ${FONT}`, color }}>{value}</span>
      <span style={{ font: `600 10.5px ${FONT}`, letterSpacing: '.06em', textTransform: 'uppercase', color: C.label }}>{label}</span>
    </div>
  );
}

// Fully custom dropdown (a native <select>'s option list can't be themed).
// Green selection, generous spacing, soft shadow, chevron flip, outside-click close.
function CsDropdown({ value, onChange, options, placeholder, minWidth }: {
  value: string; onChange: (v: string) => void;
  options: { value: string; label: string; sub?: string }[]; placeholder?: string; minWidth?: number;
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const h = (e: MouseEvent) => { if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false); };
    document.addEventListener('mousedown', h);
    return () => document.removeEventListener('mousedown', h);
  }, [open]);
  const selected = options.find((o) => o.value === value);
  return (
    <div ref={ref} style={{ position: 'relative' }}>
      <button onClick={() => setOpen((v) => !v)}
        style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, minWidth: minWidth || 170,
          border: `1px solid ${open ? C.green : C.bInput}`, background: '#fff', color: C.ink, font: `500 13.5px ${FONT}`,
          padding: '10px 14px', borderRadius: 11, cursor: 'pointer', boxShadow: open ? '0 0 0 3px rgba(13,92,72,.10)' : 'none', transition: 'border-color .12s, box-shadow .12s' }}>
        <span style={{ whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }} title={selected ? selected.label : placeholder}>{selected ? selected.label : (placeholder || '—')}</span>
        <span style={{ color: C.muted, fontSize: 11, transform: open ? 'rotate(180deg)' : 'none', transition: 'transform .15s' }}>{CS_ICONS.chevron}</span>
      </button>
      {open && (
        <div style={{ position: 'absolute', top: 'calc(100% + 6px)', left: 0, zIndex: 40, minWidth: '100%', maxHeight: 320, overflowY: 'auto',
          background: '#fff', border: `1px solid ${C.bInput}`, borderRadius: 13, padding: 6, boxShadow: '0 16px 40px -10px rgba(18,53,44,.28)' }}>
          {options.map((o) => {
            const on = o.value === value;
            return (
              <div key={o.value} onClick={() => { onChange(o.value); setOpen(false); }}
                onMouseEnter={(e) => { if (!on) (e.currentTarget as HTMLDivElement).style.background = C.fillKnown; }}
                onMouseLeave={(e) => { if (!on) (e.currentTarget as HTMLDivElement).style.background = 'transparent'; }}
                style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 14, padding: '9px 12px', borderRadius: 9, cursor: 'pointer',
                  font: `${on ? 600 : 500} 13.5px ${FONT}`, color: on ? C.green : C.ink, background: on ? C.fillKnown : 'transparent', whiteSpace: 'nowrap' }}>
                <span style={{ display: 'flex', flexDirection: 'column', gap: 1 }}>
                  <span>{o.label}</span>
                  {o.sub ? <span style={{ font: `500 11.5px ${FONT}`, color: C.faint }}>{o.sub}</span> : null}
                </span>
                {on && <span style={{ color: C.green, fontSize: 13 }}>✓</span>}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

// Multi-select login picker: tick one or more saved logins to try. Same look as
// CsDropdown but with checkboxes (a native <select> can't multi-select cleanly).
function CsLoginPicker({ options, selected, onToggle, onToggleAll, minWidth }: {
  options: { id: number; name: string; kind: string }[];
  selected: Set<number>; onToggle: (id: number) => void; onToggleAll: (checked: boolean) => void; minWidth?: number;
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const h = (e: MouseEvent) => { if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false); };
    document.addEventListener('mousedown', h);
    return () => document.removeEventListener('mousedown', h);
  }, [open]);
  const label = selected.size ? `Logins to try (${selected.size})` : 'Logins to try (auto)';
  const allOn = options.length > 0 && options.every((o) => selected.has(o.id));
  const someOn = options.some((o) => selected.has(o.id));
  return (
    <div ref={ref} style={{ position: 'relative' }}>
      <button onClick={() => setOpen((v) => !v)} title="Tick the saved login(s) to try — none ticked = best match per device"
        style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, minWidth: minWidth || 190, height: 32,
          border: `1px solid ${open ? C.green : C.bInput}`, background: '#fff', color: C.ink, font: `500 11.5px ${FONT}`,
          padding: '0 12px', borderRadius: 9, cursor: 'pointer', boxShadow: open ? '0 0 0 3px rgba(13,92,72,.10)' : 'none', transition: 'border-color .12s, box-shadow .12s' }}>
        <span style={{ whiteSpace: 'nowrap' }}>{label}</span>
        <span style={{ color: C.muted, fontSize: 11, transform: open ? 'rotate(180deg)' : 'none', transition: 'transform .15s' }}>{CS_ICONS.chevron}</span>
      </button>
      {open && (
        <div style={{ position: 'absolute', top: 'calc(100% + 6px)', left: 0, zIndex: 40, minWidth: 260, maxHeight: 320, overflowY: 'auto',
          background: '#fff', border: `1px solid ${C.bInput}`, borderRadius: 13, padding: 6, boxShadow: '0 16px 40px -10px rgba(18,53,44,.28)' }}>
          {options.length === 0 ? (
            <div style={{ padding: '10px 12px', font: `500 12.5px ${FONT}`, color: C.muted }}>No host login saved yet — use ＋ Add connection.</div>
          ) : (
            <>
              {options.length > 1 && (
                <label onMouseEnter={(e) => ((e.currentTarget as HTMLLabelElement).style.background = C.fillKnown)}
                  onMouseLeave={(e) => ((e.currentTarget as HTMLLabelElement).style.background = 'transparent')}
                  style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '9px 12px', borderRadius: 9, cursor: 'pointer', borderBottom: `1px solid ${C.bLine}`, marginBottom: 3 }}>
                  <input type="checkbox" checked={allOn} ref={(el) => { if (el) el.indeterminate = someOn && !allOn; }}
                    onChange={() => onToggleAll(!allOn)} style={{ width: 15, height: 15, accentColor: C.teal, cursor: 'pointer' }} />
                  <span style={{ font: `700 12.5px ${FONT}`, color: C.muted }}>Select all</span>
                </label>
              )}
              {options.map((o) => {
                const on = selected.has(o.id);
                return (
                  <label key={o.id} onMouseEnter={(e) => { if (!on) (e.currentTarget as HTMLLabelElement).style.background = C.fillKnown; }}
                    onMouseLeave={(e) => { if (!on) (e.currentTarget as HTMLLabelElement).style.background = 'transparent'; }}
                    style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '9px 12px', borderRadius: 9, cursor: 'pointer', background: on ? C.fillKnown : 'transparent' }}>
                    <input type="checkbox" checked={on} onChange={() => onToggle(o.id)} style={{ width: 15, height: 15, accentColor: C.teal, cursor: 'pointer' }} />
                    <span style={{ font: `${on ? 600 : 500} 13.5px ${FONT}`, color: on ? C.green : C.ink }}>{o.name}</span>
                    <span style={{ marginLeft: 'auto', font: `600 10px ${FONT}`, color: C.faint, textTransform: 'uppercase' }}>{o.kind}</span>
                  </label>
                );
              })}
              <div style={{ padding: '8px 12px 4px', marginTop: 4, borderTop: `1px solid ${C.bLine}`, font: `500 11px ${FONT}`, color: C.faint }}>
                {selected.size ? 'Only ticked logins are tried — matched to each device by type.' : 'None ticked → best matching login is auto-picked per device.'}
              </div>
            </>
          )}
        </div>
      )}
    </div>
  );
}

// Their DeviceRow, wired to a live discovered-device record.
function CsDeviceRow({ d, checked, onToggle, onConnect, onAdopt, adopting }: any) {
  const numeric = !(d.name || d.host_name) || d.name === d.ip_address;
  const nm = d.name || d.host_name || d.ip_address;
  const typeText = discType(d);
  const known = typeText !== 'Unknown' && typeText !== '—';
  const isDim = !!d.stale;
  const inInv = !!d.in_inventory;
  const inReview = d.resolution === 'review';
  const connectable = d.connectable === true;                              // a login service ANSWERED (WinRM/SSH/WMI/SNMP)
  const hasSvc = (d.service_suggestions || []).length > 0;                 // a typed service door (Postgres/LDAP/…)
  // Which doors the sweep actually saw open on THIS device — the backend decides
  // this, so the operator never has to pick a method up front.
  const methods: string[] = d.login_methods || [];
  const METHOD_LABEL: Record<string, string> = { winrm: 'WinRM', ssh: 'SSH', wmi: 'WMI', snmp: 'SNMP' };
  const methodText = methods.map((m) => METHOD_LABEL[m] || m).join(' · ');
  // "attemptable" = there is SOME door we can authenticate through: a host OS
  // login (WinRM/SSH/WMI/SNMP), or a detected service with its own credential kind.
  const attemptable = methods.length > 0 || d.transport === 'windows' || d.transport === 'linux' || hasSvc;
  const identified = !inInv && !inReview && !attemptable && (!!d.device_type || !!d.os_guess || !!d.host_name);
  const silent = !inInv && !inReview && !attemptable && !identified;       // IP + MAC only
  // Selectable/Connect-able whenever it's a host OS — the attempt is safe even
  // when WinRM is off (fails as "unreachable", not a bad-password lockout).
  const canConnect = !d.connected && !inInv && !inReview && !isDim && !!d.observation_id && attemptable;
  // Why a device we recognise still can't take a host login.
  const noLoginReason =
    d.transport === 'windows' ? (d.login_state === 'closed' ? 'Windows · WinRM off' : 'Windows · WinRM unverified')
    : d.transport === 'linux' ? (d.login_state === 'closed' ? 'Linux · SSH off' : 'Linux · SSH unverified')
    // No host login, but a typed service IS listening — name it, so the operator
    // sees "PostgreSQL · needs login" instead of a dead-end "No login service".
    : hasSvc ? `${d.service_suggestions[0].label} · needs login`
    : 'No login service';
  return (
    <div onMouseEnter={(e) => (e.currentTarget.style.background = '#f4f8f5')} onMouseLeave={(e) => (e.currentTarget.style.background = 'transparent')}
      style={{ display: 'grid', gridTemplateColumns: CS_GRID, alignItems: 'center', padding: '16px 28px', borderBottom: `1px solid ${C.bRow}`, opacity: isDim ? 0.5 : 1, transition: 'background .12s' }}>
      <div>{canConnect ? <CsCheckbox checked={checked} onChange={onToggle} /> : null}</div>
      <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
        <span style={{ flex: 'none', width: 34, height: 34, borderRadius: 9, display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: 15, background: known ? C.fillKnown : C.fillUnknown, color: known ? C.green : C.label }}>
          {known ? CS_ICONS.host : (numeric ? CS_ICONS.ip : CS_ICONS.host)}
        </span>
        <span style={{ font: `600 14.5px ${FONT}`, color: C.ink }}>{nm}</span>
      </div>
      <div style={{ font: `500 13.5px ${MONO}`, color: C.mono, letterSpacing: '-.01em' }}>{d.ip_address}</div>
      <div>
        <span style={{ display: 'inline-block', font: `500 12.5px ${FONT}`, padding: '4px 11px', borderRadius: 7, color: known ? C.green : C.faint, background: known ? C.fillKnown : C.fillNeutral }}>{typeText}</span>
      </div>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
        <span style={{ font: `500 13.5px ${FONT}`, color: isDim ? C.dimDate : C.muted2, whiteSpace: 'nowrap' }}>{d.last_seen_at ? fmt(d.last_seen_at) : '—'}</span>
        {d.last_seen_run_id ? <span style={{ font: `500 11.5px ${MONO}`, color: C.faint }}>run #{d.last_seen_run_id}</span> : null}
      </div>
      <div>
        {inInv ? (
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 7, font: `500 13px ${FONT}`, color: C.green, background: C.fillKnown, padding: '5px 11px', borderRadius: 99 }}>
            <span style={{ width: 6, height: 6, borderRadius: '50%', background: C.green }} />{d.connected ? 'In inventory · connected' : 'In inventory'}
          </span>
        ) : inReview ? (
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 7, font: `500 13px ${FONT}`, color: '#2b5c9b', background: '#e7ecf4', padding: '5px 11px', borderRadius: 99 }}>
            <span style={{ width: 6, height: 6, borderRadius: '50%', background: '#2b5c9b' }} />Needs review
          </span>
        ) : connectable ? (
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 7, font: `500 13px ${FONT}`, color: C.amberText, background: C.amberFill, padding: '5px 11px', borderRadius: 99 }} title={d.attempt?.detail || `${methodText || 'A login service'} answered on this device — a saved login should connect.`}>
            <span style={{ width: 6, height: 6, borderRadius: '50%', background: C.amber }} />{methodText ? `Login available · ${methodText}` : (d.attempt?.label || 'Ready · needs login')}
          </span>
        ) : attemptable ? (
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 7, font: `500 13px ${FONT}`, color: C.amberText, background: C.amberFill, padding: '5px 11px', borderRadius: 99 }} title="Recognised host, but WinRM/SSH wasn't seen open in the scan. You can still tick it and try your login — it connects if remote login is reachable, or reports 'unreachable' (a connection error, NOT a bad-password lockout) if it's off.">
            <span style={{ width: 6, height: 6, borderRadius: '50%', background: C.amber }} />{noLoginReason}
          </span>
        ) : identified ? (
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 7, font: `500 13px ${FONT}`, color: C.faint, background: C.fillNeutral, padding: '5px 11px', borderRadius: 99 }} title="Not a host we can log into (phone / printer / etc.). Adopt it as an evidence-only asset.">
            <span style={{ width: 6, height: 6, borderRadius: '50%', background: C.faint }} />No login service
          </span>
        ) : (
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 7, font: `500 13px ${FONT}`, color: C.faint, background: C.fillNeutral, padding: '5px 11px', borderRadius: 99 }} title="Only an IP and MAC were seen — no service answered. Adopt it from the Inbox to track it as an unmanaged asset.">
            <span style={{ width: 6, height: 6, borderRadius: '50%', background: C.faint }} />Silent · IP only
          </span>
        )}
      </div>
      <div style={{ textAlign: 'right' }}>
        {inInv ? (
          <a href={`/assets/${d.asset_id}`} style={{ font: `600 13.5px ${FONT}`, color: C.green }}>View</a>
        ) : inReview ? (
          <span style={{ font: `500 12.5px ${FONT}`, color: C.muted }}>Resolve in Inbox</span>
        ) : !attemptable ? (
          <button onClick={() => onAdopt?.(d.observation_id)} disabled={adopting || !d.observation_id}
            title="Bring this in as an unmanaged, evidence-only asset (IP/MAC/vendor/type). No login required."
            style={{ border: `1px solid ${C.bInput}`, background: '#fff', color: C.green, font: `600 13px ${FONT}`, padding: '8px 18px', borderRadius: 99, cursor: adopting ? 'default' : 'pointer' }}>
            {adopting ? 'Adopting…' : 'Adopt'}
          </button>
        ) : (
          <button onClick={onConnect} disabled={!canConnect}
            style={{ border: 'none', color: '#fff', font: `600 13.5px ${FONT}`, padding: '9px 20px', borderRadius: 99, background: canConnect ? C.teal : C.tealDim, cursor: canConnect ? 'pointer' : 'default' }}>Connect</button>
        )}
      </div>
    </div>
  );
}

/** A discovery count that drills into the devices (or inventory assets) behind it. These numbers are
    plain sums over the loaded backlog, so scope="none": there is no page cross-filter to merge in. */
function H({ f = {}, n, label, entity = 'hosts', hit, children }: { f?: Filters; n: number; label: string; entity?: 'hosts' | 'assets'; /** the surrounding .ix-hit box opens this number */ hit?: boolean; children?: React.ReactNode }) {
  // inherit: the discovery stylesheet styles bare <span>s inside its number blocks as small captions
  const pf = usePageFilters();
  return <Drill entity={entity} scope="none" filters={entity === 'hosts' ? merge(pf.filters, f) : f} count={n} label={label} variant="text" as="span" data-hit={hit ? '' : undefined} style={{ font: 'inherit', color: 'inherit', letterSpacing: 'inherit', textTransform: 'inherit' }}>{children ?? n}</Drill>;
}
/** A PER-RUN number (or the review queue): opens that run's observation rows, the rows the backend counted. */
function O({ f, n, label, hit, off, children }: { f: Filters; n: number; label: string; hit?: boolean; /** filter would not reproduce n */ off?: boolean; children?: React.ReactNode }) {
  return <Drill entity="discoveryObservations" scope="none" filters={f} count={n} label={label} variant="text" as="span" disabled={off} data-hit={hit ? '' : undefined} style={{ font: 'inherit', color: 'inherit', letterSpacing: 'inherit', textTransform: 'inherit' }}>{children ?? n}</Drill>;
}
/** Fit the page into ONE window whatever the engine does with CSS zoom and % heights: set a height,
    measure what it really takes on screen, correct once. Re-runs when the shell resizes. */
function useFitParent(ref: React.RefObject<HTMLDivElement>) {
  useEffect(() => {
    const el = ref.current, parent = el?.parentElement;
    if (!el || !parent) return;
    const fit = () => {
      const cs = getComputedStyle(parent);
      const want = parent.clientHeight - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom);
      if (want <= 0) return;
      el.style.height = `${want}px`;
      const got = el.getBoundingClientRect().height;
      if (got > 0 && Math.abs(got - want) > 1) el.style.height = `${(want * want) / got}px`;
    };
    fit();
    const ro = new ResizeObserver(fit);
    ro.observe(parent);
    window.addEventListener('resize', fit);
    return () => { ro.disconnect(); window.removeEventListener('resize', fit); };
  }, [ref]);
}

function DiscoveredQueue({ seg, setSeg, counts }: {
  seg: 'login' | 'adopt' | 'inventory' | 'all' | 'logins';
  setSeg: (v: 'login' | 'adopt' | 'inventory' | 'all' | 'logins') => void;
  counts: { cLogin: number; cAdopt: number; cInv: number; savedCount: number };
}) {
  const qc = useQueryClient();
  const { toast } = useToast();
  const [adoptedN, setAdoptedN] = useState(0);   // last successful surface-adopt count → inline deep-link to inventory
  const [connecting, setConnecting] = useState(false);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [selectedCreds, setSelectedCreds] = useState<Set<number>>(new Set());  // logins to try; empty = auto
  // Bulk connect method: host (WinRM/SSH by type), wmi (Windows·DCOM, reuses the
  // WinRM login), or snmp (community string). Applies to the bulk Connect button.
  const [bulkMethod, setBulkMethod] = useState<'auto' | 'host' | 'wmi' | 'snmp'>('auto');
  const [bulkCommunity, setBulkCommunity] = useState('public');
  const toggleCred = (id: number) => setSelectedCreds((prev) => { const n = new Set(prev); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  // ?f.* = filters handed over by a drill ("Open in register"); ?r.q = this list's own search box.
  const uf = useUrlFilters('f');
  const ur = useUrlFilters('r');
  // The host list's search bar: text + "Match on" + every host facet, all in ?f.* (so a link reopens the same list).
  const [hostSearch, setHostSearch] = useUrlSmartSearch('f');
  const search = ur.text('q');
  const setSearch = (v: string) => ur.set('q', v || null, 'replace');
  const [ftype, setFtype] = useState('');
  const [fstatus, setFstatus] = useState('');
  const [runFilter, setRunFilter] = useState<number | undefined>(undefined);
  // A type filter from one tab can hide everything on another (e.g. "Windows host"
  // has no matches under Adopt-only). Reset it whenever the tab changes.
  useEffect(() => { setFtype(''); }, [seg]);
  const [openFor, setOpenFor] = useState<number | null>(null);
  const [explainFor, setExplainFor] = useState<number | null>(null);
  // The active view ('login' | 'adopt' | 'inventory' | 'all') is chosen by the
  // parent ConnectionsTab's single tab bar and passed in — one tab row, not
  // tabs-under-tabs. Clear the selection when the view changes.
  useEffect(() => { setSelected(new Set()); setAdoptedN(0); }, [seg, bulkMethod]);
  const creds = useQuery({ queryKey: ['disc-creds'], queryFn: async () => (await discoveryApi.listCredentials()).data.credentials as any[] });
  const hostCreds = (creds.data ?? []).filter((c: any) => c.kind === 'winrm' || c.kind === 'ssh');
  const q = useQuery({
    queryKey: ['disc-discovered-devices', runFilter ?? 'all'],
    queryFn: async () => (await discoveryApi.discoveredDevices(runFilter)).data as {
      devices: any[]; runs: { run_id: number; device_count: number; finished_at: string | null; is_latest: boolean }[];
      latest_run_id: number | null;
    },
    refetchInterval: connecting ? 3000 : false,
  });
  const devices = q.data?.devices ?? [];
  const runs = q.data?.runs ?? [];
  // Three honest tiers for a discovered, not-yet-inventoried device:
  //  • connectable — the login port (WinRM 5985/6 or SSH 22) is confirmed open,
  //    so Connect-all can actually log in. (Backend `connectable`, not a type guess.)
  //  • identified  — we know what it is (Windows/Mac/printer/etc.) but no login
  //    service is reachable (e.g. Windows with WinRM off) → adopt, don't connect.
  //  • silent      — IP + MAC only, nothing to log into → adopt / SNMP.
  // Prefer the backend's reachability truth (`connectable` = login port confirmed
  // open). If that field is absent — e.g. the backend hasn't been restarted after
  // an upgrade — fall back to the port-type signal so the page degrades to the
  // old behaviour instead of hard-zeroing every device to "not connectable".
  // `connectable` = the login port (WinRM 5985/6 or SSH 22) was CONFIRMED open by
  // the sweep — a login will very likely succeed right now.
  const connOf = (d: any) => d.connectable === true;
  // `attemptable` = an OS we can drive a host login against (Windows→WinRM,
  // Linux→SSH), EVEN IF the sweep didn't see the port open. A shared / domain
  // credential may still reach a box whose WinRM the scan couldn't confirm; the
  // attempt fast-fails as "unreachable" (a connection error, NOT a bad password —
  // so it can't trip account lockout) when WinRM really is off. THIS is what makes
  // every Windows / Linux box selectable to try, instead of only the confirmed ones.
  const attemptOf = (d: any) => d.transport === 'windows' || d.transport === 'linux'
    || (d.service_suggestions || []).length > 0;   // typed service door (Postgres/LDAP/K8s…)
  const nonTerminal = (d: any) => !d.in_inventory && d.resolution !== 'review';
  // Still waiting for a login: not yet adopted, OR adopted uncredentialed by the sweep
  // (in inventory but not managed). The password is applied here, afterwards.
  const awaitingLogin = (d: any) => !credInv(d) && d.resolution !== 'review';
  const isIdentified = (d: any) => !attemptOf(d) && (!!d.device_type || !!d.os_guess || !!d.host_name);
  const cConnectable = devices.filter((d) => nonTerminal(d) && connOf(d)).length;   // WinRM/SSH confirmed open
  const cAttempt = devices.filter((d) => awaitingLogin(d) && attemptOf(d)).length;  // Windows/Linux we can try
  const cAttemptOnly = devices.filter((d) => nonTerminal(d) && attemptOf(d) && !connOf(d)).length; // tryable, login port NOT confirmed open
  const cIdentified = devices.filter((d) => nonTerminal(d) && isIdentified(d)).length;
  const cSilent = devices.filter((d) => nonTerminal(d) && !attemptOf(d) && !isIdentified(d)).length;
  const cInv = devices.filter((d) => d.in_inventory).length;
  const cReview = devices.filter((d) => !d.in_inventory && d.resolution === 'review').length;
  const cAdopt = devices.filter((d) => nonTerminal(d) && !attemptOf(d)).length;   // no login service → adopt only
  const pending = cAttempt;   // Connect-all now acts on every attemptable host
  // Default to ALL runs (the cumulative backlog), NOT the latest run: a partial
  // re-run or an in-progress scan would otherwise hide every previously-found
  // device (the queue read "1 device" / "Nothing discovered yet" mid-scan). The
  // MAC-first dedup keeps the union to one row per device, so it doesn't mix or
  // double-count. Operators can still pick a single run from the dropdown.
  const toggleSel = (id: number) => setSelected((prev) => { const n = new Set(prev); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const runConnect = useMutation({
    mutationFn: (v: { ids: number[]; credIds: number[]; method?: 'auto' | 'host' | 'wmi' | 'snmp'; community?: string }) =>
      discoveryApi.connectSelected(v.ids, v.credIds.length ? v.credIds : null, { method: v.method, community: v.community }),
    onSuccess: () => { setSelected(new Set()); setConnecting(true); setTimeout(() => setConnecting(false), 90000); },
  });
  // A device we can't log into is NOT abandoned: Adopt brings it in as an
  // UNMANAGED, evidence-only asset (IP/MAC/vendor/type). This is the managed
  // home for the leftover devices — reachable right here, not only in the Inbox.
  const runAdopt = useMutation({
    mutationFn: (ids: number[]) => discoveryApi.bulkResolve(ids, 'adopt').then((r) => r.data),
    onSuccess: (res) => {
      qc.invalidateQueries({ queryKey: ['disc-discovered-devices'] });
      qc.invalidateQueries({ queryKey: ['disc-inbox'] });
      setSelected(new Set());
      const n = res?.adopted ?? 0;
      setAdoptedN(n);
      toast({ type: n ? 'success' : 'info', title: `${n} adopted`,
        message: n ? 'Added to inventory as surface assets — no credentials used.' : 'Nothing new to adopt.' });
    },
  });
  // Dismiss a row (resolve 'ignore') — removes stale/ghost devices (e.g. a
  // machine that moved IP and lingers via a stale ARP entry) from the queue.
  const runDismiss = useMutation({
    mutationFn: (id: number) => discoveryApi.resolve(id, 'ignore'),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['disc-discovered-devices'] }); qc.invalidateQueries({ queryKey: ['disc-inbox'] }); },
  });
  // Delete the whole selected run (its devices go with it; adopted assets stay).
  const delRunQ = useMutation({
    mutationFn: (id: number) => discoveryApi.deleteRun(id),
    onSuccess: () => {
      setRunFilter(undefined);
      qc.invalidateQueries({ queryKey: ['disc-discovered-devices'] });
      qc.invalidateQueries({ queryKey: ['disc-runs-all'] });
    },
  });
  useEffect(() => { if (connecting && pending === 0) setConnecting(false); }, [connecting, pending]);

  // ── DHCP name enrichment ──────────────────────────────────────────────────
  // Many devices come back nameless (they don't broadcast NetBIOS/mDNS). Their
  // real names live in the DHCP server's lease table — pull them from the router.
  const [dhcpOpen, setDhcpOpen] = useState(false);
  const namelessCount = devices.filter((d: any) => !d.host_name).length;
  const runDhcp = useMutation({
    mutationFn: (v: { credential_id: number; dhcp_ip: string; source_type: any }) =>
      discoveryApi.dhcpEnrich({ ...v, run_id: runFilter }),
    onSuccess: () => { setDhcpOpen(false); qc.invalidateQueries({ queryKey: ['disc-discovered-devices'] }); },
  });

  const qStatus = (d: any) => credInv(d) ? 'inventory'
    : d.in_inventory ? 'uncred'      // adopted by the sweep, no login yet
    : d.resolution === 'review' ? 'review'
    : connOf(d) ? 'ready'            // WinRM/SSH login port CONFIRMED open at last scan
    : attemptOf(d) ? 'attempt'       // Windows/Linux/service — selectable to try, port NOT confirmed
    : isIdentified(d) ? 'identified'
    : 'silent';
  // Segment = the primary split into separate views.
  const segMatch = (d: any) => seg === 'all' ? true
    : seg === 'inventory' ? d.in_inventory
    : seg === 'adopt' ? (nonTerminal(d) && !attemptOf(d))
    : (awaitingLogin(d) && attemptOf(d));   // 'login'
  // Type-filter options come from the CURRENT tab's devices only, so a pick can't
  // dead-end (e.g. "Windows host" never appears under Adopt-only).
  const types = Array.from(new Set(devices.filter(segMatch).map(discType))).sort();
  const urlIds = uf.active ? new Set(applyHostFilters(devices, uf.filters).map((d: any) => d.observation_id)) : null;
  // the "+ Filter" picker counts within this view (tab, status, type, typed text), so count = rows after picking
  const viewRows = devices.filter((d) => segMatch(d) && (!fstatus || qStatus(d) === fstatus) && (!ftype || discType(d) === ftype)
    && (!search.trim() || [d.name, d.host_name, d.ip_address, d.mac_address, d.vendor, discType(d), ...(d.other_ips || []), ...(d.other_macs || [])].filter(Boolean).join(' ').toLowerCase().includes(search.toLowerCase())));
  const hostCounter = {
    id: `hosts-view|${seg}|${fstatus}|${ftype}|${search}|${devices.length}`,
    groupable: ['status', 'side', 'platform', 'method', 'subnet', 'run', 'port', 'source', 'list'],
    total: async (f: Filters) => applyHostFilters(viewRows, f).length,
    values: async (k: string, f: Filters) => {
      const m = new Map<string, { key: string; label: string; count: number }>();
      for (const d of applyHostFilters(viewRows, f)) for (const v of hostValues(d, k)) m.set(v, { key: v, label: hostValueLabel(k, v), count: (m.get(v)?.count ?? 0) + 1 });
      return Array.from(m.values()).sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
    },
  };
  const shown = devices.filter((d) => {
    if (urlIds && !urlIds.has(d.observation_id)) return false;
    if (!segMatch(d)) return false;
    if (fstatus && qStatus(d) !== fstatus) return false;
    if (ftype && discType(d) !== ftype) return false;
    if (search.trim()) {
      const hay = [d.name, d.host_name, d.ip_address, d.mac_address, d.vendor, discType(d), ...(d.other_ips || []), ...(d.other_macs || [])].filter(Boolean).join(' ').toLowerCase();
      if (!hay.includes(search.toLowerCase())) return false;
    }
    return true;
  });
  // NOTE: stale (last seen in an older scan) only DIMS the row — it must NOT block
  // selection. The queue now defaults to the full backlog (all runs), so most rows
  // are "stale" relative to the newest run; excluding them left nothing selectable.
  // Which devices the bulk Connect can target depends on the chosen METHOD:
  //  host → attemptable hosts (WinRM/SSH/typed service); wmi → Windows only;
  //  snmp → any device with an IP (SNMP needs no host login — that's the point,
  //  it's for the no-login network gear). So the checkboxes light up accordingly.
  const connSelectable = (d: any) => !d.connected && awaitingLogin(d) && !!d.observation_id && (
    bulkMethod === 'auto' ? ((d.login_methods || []).length > 0)
      : bulkMethod === 'snmp' ? !!d.ip_address
      : bulkMethod === 'wmi' ? d.transport === 'windows'
      : attemptOf(d));
  // Surface-adopt candidate: a non-host device (phone/printer/silent) brought in
  // WITHOUT credentials as a surface (unmanaged, evidence-only) asset. Firewall
  // echoes are SIP/IPS proxy reflections, not real devices — never adoptable.
  const adoptSelectable = (d: any) => nonTerminal(d) && !attemptOf(d) && !!d.observation_id && d.device_type !== 'firewall_echo';
  // A row's checkbox is live if EITHER action can target it; the two sets are
  // disjoint (attemptable→connect vs not→adopt), so one selection is unambiguous.
  const rowSelectable = (d: any) => connSelectable(d) || adoptSelectable(d);
  const connSelectableIds: number[] = shown.filter(connSelectable).map((d) => d.observation_id);
  const adoptableIds: number[] = shown.filter(adoptSelectable).map((d) => d.observation_id);
  const selectableIds: number[] = Array.from(new Set([...connSelectableIds, ...adoptableIds]));
  // Connect targets = the attemptable subset of the selection (or all attemptable
  // when nothing is ticked). Adopt targets = the adoptable subset likewise — so
  // ticking a mix lights up both buttons, each acting only on its own rows.
  const connectTargets: number[] = selected.size > 0 ? connSelectableIds.filter((id) => selected.has(id)) : connSelectableIds;
  const adoptTargets: number[] = selected.size > 0 ? adoptableIds.filter((id) => selected.has(id)) : adoptableIds;
  const allChecked = selectableIds.length > 0 && selectableIds.every((id) => selected.has(id));
  const targetIds = connectTargets;
  const connectLabel = selected.size > 0 ? `Connect ${connectTargets.length} selected` : `Connect all (${connSelectableIds.length})`;
  // The device the popup explainer is open for (from the full list, so it
  // survives filter/segment changes while the modal is up).
  const explainDev = explainFor != null ? devices.find((d: any) => d.observation_id === explainFor && !d.in_inventory) : null;
  // an in-inventory row matched to its asset is 'review' but still shows Connect (re-login onto that asset)
  const connectDev = openFor != null ? devices.find((d: any) => d.observation_id === openFor && (awaitingLogin(d) || (d.in_inventory && !credInv(d)))) : null;

  return (
    <div className="cq-workspace" style={{ flex: '1 1 auto', minHeight: 0, gridTemplateRows: 'minmax(0, 1fr)' }}>
      {/* LEFT FILTER RAIL — same pattern as the IT Asset Inventory register's
          left rail (white card column, controls grouped under uppercase caps).
          Every control that used to crowd the top bar lives here now: the
          search / run / type filters, plus the bulk connect method and
          logins-to-try. Same state + filtering logic, only relocated. */}
      <aside className="cq-rail" style={{ alignSelf: 'start' }}>
        {/* VIEW — the five segments moved off the old horizontal sub-tab row into
            the rail so the device table pulls up and shows more rows. Same views,
            same counts, now a compact vertical list; it always shows (even for
            Saved logins), the device filters below only show for device segs. */}
        <div className="cq-railcap">View</div>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
          {([
            { key: 'login', label: 'Can log in', n: counts.cLogin },
            { key: 'adopt', label: 'Adopt-only', n: counts.cAdopt },
            { key: 'inventory', label: 'In inventory', n: counts.cInv },
            { key: 'all', label: 'All', n: null },
            { key: 'logins', label: 'Saved logins', n: counts.savedCount },
          ] as const).map((v) => {
            const on = seg === v.key;
            return (
              <button key={v.key} onClick={() => setSeg(v.key)}
                style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8,
                  width: '100%', textAlign: 'left', border: 'none', borderRadius: 9, cursor: 'pointer',
                  padding: '7px 9px', fontSize: 12.5, fontWeight: 600,
                  background: on ? 'var(--mint-soft)' : 'transparent', color: on ? 'var(--mint2)' : 'var(--muted)' }}>
                <span>{v.label}</span>
                {v.n != null && <span className="count" onClick={(e) => { if (v.key !== 'logins') e.stopPropagation(); }} style={{ fontSize: 10, fontWeight: 700, borderRadius: 999,
                  padding: '1px 7px', background: 'var(--amber-soft)', color: 'var(--amber)' }}>
                  {/* the row switches the list; the NUMBER opens the devices behind it (saved logins are not devices: no drill) */}
                  {v.key === 'logins' ? v.n : <H f={{ view: v.key }} n={v.n} label={`${v.label}: discovered devices`} />}</span>}
              </button>
            );
          })}
        </div>

        {seg !== 'logins' && (<>
        <div className="cq-railcap">Quick find</div>
        <input className="input" placeholder="Device, IP or hostname" value={search} onChange={(e) => setSearch(e.target.value)} />

        {runs.length > 1 && (
          <>
            <div className="cq-railcap">Scan run</div>
            <select className="select" value={runFilter != null ? String(runFilter) : ''} onChange={(e) => setRunFilter(e.target.value ? Number(e.target.value) : undefined)}>
              <option value="">All runs · {devices.length}</option>
              {runs.map((r) => <option key={r.run_id} value={String(r.run_id)}>{(r.is_latest ? 'Latest · ' : '') + 'Run #' + r.run_id}</option>)}
            </select>
            {runFilter != null && (
              <button className="btn btn-secondary cq-wide" title="Delete this run" disabled={delRunQ.isPending}
                onClick={() => { if (window.confirm(`Delete Run #${runFilter}? This removes the scan and its discovered devices — adopted assets stay in inventory.`)) delRunQ.mutate(runFilter); }}
                style={{ color: '#b91c1c' }}>🗑 Delete run</button>
            )}
          </>
        )}

        <div className="cq-railcap">Device type</div>
        <select className="select" value={ftype} onChange={(e) => setFtype(e.target.value)}>
          <option value="">All types</option>
          {types.map((t) => <option key={t} value={t}>{t}</option>)}
        </select>

        {/* Bulk method: WinRM/SSH host login (default), WMI (Windows·DCOM, reuses
            the WinRM login), or SNMP (community string). SNMP swaps the login
            picker below for a community field. */}
        <div className="cq-railcap">Connect with</div>
        <div className="cq-field">
          <CsDropdown value={bulkMethod} onChange={(v) => setBulkMethod(v as any)}
            options={[
              { value: 'auto', label: 'Auto · use what each device answers on' },
              { value: 'host', label: 'Host · WinRM/SSH' },
              { value: 'wmi', label: 'WMI · Windows' },
              { value: 'snmp', label: 'SNMP · 161' },
            ]} />
        </div>

        <div className="cq-railcap">{bulkMethod === 'snmp' ? 'SNMP community' : 'Logins to try'}</div>
        {bulkMethod === 'snmp'
          ? <input className="input" placeholder="Community (e.g. public)" value={bulkCommunity} onChange={(e) => setBulkCommunity(e.target.value)} />
          : hostCreds.length > 0
            ? (
              <div className="cq-field">
                <CsLoginPicker
                  options={hostCreds.map((c: any) => ({ id: c.id, name: c.name, kind: c.kind }))}
                  selected={selectedCreds}
                  onToggle={toggleCred}
                  onToggleAll={(checked) => setSelectedCreds(checked ? new Set<number>(hostCreds.map((c: any) => c.id as number)) : new Set())}
                />
              </div>
            )
            : <div className="cq-hint">No host login saved yet — use ＋ Add connection.</div>}

        {(ftype || search) && <button className="btn btn-secondary cq-wide" onClick={() => { setFtype(''); setSearch(''); }}>Clear filters</button>}
        </>)}
      </aside>

      {/* RIGHT — the device table, now with the freed horizontal width. The old
          crammed top bar is reduced to the primary Connect action (plus the two
          contextual bulk actions, which still only appear when they apply).
          height:100% + overflowY:auto → the table scrolls inside this column while the
          left rail stays put (no page scroll, no empty left column). */}
      <section className="panel" style={{ minHeight: 0, height: '100%', overflowY: 'auto' }}>
        {seg === 'logins' ? <Credentials /> : (<>
        <div className="cq-actionbar">
          <div style={{ flex: '1 1 380px', minWidth: 260, zoom: 1.1 }}>
            <SmartSearch entity="hosts" counter={hostCounter} value={hostSearch} onChange={(v) => { if (!ur.text('view')) ur.set('view', seg, 'replace'); setHostSearch(v); }} placeholder="Search hosts: IP, name, MAC, vendor, port, OS…  ( / )" chips={false}>
              <SavedViews scope="hosts.register" current={{ f: uf.filters, r: ur.filters }}
                onApply={(v) => updateUrl((u) => { writeNs(u, 'f', (v.f ?? {}) as Filters); writeNs(u, 'r', (v.r ?? {}) as Filters); })} />
            </SmartSearch>
          </div>
          <span className="push" />
          {namelessCount > 0 && <button className="btn btn-secondary" onClick={() => setDhcpOpen(true)} title="Pull real device names from your DHCP server lease table">Fill names <span className="count">{namelessCount}</span></button>}
          {adoptedN > 0 && (
            <Link href="/assets?tab=inventory&scan_depth=surface" style={{ color: 'var(--mint2, #1e9e8a)', fontWeight: 700, fontSize: 12.5, textDecoration: 'none', alignSelf: 'center' }}>
              View {adoptedN} surface asset{adoptedN === 1 ? '' : 's'} →
            </Link>
          )}
          {adoptTargets.length > 0 && (
            <button className="btn btn-primary" disabled={runAdopt.isPending}
              title="Bring these in as surface (unmanaged, evidence-only) assets — no login or credentials needed"
              onClick={() => runAdopt.mutate(adoptTargets)}>
              {runAdopt.isPending ? 'Adopting…' : `Adopt as surface asset (no credentials) · ${adoptTargets.length}`}
            </button>
          )}
          <button className="btn btn-primary"
            disabled={connecting || runConnect.isPending || targetIds.length === 0 || (bulkMethod === 'snmp' && !bulkCommunity.trim())}
            title={bulkMethod === 'wmi' ? 'WMI needs impacket on the server + TCP 135 reachable' : bulkMethod === 'snmp' ? 'Reads devices over SNMP UDP/161 with the community string' : undefined}
            onClick={() => runConnect.mutate({ ids: targetIds, credIds: Array.from(selectedCreds), method: bulkMethod, community: bulkCommunity })}>
            {connecting || runConnect.isPending ? 'Connecting…' : connectLabel}
          </button>
        </div>

      <SweepProgress active={connecting} onIdle={() => { setConnecting(false); qc.invalidateQueries({ queryKey: ['disc-discovered-devices'] }); }} />
      {runConnect.isError && <div style={{ padding: '8px 16px', fontSize: 12, color: 'var(--red)' }}>{(runConnect.error as any)?.response?.data?.detail || 'Could not start connect.'}</div>}
      {runAdopt.isError && <div style={{ padding: '8px 16px', fontSize: 12, color: 'var(--red)' }}>{(runAdopt.error as any)?.response?.data?.detail || 'Could not adopt one or more devices.'}</div>}

      {uf.active && (
        <div style={{ padding: '0 16px 8px' }}>
          <FilterChips entity="hosts" filters={uf.filters} onRemove={(k) => uf.set(k, null)} onClear={() => uf.clear()}>
            <b>{shown.length}</b> hosts
          </FilterChips>
        </div>
      )}
      <div className="table-wrap" data-register-total={q.isLoading ? undefined : shown.length}>
        {q.isLoading ? <div style={{ padding: 26, textAlign: 'center', color: 'var(--muted)' }}>Loading…</div>
          : shown.length === 0 ? <div style={{ padding: 26, textAlign: 'center', color: 'var(--muted)' }}>{devices.length === 0 ? 'Nothing discovered yet — run a Campaign under Discovery.' : 'No device matches these filters.'}</div>
          : (
          <table className="data-table">
            <thead><tr>
              <th style={{ width: 34 }}><input type="checkbox" checked={allChecked} onChange={() => setSelected(allChecked ? new Set() : new Set(selectableIds))} /></th>
              <th>Device</th><th>IP</th><th title="Hardware address — the one identifier that does not change when the IP or name changes. CAIVA recognises an existing asset by this.">MAC</th><th>Type</th><th title="Which login doors answered at the last scan — checked automatically for every device">Login methods</th><th>Discovered by</th><th>Last seen</th><th>Status</th><th></th>
            </tr></thead>
            <tbody>
              {shown.map((d) => {
                const st2 = qStatus(d);
                const pillCls = st2 === 'inventory' ? 'pill-green' : st2 === 'ready' ? 'pill-blue' : (st2 === 'review' || st2 === 'attempt' || st2 === 'uncred') ? 'pill-amber' : 'pill-gray';
                const pillTxt = st2 === 'inventory' ? (d.agent_managed ? 'Connected by agent' : d.identity_match ? 'Already an asset' : 'In inventory') : st2 === 'uncred' ? 'Uncredentialed' : st2 === 'ready' ? 'Ready for login' : st2 === 'attempt' ? 'Login not confirmed' : st2 === 'review' ? 'Needs review' : st2 === 'silent' ? 'Silent · IP only' : 'No login service';
                const pillTip = st2 === 'inventory' && d.agent_managed ? `Already asset #${d.asset_id}, connected by its CAIVA agent. The agent keeps it up to date, so agentless does not log in to it.`
                  : st2 === 'inventory' && d.identity_match ? `This is a machine you already have in inventory (asset #${d.asset_id}) — recognised by its ${d.identity_match === 'mac' ? 'MAC address, which does not change when the IP or name changes' : d.identity_match === 'ip' ? 'known IP' : 'hostname'}. Adopting it again will not create a duplicate.`
                  : st2 === 'uncred' ? `In inventory as asset #${d.asset_id} WITHOUT a login — not scannable and no CIS rules run. Tick it, pick a saved login and Connect to make it credentialed.`
                  : st2 === 'ready' ? 'A login door (WinRM, SSH, WMI or SNMP) was confirmed open at the last scan.'
                  : st2 === 'attempt' ? 'This looks like a Windows/Linux host, but its login port (WinRM/SSH) was NOT seen open at the last scan. You can still try a saved login — it fast-fails as "unreachable" if the port is closed (never a bad-password lockout). If it keeps failing, enable remote management on that host, then re-scan.'
                  : undefined;
                const canSel = rowSelectable(d);
                const canConnect = attemptOf(d);
                const canAdopt = adoptSelectable(d);
                const ty = (discType(d) || '').toLowerCase();
                const icon = ty.includes('camera') ? '◉' : ty.includes('dns') ? '⌘' : ty.includes('printer') ? '⎙' : (ty.includes('phone') || ty.includes('voip')) ? '☎' : (ty.includes('host') || ty.includes('linux') || ty.includes('server') || ty.includes('windows')) ? '▣' : '▢';
                return (
                  <Fragment key={d.observation_id ?? d.asset_id}>
                    <tr className="clickable" title={d.stale ? `Last seen in run #${d.last_seen_run_id ?? '?'} — it wasn't in your most recent scan, so it may be offline now. Still fully usable.` : undefined}>
                      <td><input type="checkbox" disabled={!canSel} checked={selected.has(d.observation_id)} onChange={() => toggleSel(d.observation_id)} /></td>
                      <td><div className="device-cell"><div className="device-icon">{icon}</div><div><b>{d.host_name || d.name || d.ip_address || '—'}</b><span className="sub">{d.os_guess ? _cap(d.os_guess) : (d.vendor || (d.host_name ? '' : 'Name not confirmed'))}</span></div></div></td>
                      <td className="mono">{d.ip_address || '—'}</td>
                      <td className="mono" style={{ fontSize: 11, color: 'var(--muted)', letterSpacing: '-.01em' }} title={d.mac_address || ''}>{d.mac_address || '—'}</td>
                      <td>{discType(d)}</td>
                      <td>
                        {(() => {
                          // The three ways the operator can log in, each probed by the
                          // sweep itself — shown per device so "WinRM off, but WMI/SNMP
                          // works" is visible at a glance, no method-picking needed.
                          const lm: string[] = d.login_methods || [];
                          const CHIP: Array<[string, string]> = [['winrm', 'WinRM'], ['wmi', 'WMI'], ['snmp', 'SNMP']];
                          return (
                            <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
                              {CHIP.map(([k, lbl]) => {
                                const on = lm.includes(k);
                                return (
                                  <span key={k} title={on ? `${lbl} answered at the last scan — a login can go in this way.` : `${lbl} did not answer at the last scan.`}
                                    style={{ font: '600 10px inherit', letterSpacing: '.02em', padding: '2px 7px', borderRadius: 99,
                                      color: on ? 'var(--green, #1d8a5f)' : 'var(--faint, #9aa5a0)',
                                      background: on ? 'rgba(29,138,95,.13)' : 'rgba(140,150,145,.10)' }}>
                                    {on ? '✓' : '✗'} {lbl}
                                  </span>
                                );
                              })}
                              {lm.includes('ssh') && (
                                <span title="SSH answered at the last scan." style={{ font: '600 10px inherit', letterSpacing: '.02em', padding: '2px 7px', borderRadius: 99, color: 'var(--green, #1d8a5f)', background: 'rgba(29,138,95,.13)' }}>✓ SSH</span>
                              )}
                            </div>
                          );
                        })()}
                      </td>
                      <td>{(Array.isArray(d.discovery_sources) && d.discovery_sources.length) ? d.discovery_sources.join(' + ') : (d.transport ? _cap(d.transport) : '—')}</td>
                      <td>{fmt(d.last_seen_at)}{d.last_seen_run_id ? <span className="sub mono">run #{d.last_seen_run_id}</span> : null}</td>
                      <td>
                        <span className={'pill ' + pillCls} title={pillTip}>{pillTxt}</span>
                        {!d.in_inventory && (
                          <button onClick={() => setExplainFor(d.observation_id)}
                            title="Explain why this device is in this state and what to do"
                            style={{ display: 'block', marginTop: 3, background: 'none', border: 'none', padding: 0, cursor: 'pointer', font: '600 11px inherit', color: 'var(--mint2, #1e9e8a)' }}>
                            {canConnect ? 'Why?' : 'Why only adopt?'}
                          </button>
                        )}
                      </td>
                      <td style={{ whiteSpace: 'nowrap', textAlign: 'right' }}>
                        {(credInv(d) || (d.in_inventory && !canConnect)) ? <span style={{ fontSize: 11, color: 'var(--faint)' }}>Asset #{d.asset_id}</span>
                          : d.in_inventory ? (
                          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 10 }}>
                            <button className="btn btn-sm btn-primary" onClick={() => setOpenFor(openFor === d.observation_id ? null : d.observation_id)}>Connect</button>
                            <span style={{ fontSize: 11, color: 'var(--faint)' }}>Asset #{d.asset_id}</span>
                          </span>
                          ) : (
                          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 10 }}>
                            {canConnect ? <button className="btn btn-sm btn-primary" onClick={() => setOpenFor(openFor === d.observation_id ? null : d.observation_id)}>Connect</button>
                              : canAdopt ? <button className="btn btn-sm btn-secondary" disabled={runAdopt.isPending} title="Adopt as a surface asset — no credentials" onClick={() => runAdopt.mutate([d.observation_id])}>Adopt</button>
                              : null}
                            <button onClick={() => { if (window.confirm(`Dismiss ${d.host_name || d.ip_address}? It leaves the queue (marked ignored). A future scan that truly sees it can bring it back.`)) runDismiss.mutate(d.observation_id); }}
                              disabled={runDismiss.isPending}
                              title="Remove this row from the queue — use for ghosts (e.g. a device that moved IP and lingers via a stale ARP entry)"
                              style={{ background: 'none', border: 'none', padding: 0, cursor: 'pointer', font: '600 11px inherit', color: 'var(--faint)' }}>Dismiss</button>
                          </span>
                        )}
                      </td>
                    </tr>
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        )}
      </div>

      <div style={{ padding: '13px 16px', display: 'flex', justifyContent: 'space-between', fontSize: 12, color: 'var(--muted)' }}>
        <span>Showing {shown.length} of {devices.length} devices</span>
        {runFilter != null && <a onClick={() => setRunFilter(undefined)} style={{ color: 'var(--mint2)', cursor: 'pointer', fontWeight: 700 }}>View all runs →</a>}
      </div>

      {dhcpOpen && (
        <DhcpEnrichModal creds={creds.data ?? []} nameless={namelessCount} pending={runDhcp.isPending}
          error={(runDhcp.error as any)?.response?.data?.detail || (runDhcp.isError ? 'Enrichment failed — check the router IP, source type and credential.' : null)}
          onClose={() => setDhcpOpen(false)} onRun={(v: any) => runDhcp.mutate(v)} />
      )}
      {explainDev && <DeviceExplainerModal device={explainDev} onClose={() => setExplainFor(null)} />}
      {connectDev && <ConnectDeviceModal device={connectDev} onClose={() => setOpenFor(null)} onDone={() => { setOpenFor(null); qc.invalidateQueries({ queryKey: ['disc-discovered-devices'] }); }} />}
      </>)}
      </section>
    </div>
  );
}

// Pull real device names from the DHCP server's lease table — the only
// unauthenticated way to name devices that don't broadcast NetBIOS/mDNS.
function DhcpEnrichModal({ creds, nameless, pending, error, onClose, onRun }: any) {
  const [ip, setIp] = useState('');
  const [srcType, setSrcType] = useState<'mikrotik' | 'dnsmasq' | 'isc' | 'windows'>('mikrotik');
  const [credId, setCredId] = useState<number | ''>('');
  const [whyOpen, setWhyOpen] = useState(false);
  const nq = useQuery({
    queryKey: ['disc-explain-nameless', nameless],
    queryFn: async () => (await discoveryApi.explainNameless(nameless)).data,
    enabled: whyOpen, staleTime: 60_000,
  });
  const label: React.CSSProperties = { fontSize: 11.5, fontWeight: 600, color: C.muted2, display: 'block', marginBottom: 5 };
  const input: React.CSSProperties = { width: '100%', border: `1px solid ${C.bInput}`, background: '#fff', color: C.ink, font: `500 13.5px ${FONT}`, padding: '10px 13px', borderRadius: 10, outline: 'none' };
  return (
    <div onClick={onClose} style={{ position: 'fixed', inset: 0, zIndex: 70, background: 'rgba(15,23,42,0.45)', backdropFilter: 'blur(2px)', display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 16 }}>
      <div onClick={(e) => e.stopPropagation()} style={{ width: '100%', maxWidth: 480, background: '#fff', borderRadius: 16, overflow: 'hidden', boxShadow: '0 20px 60px rgba(18,45,36,0.35)' }}>
        <div style={{ padding: '18px 22px', borderBottom: `1px solid ${C.bLine}` }}>
          <div style={{ font: `700 16px ${FONT}`, color: C.ink }}>Fill names from DHCP</div>
          <div style={{ font: `400 12.5px ${FONT}`, color: C.faint, marginTop: 3, lineHeight: 1.5 }}>
            {nameless} device{nameless === 1 ? '' : 's'} answered no name probe. Your DHCP server (router) knows their names from the lease table — read it with a saved login.
          </div>
          <button onClick={() => setWhyOpen((v) => !v)} style={{ marginTop: 8, background: 'none', border: 'none', padding: 0, cursor: 'pointer', font: `600 11.5px ${FONT}`, color: C.link }}>
            {whyOpen ? 'Hide' : 'Why are they nameless?'} {whyOpen ? '▴' : '▾'}
          </button>
          {whyOpen && (
            <div style={{ marginTop: 8, padding: '10px 12px', background: C.fillNeutral, borderRadius: 10, border: `1px solid ${C.bLine}` }}>
              {nq.isLoading ? <div style={{ font: `500 12px ${FONT}`, color: C.muted }}>Explaining…</div>
                : nq.data ? (
                  <>
                    <div style={{ font: `600 12.5px ${FONT}`, color: C.ink, marginBottom: 4 }}>{(nq.data as any).headline}</div>
                    <div style={{ font: `400 12px ${FONT}`, color: C.muted2, lineHeight: 1.5, marginBottom: 6 }}>{(nq.data as any).why}</div>
                    <ol style={{ margin: 0, paddingLeft: 16, display: 'flex', flexDirection: 'column', gap: 3 }}>
                      {((nq.data as any).steps || []).map((s: string, i: number) => <li key={i} style={{ font: `400 12px ${FONT}`, color: C.ink, lineHeight: 1.45 }} dangerouslySetInnerHTML={{ __html: fmtStep(s) }} />)}
                    </ol>
                  </>
                ) : <div style={{ font: `500 12px ${FONT}`, color: C.muted }}>Couldn’t load an explanation.</div>}
            </div>
          )}
        </div>
        <div style={{ padding: '18px 22px', display: 'flex', flexDirection: 'column', gap: 14 }}>
          <div><label style={label}>DHCP server IP (your router)</label><input style={input} value={ip} onChange={(e) => setIp(e.target.value)} placeholder="10.11.10.1" /></div>
          <div>
            <label style={label}>Source type</label>
            <CsDropdown minWidth={220} value={srcType} onChange={(v) => setSrcType(v as any)}
              options={[
                { value: 'mikrotik', label: 'MikroTik (RouterOS)' },
                { value: 'dnsmasq', label: 'dnsmasq' },
                { value: 'isc', label: 'ISC dhcpd' },
                { value: 'windows', label: 'Windows DHCP' },
              ]} />
          </div>
          <div>
            <label style={label}>Login for the DHCP server</label>
            <CsDropdown minWidth={220} value={credId !== '' ? String(credId) : ''} onChange={(v) => setCredId(v ? Number(v) : '')}
              placeholder="Choose a saved login…"
              options={(creds || []).map((c: any) => ({ value: String(c.id), label: `${c.name} · ${c.kind}` }))} />
            {(creds || []).length === 0 && <div style={{ font: `400 11.5px ${FONT}`, color: C.amberText, marginTop: 6 }}>No saved logins yet — add one under Add connection first.</div>}
          </div>
          {error && <div style={{ font: `500 12px ${FONT}`, color: '#b3261e' }}>{error}</div>}
        </div>
        <div style={{ padding: '14px 22px', borderTop: `1px solid ${C.bLine}`, display: 'flex', justifyContent: 'flex-end', gap: 10 }}>
          <button onClick={onClose} style={{ border: `1px solid ${C.bInput}`, background: '#fff', color: C.muted, font: `600 13px ${FONT}`, padding: '9px 18px', borderRadius: 99, cursor: 'pointer' }}>Cancel</button>
          <CsPrimary onClick={() => onRun({ credential_id: Number(credId), dhcp_ip: ip.trim(), source_type: srcType })} disabled={pending || !ip.trim() || credId === ''}>
            <span style={{ whiteSpace: 'nowrap' }}>{pending ? 'Reading lease table…' : 'Fill names'}</span>
          </CsPrimary>
        </div>
      </div>
    </div>
  );
}

// Unified "Add connection" popup. Step 1 asks Agent vs Agentless; step 2 shows
// the right onboarding UI. It REUSES the already-working wizard (agentless — every
// target type, hosts included) and the agent page (installers) so every path is
// functional, rather than re-implementing a dozen forms.
function AddConnectionModal({ onClose }: { onClose: () => void }) {
  const [method, setMethod] = useState<'agent' | 'agentless' | null>(null);
  const [ptype, setPtype] = useState<Platform | ''>('');
  const back = () => { if (ptype) setPtype(''); else setMethod(null); };
  const choice = (id: 'agent' | 'agentless', title: string, desc: string, comingSoon = false) => (
    <button onClick={comingSoon ? undefined : () => setMethod(id)} disabled={comingSoon}
      title={comingSoon ? 'The signed endpoint-agent installer is still in progress.' : undefined}
      style={{
        flex: 1, minWidth: 250, textAlign: 'left', cursor: comingSoon ? 'not-allowed' : 'pointer',
        border: '1px solid var(--as-border)', borderRadius: 12, background: 'var(--as-subtle)', padding: '18px 20px',
        opacity: comingSoon ? 0.55 : 1,
      }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 5 }}>
        <span style={{ fontSize: 15, fontWeight: 700, color: 'var(--as-ink)' }}>{title}</span>
        {comingSoon && (
          <span style={{ fontSize: 10, fontWeight: 700, letterSpacing: 0.4, textTransform: 'uppercase',
            color: 'var(--as-faint)', background: 'var(--as-border)', padding: '2px 8px', borderRadius: 99 }}>Coming soon</span>
        )}
      </div>
      <div style={{ fontSize: 12.5, color: 'var(--as-faint)', lineHeight: 1.5 }}>{desc}</div>
    </button>
  );
  return (
    <div onClick={onClose} style={{
      position: 'fixed', inset: 0, zIndex: 60, background: 'rgba(15,23,42,0.45)',
      display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 16,
    }}>
      <div className="as-card" onClick={(e) => e.stopPropagation()} style={{
        padding: 0, width: '100%', maxWidth: 1080, maxHeight: '92vh',
        display: 'flex', flexDirection: 'column', overflow: 'hidden',
      }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, padding: '15px 20px', borderBottom: '1px solid var(--as-border)', flex: 'none' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            {method !== null && (
              <button className="as-btn as-btn-secondary" style={{ padding: '4px 10px', fontSize: 12 }} onClick={back}>← Back</button>
            )}
            <h2 style={{ fontSize: 16, fontWeight: 700, color: 'var(--as-ink)', margin: 0 }}>
              Add connection{method === 'agentless' ? ' · Agentless' : method === 'agent' ? ' · Agent' : ''}
            </h2>
          </div>
          <button onClick={onClose} className="as-btn as-btn-secondary" style={{ padding: '4px 8px' }}><X size={14} /></button>
        </div>
        <div style={{ flex: 1, overflowY: 'auto' }}>
          {method === null && (
            <div style={{ padding: '22px 24px' }}>
              <p style={{ fontSize: 13.5, color: 'var(--as-secondary)', marginTop: 0, marginBottom: 16 }}>How do you want to connect?</p>
              <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap' }}>
                {choice('agentless', 'Agentless', 'Connect with a login — nothing installed on the target. Windows · Linux · database · cloud · network device · Active Directory.')}
                {choice('agent', 'Agent', "Install a small program on the machine — for endpoints you can't reach inbound: roaming laptops, NAT'd or firewalled boxes.")}
              </div>
            </div>
          )}
          {method === 'agentless' && (
            <div style={{ padding: '22px 24px' }}>
              <label htmlFor="ac-type" style={{ display: 'block', fontSize: 12.5, fontWeight: 700, color: 'var(--as-ink)', marginBottom: 6 }}>
                What are you connecting?
              </label>
              <select id="ac-type" className="as-input" style={{ maxWidth: 420 }}
                value={ptype} onChange={(e) => setPtype(e.target.value as Platform | '')}>
                <option value="">Select a type…</option>
                {PLATFORM_GROUPS.map((g) => (
                  <optgroup key={g.key} label={g.title}>
                    {g.ids.map((id) => {
                      const p = PLATFORMS.find((x) => x.id === id);
                      return p ? <option key={id} value={id}>{p.logo} {p.label}</option> : null;
                    })}
                  </optgroup>
                ))}
              </select>
              {!ptype && (
                <p style={{ fontSize: 12, color: 'var(--as-faint)', marginTop: 8, maxWidth: 620, lineHeight: 1.6 }}>
                  Windows and Linux ask only for a login — discovery already found the devices, so it is
                  applied to them. Databases, cloud accounts and network devices are named individually,
                  because network discovery can&apos;t find them.
                </p>
              )}
              {(ptype === 'windows' || ptype === 'linux') && (
                <div style={{ marginTop: 18 }}>
                  <HostLoginForm platform={ptype} onSaved={() => { /* stays open — success panel offers the sweep */ }} />
                </div>
              )}
              {ptype && ptype !== 'windows' && ptype !== 'linux' && (
                <div style={{ marginTop: 6, marginLeft: -24, marginRight: -24 }}>
                  {/* key: a new type starts a fresh form (the wizard only boots once per mount) */}
                  <ConnectWizardPage key={ptype} embedded initialPlatform={ptype} />
                </div>
              )}
            </div>
          )}
          {method === 'agent' && <AgentInstallPicker />}
        </div>
      </div>
    </div>
  );
}

// Add connection -> Agent: only the choice of what to install. The installed fleet, its charts and the table live on
// the Agents page (IT Asset -> Agents), one link away, not stacked inside this popup.
function AgentInstallPicker() {
  const toast = useToast();
  const { hasPermission } = usePermissions();
  return (
    <div style={{ padding: '16px 20px' }} className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2 text-[12.5px] text-slate-600">
        <span>Pick the agent to install. Its page gives the installer and the command.</span>
        <Link href="/agents?tab=installed" className="font-semibold text-[#005B96] hover:underline" data-manage-agents>Manage installed agents →</Link>
      </div>
      <AgentLibrary part="agents" canManage={hasPermission('compliance:agents:manage')} toast={toast} />
    </div>
  );
}

// The "Discover & Connect" tab body: a 2-way toggle. Click Discover → only the
// find-a-network flow (Campaigns + the Host login it uses). Click Connect → only
// the onboard-other-targets flow (agents + agentless wizard). Overview, Inbox and
// Scan history stay as their own top-level tabs.
function DiscoveryTab({ go }: { go: (t: string) => void }) {
  return <Campaigns onConnect={() => go('connections')} />;
}

function ConnectionsTab() {
  const [showAdd, setShowAdd] = useState(false);
  // ONE tab row: the device views (login / adopt / inventory / all) and saved
  // logins live together, so there's no tabs-under-tabs and no duplicate button.
  // The view lives in the URL (?r.view=). A link that carries drill filters (?f.*) opens on "All", so its total is the drawer's.
  type View = 'login' | 'adopt' | 'inventory' | 'all' | 'logins';
  const uf = useUrlFilters('f');
  const ur = useUrlFilters('r');
  const urlView = ur.text('view') as View;
  const view: View = ['login', 'adopt', 'inventory', 'all', 'logins'].includes(urlView) ? urlView : uf.active ? 'all' : 'login';
  const setView = (v: View) => ur.set('view', v);
  const devQ = useQuery({ queryKey: ['disc-discovered-devices', 'all'], queryFn: async () => (await discoveryApi.discoveredDevices()).data as any });
  const credQ = useQuery({ queryKey: ['disc-creds'], queryFn: async () => (await discoveryApi.listCredentials()).data.credentials as any[] });
  const devices = (devQ.data?.devices ?? []) as any[];
  const cLogin = devices.filter(HOST_VIEWS.login).length;
  const cAdopt = devices.filter(HOST_VIEWS.adopt).length;
  const cInv = devices.filter(HOST_VIEWS.inventory).length;
  const savedCount = (credQ.data ?? []).length;
  return (
    // Bounded flex column: header + sub-tabs stay fixed, the content below fills the rest and
    // scrolls INTERNALLY — so the device TABLE scrolls, not the page, and the short left filter
    // rail no longer drags an empty column through the viewport.
    <div className="disc-cc" style={{ height: '100%', minHeight: 0, display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
      <div className="page-line" style={{ flexShrink: 0 }}>
        <div><h2>Connect discovered devices</h2></div>
        <div className="actions">
          <button className="btn btn-primary" onClick={() => setShowAdd(true)}>＋ Add connection</button>
        </div>
      </div>
      <DiscoveredQueue seg={view} setSeg={setView} counts={{ cLogin, cAdopt, cInv, savedCount }} />
      {showAdd && <AddConnectionModal onClose={() => setShowAdd(false)} />}
    </div>
  );
}

export default function AssetDiscoveryPage() {
  const [tab, setTab] = useTabParam<Tab>('overview', TABS.map((t) => t.id));
  const inboxQ = useQuery({ queryKey: ['disc-inbox'], queryFn: async () => (await discoveryApi.inbox('open')).data.observations as any[] });
  const inboxN = (inboxQ.data ?? []).length;
  const rootRef = useRef<HTMLDivElement>(null);
  useFitParent(rootRef);
  return (
    <div ref={rootRef} className="asset-suite discovery-suite as-fadeup" style={{ padding: '4px 2px', zoom: 0.8, height: '100%', minHeight: 0, display: 'flex', flexDirection: 'column', overflow: 'hidden', boxSizing: 'border-box' }}>
      <div className="disc-cc" style={{ flexShrink: 0 }}><nav className="tabs" style={{ marginBottom: 18 }}>
        {TABS.map((t) => (
          <a key={t.id} role="tab" aria-selected={t.id === tab} tabIndex={0} title={t.id === 'inbox' && inboxN > 0 ? `The ${inboxN} hosts waiting for review` : undefined}
            className={t.id === tab ? 'active' : ''} onClick={() => setTab(t.id)} onKeyDown={(e) => { if (e.key === 'Enter') setTab(t.id); }}>
            {t.label}{t.id === 'inbox' && inboxN > 0 && <span className="count">{inboxN}</span>}
          </a>
        ))}
      </nav></div>

      {/* One-window lock: the tab bar stays fixed and the tab BODY is the only scroller, so the
          page fills exactly one viewport with internal scroll — no page-level empty bar when you
          scroll down (matches how the Vulnerability Register bounds its panes). */}
      <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', overflowX: 'hidden' }}>
        {tab === 'overview' && <Overview go={(t) => setTab((t as any) || 'runs')} />}
        {tab === 'discover' && <DiscoveryTab go={(t) => setTab(t as any)} />}
        {tab === 'connections' && <ConnectionsTab />}
        {tab === 'inbox' && <InboxView />}
        {tab === 'runs' && <Runs />}
      </div>
    </div>
  );
}
