'use client';

/**
 * "Track as asset" for one installed software entry on one host (GET /assets/{host}/software-setup decides what
 * applies; backend services/software_setup.py + software_track.py):
 *
 *   Step 1. Agent or Agentless, always both (how the HOST is connected only preselects one):
 *   - Agent: the agent LIBRARY opens on this software's category with its agent highlighted; the user picks a card,
 *     the software is tracked (mode=agent) and that agent's install command is issued for the new asset
 *     (SoftwareAgentInstall, live: "Waiting for the agent… / Connected"). No login question on this path.
 *   - Agentless, as Asset Discovery -> Connections does it, then
 *   Step 2 (Agentless only). Does it need a login to be checked? Pre-answered from its kind (database / web or app
 *      server / directory / mail: yes; desktop apps such as Chrome or 7-Zip: no); the user can change it.
 *     - needs a login: pick a saved login that fits (the software's engine, or the host's OS login) or the host's
 *       existing login, or save a new one with the FULL connection wizard inside the drawer; then connect and scan
 *     - no login: it is only tracked (mode=track): nothing is scanned or looked up at this step
 *
 * Tracking ONLY makes the software an asset. Afterwards it is scanned like every other asset, through its lanes; the
 * result says which ("Tracked. CIS runs through …; vulnerabilities come from …", from the backend).
 * As a full page (/assets/<host>/track) the same flow reads top to bottom with no nested scroll; Back returns to
 * the exact page it was opened from.
 *
 * Every path goes through POST /assets/{host}/setup-software, which keeps the backend's gates (login test, agent
 * rule, idempotency) and makes the software a full asset (inherits the host's record, "runs on" relationship,
 * history entry on both records, the host's findings in this software linked).
 */
import { useEffect, useRef, useState } from 'react';
import { useRouter } from 'next/navigation';
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { Cpu, KeyRound, Loader2, Radar, ShieldCheck } from 'lucide-react';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { BackLink } from '@/components/interactive/BackLink';
import ConnectWizardPage, { type Platform } from '@/app/(dashboard)/admin/integrations/connect/page';
import apiClient, { assetsApi, compliancePluginsApi, discoveryApi } from '@/lib/api';
import { SoftwareAgentInstall } from './SoftwareAgentInstall';
import AgentLibrary from '@/app/(dashboard)/admin/agents/_library';

export type SoftwareSetupEntry = {
  software_key: string | null;          // null: no scan identified it; the backend derives a key from the name
  name: string;
  version?: string;
  publisher?: string;
  promoted_asset_id?: number | null;
  /** older callers pass what the detected-software list knew; the drawer reads the live values itself */
  benchmark_available?: boolean; benchmark_name?: string; rule_count?: number;
};

type SavedLogin = { id: number; name: string; username: string; port?: number | null; kind: string; use: 'software' | 'host'; covers_host: boolean };
type Setup = {
  host: string; software_key: string; name: string; version?: string; promoted_asset_id?: number | null;
  /** 'awaiting_login' while the tracked asset still waits for the login its wizard was opened for */
  promoted_state?: string | null;
  kind: string | null; kind_label: string | null; benchmark_name: string | null; rule_count: number;
  reach: { mode: 'agent' | 'agentless'; label: string };
  agent_path: { host_agent: boolean; host_scan_reads?: boolean; why: string };
  non_credential: { mode: 'track'; why: string };
  credential: { available: boolean; why: string; kind?: string | null; host_login?: boolean; saved_logins?: SavedLogin[] };
  software_kind?: { kind: string; label: string; needs_login: boolean; library: { key: string; name: string; category: string; level?: string; built: boolean } | null };
};

export type SoftwareSetupDrawerProps = {
  open: boolean;
  onClose: () => void;
  hostAssetId: number;
  hostName?: string;
  hostIp?: string;
  entry: SoftwareSetupEntry;
  /** Called after a successful setup so parents can invalidate queries. */
  onComplete?: () => void;
  /** open straight on the connection wizard for this already-tracked asset ("Finish adding its login") */
  resumeChild?: number | null;
  /** 'page': the full Track page (no slide-over, no nested scroll); Back returns to the exact origin */
  variant?: 'drawer' | 'page';
};

const SAVED_LOGINS_HREF = '/asset-discovery?tab=connections&r.view=logins';
const OS_PLATFORMS: Platform[] = ['windows', 'linux', 'cisco', 'digitalocean'];

/* eslint-disable @typescript-eslint/no-explicit-any */
const errText = (e: any) => {
  const d = e?.response?.data?.detail;
  if (typeof d === 'string') return d;
  if (d?.message) return `${d.message}${d.hint ? `\n\nWhat to do: ${d.hint}` : ''}`;
  return e?.message || 'Setup failed';
};

type Done = { asset_id: number; how: string; scan?: 'started' | 'failed' | null; agent?: boolean; next?: string | null };

export function SoftwareSetupDrawer({ open, onClose, hostAssetId, hostName, hostIp, entry, onComplete, resumeChild, variant = 'drawer' }: SoftwareSetupDrawerProps) {
  const isPage = variant === 'page';
  const router = useRouter();
  // a new tracking is its own page (one decision per step, no nested scroll); the drawer stays for an asset that is
  // already tracked (finish its login, add a login)
  const toPage = !isPage && open && !resumeChild && !entry.promoted_asset_id;
  useEffect(() => {
    if (!toPage) return;
    router.push(trackHref(hostAssetId, entry, { name: hostName, ip: hostIp }));
    onClose();
  }, [toPage]); // eslint-disable-line react-hooks/exhaustive-deps
  const q = useQuery({
    queryKey: ['software-setup', hostAssetId, entry.software_key, entry.name, entry.version],
    queryFn: async () => (await apiClient.get<Setup>(`/assets/${hostAssetId}/software-setup`, {
      params: entry.software_key ? { software_key: entry.software_key } : { name: entry.name, version: entry.version ?? '' },
    })).data,
    enabled: open && !toPage, retry: false,
  });
  const S = q.data;
  const [route, setRoute] = useState<'agentless' | 'agent' | null>(null);
  const [path, setPath] = useState<'none' | 'login' | null>(null);
  const [pick, setPick] = useState<string>('');                  // 'saved:<id>' | 'host' | 'wizard'
  const [busy, setBusy] = useState(false);
  const [agentUp, setAgentUp] = useState(false);   // its agent has reported: the 'waiting' line goes
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<Done | null>(null);
  const [waitingChild, setWaitingChild] = useState<number | null>(null);   // created, waiting for its wizard login
  const [agentKey, setAgentKey] = useState<string | null>(null);   // the library card picked on the Agent path
  useEffect(() => { if (open && resumeChild) setWaitingChild(resumeChild); }, [open, resumeChild]);
  // the parent's refresh flips this row to "Asset #N" (or re-sorts it) and unmounts the drawer with it, so it runs on
  // close: the drawer stays open on its result (the agent's install command, the new asset's link)
  const refreshOnClose = useRef(false);

  useEffect(() => {
    if (!S) return;
    const own = !!S.software_kind?.needs_login;   // only software with its own users (databases) asks how and which login
    setRoute((r) => r ?? (own && S.reach.mode === 'agent' ? 'agent' : 'agentless'));
    setPath((p) => p ?? (own ? 'login' : 'none'));
    setAgentKey((k) => k ?? S.software_kind?.library?.key ?? null);
    const saved = S.credential.saved_logins ?? [];
    setPick((x) => x || (S.agent_path?.host_agent && S.credential.host_login && !S.kind ? 'host'   // an agent host: its agent first
      : saved[0] ? `saved:${saved[0].id}` : S.credential.host_login && !S.kind ? 'host' : 'wizard'));
  }, [S]);

  const base = { software_key: S?.software_key ?? entry.software_key ?? undefined, name: entry.name, version: entry.version };
  const setup = async (mode: string, extra: Record<string, unknown> = {}) =>
    (await assetsApi.setupSoftware(hostAssetId, { mode: mode as any, ...base, software_key: base.software_key as string, ...extra })).data as { asset_id: number; credential_id?: number; connection_id?: number | null; next?: string | null };
  const startScan = async (assetId: number, connectionId?: number | null) => {
    try { await compliancePluginsApi.scanAll(connectionId ? { asset_id: assetId, connection_id: connectionId } : { asset_id: assetId }); return 'started' as const; } catch { return 'failed' as const; }
  };
  async function run(fn: () => Promise<Done>) {
    setBusy(true); setError(null);
    try { setDone(await fn()); refreshOnClose.current = true; } catch (e: any) { setError(errText(e)); } finally { setBusy(false); }
  }

  // No login: it is only tracked; it is scanned afterwards like every other asset
  const withoutLogin = () => run(async () => { const r = await setup('track'); return { asset_id: r.asset_id, how: 'track', next: r.next }; });
  const withAgent = () => run(async () => { const r = await setup('agent'); return { asset_id: r.asset_id, how: 'agent', agent: true, next: r.next }; });
  const withSaved = (l: SavedLogin) => run(async () => {
    if (l.use === 'software') {
      const r = await setup('scan', { credential_id: l.id });
      return { asset_id: r.asset_id, how: 'login', scan: await startScan(r.asset_id), next: r.next };
    }
    if (S?.agent_path.host_agent) {
      // the host runs the CAIVA agent: scan the software over this login (SSH / WinRM) instead of through the agent;
      // the host is not re-collected over it, the agent stays its inventory source
      const r = await setup('host_connection', { credential_id: l.id });
      return { asset_id: r.asset_id, how: 'host', scan: await startScan(r.asset_id, r.connection_id), next: r.next };
    }
    // a host login from Saved logins: connect the host with it (Asset Discovery's reconnect), then scan through it
    await discoveryApi.reconnectAsset(hostAssetId, { credential_id: l.id });
    const r = await setup('host_connection');
    return { asset_id: r.asset_id, how: 'host', scan: await startScan(r.asset_id), next: r.next };
  });
  const withHost = () => run(async () => {
    const r = await setup('host_connection');
    return { asset_id: r.asset_id, how: 'host', scan: await startScan(r.asset_id), next: r.next };
  });
  const openWizard = async () => {
    // the asset exists first, so the wizard can bind a software login to it (a host login binds to the host)
    setBusy(true); setError(null);
    try { setWaitingChild((await setup('awaiting_login')).asset_id); refreshOnClose.current = true; }
    catch (e: any) { setError(errText(e)); } finally { setBusy(false); }
  };
  const wizardConnected = (c: { connection_id?: number; platform: Platform | null }) => {
    if (!waitingChild || !c.connection_id) return;
    void run(async () => {
      await apiClient.post(`/assets/${waitingChild}/software-login-connected`, { connection_id: c.connection_id });
      return { asset_id: waitingChild, how: 'wizard', scan: await startScan(waitingChild) };
    });
  };

  function handleClose() {
    setError(null); setDone(null); setBusy(false); setWaitingChild(null); onClose();
    if (refreshOnClose.current) { refreshOnClose.current = false; onComplete?.(); }
  }

  const host = S?.host || hostName || hostIp || 'the host';
  const tracked = S?.promoted_asset_id ?? entry.promoted_asset_id ?? null;
  const saved = S?.credential.saved_logins ?? [];
  const BTN = 'inline-flex w-full items-center justify-center gap-1.5 rounded-md bg-[#005B96] px-4 py-2.5 text-sm font-semibold text-white shadow-sm hover:bg-[#014A81] disabled:opacity-60';
  const CARD = (on: boolean) => `flex w-full cursor-pointer gap-3 rounded-lg border px-3.5 py-2.5 text-left ${on ? 'border-[#005B96] bg-[#EFF5FA]' : 'border-slate-200 bg-white hover:bg-slate-50'}`;
  const wide = (!!waitingChild && !done) || (route === 'agent' && tracked == null && !done);
  const kindInfo = S?.software_kind;
  // owner rule 2026-12-07: no login needed -> no questions: the host's agent (or its software list) covers it
  const noLogin = !!S && !kindInfo?.needs_login;
  const hostReads = noLogin && !!S?.agent_path?.host_agent && !!kindInfo?.library?.built;
  const scanReads = noLogin && !hostReads && !!S?.agent_path?.host_scan_reads;   // agentless host: its credentialed scan read it

  const title = entry.name || entry.software_key || 'Software';
  const subtitle = [entry.version, entry.publisher].filter(Boolean).join(' · ') || undefined;
  const body = (
      <div className="space-y-4" data-software-setup={variant}>
        {q.isLoading && <p className="flex items-center gap-2 text-sm text-slate-500"><Loader2 className="h-4 w-4 animate-spin" />Checking how {host} is reached…</p>}
        {q.isError && <p className="rounded-md border border-rose-200 bg-rose-50 p-3 text-sm text-rose-900">{errText(q.error)}</p>}

        {S && (
          <div className="flex items-start gap-2 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-[12.5px] text-slate-700" data-reach={S.reach.mode}>
            {S.reach.mode === 'agent' ? <Cpu className="mt-0.5 h-4 w-4 shrink-0 text-[#005B96]" /> : <Radar className="mt-0.5 h-4 w-4 shrink-0 text-[#005B96]" />}
            <span>{S.reach.label}</span>
          </div>
        )}

        {tracked != null && !done && !waitingChild && (S?.promoted_state === 'awaiting_login' ? (
          <div className="space-y-2.5 rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900" data-setup-awaiting>
            <p className="m-0"><Link href={`/assets/${tracked}`} className="font-semibold text-[#005B96] hover:underline">Asset #{tracked}</Link> is tracked and still waits for its login.</p>
            <button type="button" onClick={() => setWaitingChild(tracked)} data-setup-go="finish" className={BTN}>Finish adding its login</button>
          </div>
        ) : (
          <div className="rounded-lg border border-slate-200 bg-slate-50 px-4 py-3 text-sm text-slate-700">
            Already tracked as <Link href={`/assets/${tracked}`} className="font-semibold text-[#005B96] hover:underline">Asset #{tracked}</Link>.
          </div>
        ))}

        {done && (
          <div className="space-y-2.5" data-setup-done>
            <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-900">
              Now its own asset: <Link href={`/assets/${done.asset_id}`} className="font-semibold text-[#005B96] hover:underline" data-created-asset={done.asset_id}>Asset #{done.asset_id}</Link>, running on {host}.{' '}
              {done.how === 'track' ? (hostReads ? `${host}’s CAIVA agent reads it; its details fill in within a few minutes.`
                : scanReads ? `${host}’s credentialed scan read it; its details are on its page.` : '')
                : done.how === 'agent' ? (agentUp ? '' : S?.agent_path.host_agent ? `The host’s CAIVA agent has been asked to read it; its own agent below reads it in depth.` : `It shows "Waiting for the agent" until the agent below reports.`)
                : <>{done.how === 'host' ? 'It is scanned through the host’s login.' : <>Its login is in <Link href={SAVED_LOGINS_HREF} className="font-semibold text-[#005B96] hover:underline">Saved logins</Link>.</>}{' '}
                  {done.scan === 'started' ? 'Its CIS scan has started.' : done.scan === 'failed' ? 'Its CIS scan could not start; run it from the asset’s Compliance tab.' : ''}</>}
            </div>
            {done.next && <p className="m-0 rounded-lg border border-slate-200 bg-white px-4 py-3 text-[13px] leading-snug text-slate-700" data-setup-next>{done.next}</p>}
            {done.agent && S && <SoftwareAgentInstall softwareKey={agentKey ?? S.software_key} hostAssetId={hostAssetId} childAssetId={done.asset_id} softwareName={entry.name} hostIp={hostIp}
              onConnected={() => setAgentUp(true)}
              onReported={() => { refreshOnClose.current = true; }} />}
          </div>
        )}

        {S && !noLogin && tracked == null && !done && !waitingChild && (
          <div className="space-y-2" data-setup-route>
            <p className="m-0 text-sm font-semibold text-slate-900"><span className="mr-1.5 text-[#005B96]">1</span>How should CAIVA reach it?</p>
            <div className="grid grid-cols-2 gap-2">
              <button type="button" className={CARD(route === 'agent')} onClick={() => { setRoute('agent'); setError(null); }} data-setup-route-pick="agent">
                <Cpu className="mt-0.5 h-4 w-4 shrink-0 text-[#005B96]" />
                <span className="min-w-0"><span className="block text-sm font-semibold text-slate-900">Agent</span>
                  <span className="mt-0.5 block text-[12px] leading-snug text-slate-600">Pick its CAIVA agent from the library and install it.</span></span>
              </button>
              <button type="button" className={CARD(route === 'agentless')} onClick={() => { setRoute('agentless'); setError(null); }} data-setup-route-pick="agentless">
                <Radar className="mt-0.5 h-4 w-4 shrink-0 text-[#005B96]" />
                <span className="min-w-0"><span className="block text-sm font-semibold text-slate-900">Agentless</span>
                  <span className="mt-0.5 block text-[12px] leading-snug text-slate-600">Nothing installed: with a saved or new login, or without one.</span></span>
              </button>
            </div>
          </div>
        )}

        {S && !noLogin && route === 'agentless' && tracked == null && !done && !waitingChild && (
          <div className="space-y-2" data-setup-step="login">
            <p className="m-0 text-sm font-semibold text-slate-900"><span className="mr-1.5 text-[#005B96]">2</span>Does {entry.name} need a login to be checked?</p>
            <div className="grid grid-cols-2 gap-2">
              <button type="button" className={CARD(path === 'login')} onClick={() => { setPath('login'); setError(null); }} data-setup-path="login">
                <KeyRound className="mt-0.5 h-4 w-4 shrink-0 text-[#005B96]" />
                <span className="min-w-0"><span className="block text-sm font-semibold text-slate-900">Yes, a login</span>
                  <span className="mt-0.5 block text-[12px] leading-snug text-slate-600">It has its own users or settings to read (database, web server, directory, mail).</span></span>
              </button>
              <button type="button" className={CARD(path === 'none')} onClick={() => { setPath('none'); setError(null); }} data-setup-path="none">
                <Radar className="mt-0.5 h-4 w-4 shrink-0 text-[#005B96]" />
                <span className="min-w-0"><span className="block text-sm font-semibold text-slate-900">No login</span>
                  <span className="mt-0.5 block text-[12px] leading-snug text-slate-600">Track it as an asset; nothing is scanned at this step.</span></span>
              </button>
            </div>
            {kindInfo && (
              <p className="m-0 text-[11.5px] text-slate-500" data-setup-preanswer>
                CAIVA answered {kindInfo.needs_login ? 'yes' : 'no'}: {entry.name} is listed as <b>{kindInfo.label}</b>. Change it if that is wrong.
              </p>
            )}
          </div>
        )}

        {S && !noLogin && route === 'agent' && tracked == null && !done && !waitingChild && (
          <div className="space-y-2.5" data-setup-agent>
            <p className="m-0 text-sm font-semibold text-slate-900"><span className="mr-1.5 text-[#005B96]">2</span>Which CAIVA agent reads it?</p>
            <p className="m-0 text-[12.5px] text-slate-600">
              {kindInfo?.library ? <>The agent library is open on <b>{kindInfo.label}</b>; the {kindInfo.library.name} agent is highlighted. Pick the agent to install.</>
                : <>No agent in the library names {entry.name}; pick one that covers it, or track it now: it is read from {host}’s inventory until an agent reports.</>}
            </p>
            <div className={(isPage ? '' : 'max-h-[46vh] overflow-y-auto ') + 'rounded-lg border border-slate-200 bg-slate-50 p-2'} data-setup-library>
              <AgentLibrary embed={{ category: kindInfo?.library?.category ?? null, highlight: kindInfo?.library?.key ?? null, picked: agentKey, onPick: (a) => setAgentKey(a.key) }} />
            </div>
            {agentKey && <SoftwareAgentInstall softwareKey={agentKey} hostAssetId={hostAssetId} softwareName={agentKey === kindInfo?.library?.key ? entry.name : undefined} />}
            {error && <div className="whitespace-pre-line rounded-md border border-rose-200 bg-rose-50 p-3 text-sm text-rose-900" data-setup-error>{error}</div>}
            <button type="button" disabled={busy} onClick={withAgent} data-setup-go="agent" className={BTN}>
              {busy && <Loader2 className="h-4 w-4 animate-spin" />}{agentKey ? 'Track it and get the install command' : 'Track it and wait for an agent'}
            </button>
          </div>
        )}

        {S && route === 'agentless' && tracked == null && !done && !waitingChild && (
          <div className="space-y-2" data-setup-paths>
            {path === 'login' && S.benchmark_name && (
              <div className="flex items-center gap-2 rounded-lg border border-[#C9DCEA] bg-[#EFF5FA] px-3 py-2 text-[12.5px] text-[#014A81]">
                <ShieldCheck className="h-4 w-4 shrink-0" /><span><b>{S.rule_count}</b> CIS rules can check {entry.name} ({S.benchmark_name}) once it has a login.</span>
              </div>
            )}
            {path === 'none' && <p className="m-0 text-[12.5px] leading-snug text-slate-600" data-setup-none-why>
              {!noLogin ? S.non_credential.why
                : hostReads ? <>{entry.name} needs no login, so nothing is installed for it. {host}’s CAIVA agent already reads it: version, publisher, install path, services and settings{kindInfo?.kind === 'browser' ? ', policies and extensions' : ''}. They show on its asset page once it is tracked.</>
                : scanReads ? <>{entry.name} needs no login, so nothing is installed for it. {host}’s credentialed scan already reads it: version, publisher, install path, signature and services. They show on its asset page once it is tracked.</>
                : <>{entry.name} needs no login. It is tracked from {host}’s software list; its version is checked for vulnerabilities. With the CAIVA agent on {host}, its settings are read too.</>}
            </p>}
            {path === 'login' && <p className="m-0 text-[12.5px] leading-snug text-slate-600">{S.credential.why}</p>}

            {error && <div className="whitespace-pre-line rounded-md border border-rose-200 bg-rose-50 p-3 text-sm text-rose-900" data-setup-error>{error}</div>}

            {path === 'none' && (
              <button type="button" disabled={busy} onClick={() => void withoutLogin()} data-setup-go="none" className={BTN}>
                {busy && <Loader2 className="h-4 w-4 animate-spin" />}
                Track it
              </button>
            )}

            {path === 'login' && (
              <div className="space-y-2" data-setup-logins>
                <p className="m-0 text-sm font-semibold text-slate-900"><span className="mr-1.5 text-[#005B96]">3</span>Which login does CAIVA use?</p>
                {saved.length > 0 && <p className="m-0 text-[11.5px] font-bold uppercase tracking-[.05em] text-slate-500">Saved logins</p>}
                {saved.map((l) => (
                  <label key={l.id} className={CARD(pick === `saved:${l.id}`)} data-saved-login-option={l.id}>
                    <input type="radio" name="sw-login" className="mt-1 accent-[#005B96]" checked={pick === `saved:${l.id}`} onChange={() => setPick(`saved:${l.id}`)} />
                    <span className="min-w-0"><span className="block text-sm font-semibold text-slate-900">{l.name}</span>
                      <span className="block text-[12px] text-slate-600">Saved login · {l.username}{l.port ? ` · port ${l.port}` : ''} · {l.use === 'host' ? `${host}'s login` : 'this software’s login'}{l.covers_host ? ' · for this host' : ''}</span></span>
                  </label>
                ))}
                {S.credential.host_login && !S.kind && (
                  <label className={CARD(pick === 'host')}>
                    <input type="radio" name="sw-login" className="mt-1 accent-[#005B96]" checked={pick === 'host'} onChange={() => setPick('host')} />
                    <span className="min-w-0"><span className="block text-sm font-semibold text-slate-900">{host}’s login (already connected)</span>
                      <span className="block text-[12px] text-slate-600">No new login.</span></span>
                  </label>
                )}
                <label className={CARD(pick === 'wizard')} data-saved-login-option="wizard">
                  <input type="radio" name="sw-login" className="mt-1 accent-[#005B96]" checked={pick === 'wizard'} onChange={() => setPick('wizard')} />
                  <span className="min-w-0"><span className="block text-sm font-semibold text-slate-900">{saved.length ? 'Save a new login' : 'No saved login fits: save a new one'}</span>
                    <span className="block text-[12px] text-slate-600">The connection wizard opens here, as in Asset Discovery → Connections: pick what you connect, enter the login, test it; it is saved in Saved logins.</span></span>
                </label>
                <button type="button" disabled={busy} data-setup-go={pick.startsWith('saved:') ? 'saved' : pick}
                  onClick={() => {
                    if (pick === 'host') void withHost();
                    else if (pick === 'wizard') void openWizard();
                    else { const l = saved.find((x) => `saved:${x.id}` === pick); if (l) void withSaved(l); }
                  }} className={BTN}>
                  {busy && <Loader2 className="h-4 w-4 animate-spin" />}
                  {pick === 'wizard' ? 'Open the connection wizard' : 'Test the login, connect and scan'}
                </button>
              </div>
            )}
          </div>
        )}

        {waitingChild && !done && (
          <div className="space-y-2" data-setup-wizard>
            <p className="m-0 rounded-md border border-[#C9DCEA] bg-[#EFF5FA] px-3 py-2 text-[12.5px] text-[#014A81]">
              <Link href={`/assets/${waitingChild}`} className="font-semibold text-[#005B96] hover:underline">Asset #{waitingChild}</Link> is tracked and waits for its login.
              Pick what you are connecting: a database login is saved for {entry.name}; a Windows / Linux login for {host}.
            </p>
            {error && <div className="whitespace-pre-line rounded-md border border-rose-200 bg-rose-50 p-3 text-sm text-rose-900" data-setup-error>{error}</div>}
            <div className="rounded-lg border border-slate-200">
              <ConnectWizardPage embedded
                assetIdFor={(p) => (OS_PLATFORMS.includes(p) ? hostAssetId : waitingChild)}
                prefill={{ hostname: hostIp || hostName || '', label: entry.name }}
                onConnected={wizardConnected} />
            </div>
          </div>
        )}
      </div>
  );
  if (toPage) return null;
  if (isPage) {
    return (
      <div className="mx-auto w-full max-w-3xl space-y-4 px-4 py-4" data-track-page>
        <div className="flex items-start justify-between gap-3 border-b border-slate-200 pb-3">
          <div className="min-w-0">
            <p className="m-0 text-[11.5px] font-semibold uppercase tracking-[.05em] text-slate-500">Track as asset · on {host}</p>
            <h1 className="m-0 truncate text-lg font-semibold text-slate-900">{title}</h1>
            {subtitle && <p className="m-0 text-[12.5px] text-slate-500">{subtitle}</p>}
          </div>
          <BackLink fallback={`/assets/${hostAssetId}`} fallbackLabel={host} />
        </div>
        {body}
      </div>
    );
  }
  return (
    <RightSlidePanel isOpen={open} onClose={handleClose} title={title} subtitle={subtitle} width={wide ? 'w-full max-w-3xl' : 'w-full max-w-lg'}>
      {body}
    </RightSlidePanel>
  );
}

/** The Track page's URL for one software entry on one host. */
export const trackHref = (hostId: number, e: { software_key?: string | null; name: string; version?: string | null; publisher?: string | null },
                          host?: { name?: string | null; ip?: string | null }) => {
  const q = new URLSearchParams();
  if (e.software_key) q.set('software_key', e.software_key);
  q.set('name', e.name);
  if (e.version) q.set('version', e.version);
  if (e.publisher) q.set('publisher', e.publisher);
  if (host?.name) q.set('host_name', host.name);
  if (host?.ip) q.set('host_ip', host.ip);
  return `/assets/${hostId}/track?${q.toString()}`;
};
