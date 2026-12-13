'use client';

export const dynamic = 'force-dynamic';

import React, { useEffect, useMemo, useState } from 'react';
import { useRouter, useSearchParams } from 'next/navigation';
import { useLocalSearch } from '@/components/interactive/LocalSearchBar';
import { apiClient } from '@/lib/api';
import { usePermissions } from '@/hooks/usePermissions';
import { SqlDbForm, type SqlPlatformId } from '@/components/integrations/SqlDbForm';

export type Platform =
  | 'windows' | 'linux'
  | 'cisco'
  | 'oracle' | 'mssql' | 'postgres' | 'mysql' | 'mongodb' | 'redis' | 'proxysql'
  | 'ad'
  | 'aws' | 'digitalocean' | 'digitalocean_api' | 'azure' | 'gcp' | 'k8s'
  | 'snmp';
type ConnectMode = 'installer' | 'manual';

type IssueTokenResp = {
  token: string;
  nonce: string;
  expires_in: number;
  script_url: string;
};

type StatusResp = {
  state: 'pending' | 'ready';
  hostname?: string;
  os_name?: string;
  connection_id?: number;
  asset_id?: number;
};

export const PLATFORMS: Array<{ id: Platform; label: string; logo: string; subtitle: string }> = [
  { id: 'windows',      label: 'Windows Server',          logo: '🪟', subtitle: 'WinRM over HTTPS — read-only audit account' },
  { id: 'linux',        label: 'Linux Server',            logo: '🐧', subtitle: 'SSH key-based access — read-only audit user' },
  { id: 'cisco',        label: 'Cisco / Network device',  logo: '📡', subtitle: 'SSH port 22 — read-only enable account on the router' },
  { id: 'oracle',       label: 'Oracle Database',         logo: '🔶', subtitle: 'TNS 1521 — read-only DB user for CIS Oracle audit' },
  { id: 'mssql',        label: 'Microsoft SQL Server',    logo: '🟦', subtitle: 'TDS 1433 — read-only login. CIS MSSQL Benchmark.' },
  { id: 'postgres',     label: 'PostgreSQL',              logo: '🐘', subtitle: 'libpq 5432 — read-only user. CIS PostgreSQL Benchmark.' },
  { id: 'mysql',        label: 'MySQL / MariaDB',         logo: '🐬', subtitle: 'MySQL 3306 — read-only user. CIS MySQL Benchmark.' },
  { id: 'mongodb',      label: 'MongoDB',                 logo: '🍃', subtitle: 'MongoDB 27017 — clusterMonitor role. Health checks.' },
  { id: 'redis',        label: 'Redis',                   logo: '🟥', subtitle: 'Redis 6379 — read-only ACL user. Health checks.' },
  { id: 'proxysql',     label: 'ProxySQL',                logo: '🔀', subtitle: 'Admin interface 6032 — stats user. Health checks.' },
  { id: 'ad',           label: 'Active Directory / LDAP', logo: '🗂️', subtitle: 'Bind once — bulk-discover every domain-joined computer + onboard with shared creds.' },
  { id: 'aws',          label: 'AWS Account',             logo: '☁️', subtitle: 'IAM read-only access key' },
  // A single DigitalOcean droplet is just a Linux host over SSH — connect it with
  // the "Linux Server" card. Only the account (API token) needs its own entry.
  { id: 'digitalocean_api', label: 'DigitalOcean', logo: '🌊', subtitle: 'Read-only API token — all droplets, volumes, VPCs, DBs, K8s' },
  { id: 'azure',        label: 'Azure subscription',      logo: '🟦', subtitle: 'Service principal with Reader (+ Cognitive Services User) roles. Resources and AI inventory.' },
  { id: 'gcp',          label: 'Google Cloud project',    logo: '🟨', subtitle: 'Service-account key with Viewer + Vertex AI Viewer roles. Identity and AI inventory.' },
  { id: 'k8s',          label: 'Kubernetes cluster',      logo: '☸️', subtitle: 'Any K8s 1.24+ — kubeconfig or server+token.' },
  { id: 'snmp',         label: 'SNMP device',             logo: '📶', subtitle: 'SNMPv2c UDP 161 — read-only community. Routers, switches, printers, UPS, NAS.' },
];

// Categorisation matches the package layout. Each group's hint explains
// when this scan path is the right choice versus the endpoint-agent
// alternative on /admin/agents.
export const PLATFORM_GROUPS: Array<{ key: string; title: string; hint: string; ids: Platform[] }> = [
  {
    key: 'hosts',
    title: 'Hosts & servers',
    hint:
      "If you can install software on the box, the endpoint agent (see IT Asset → Agents) is usually easier. Use these cards for hosts you can only reach by network — production servers behind NAT, or boxes the AD service account already has WinRM/SSH on.",
    ids: ['windows', 'linux'],
  },
  {
    key: 'network',
    title: 'Network devices',
    hint:
      "Switches, routers, firewalls, printers, UPS. SNMP device: a read-only SNMP login, used for live network monitoring (health, alarms, network map links, port load). Cisco / Network device: a read-only SSH login, used for configuration backup and CIS checks.",
    ids: ['snmp', 'cisco'],
  },
  {
    key: 'databases',
    title: 'Databases',
    hint:
      "Read-only audit user on each engine. Same pattern as the connect-wizard for hosts — one credential per engine type, but one credential row can scope to many DB instances.",
    ids: ['oracle', 'mssql', 'postgres', 'mysql', 'mongodb', 'redis', 'proxysql'],
  },
  {
    key: 'identity',
    title: 'Identity',
    hint:
      "Active Directory / LDAP read-only bind. Used by the CIS AD benchmark and by other modules to enumerate group membership.",
    ids: ['ad'],
  },
  {
    key: 'cloud',
    title: 'Cloud accounts',
    hint:
      "Public-internet provider APIs, no on-prem reachability concern. Cloud agentless (this page) is the only sensible path — no agent goes on an AWS account.",
    ids: ['aws', 'digitalocean_api', 'azure', 'gcp', 'k8s'],
  },
];

// Default port per platform — used by the manual-creds form so the
// operator doesn't have to type the well-known value. Port input is
// hidden from the UI; the backend receives the correct port baked into
// winrm_endpoint / ssh_endpoint. Operators with a non-standard port
// edit the connection in /integrations/connections after creation.
const DEFAULT_PORTS: Record<Platform, string> = {
  windows: '5986',
  linux: '22',
  cisco: '22',
  oracle: '1521',
  mssql: '1433',
  postgres: '5432',
  mysql: '3306',
  mongodb: '27017',
  redis: '6379',
  proxysql: '6032',
  ad: '636',
  aws: '443',
  digitalocean: '22',
  digitalocean_api: '443',
  azure: '443',
  gcp: '443',
  snmp: '161',
  k8s: '443',
};

export default function ConnectWizardPage({
  embedded = false,
  initialPlatform = null,
  assetIdFor,
  prefill,
  onConnected,
}: {
  /** Compact mode for embedding inside Asset Discovery "Add connection" popup. */
  embedded?: boolean;
  /** Skip the platform picker and open directly on this platform. */
  initialPlatform?: Platform | null;
  /** Embedded in "Track as asset": the asset the new login is bound to, per platform picked (a host login
   *  binds to the host, a database login to the software asset). Overrides ?asset_id. */
  assetIdFor?: (p: Platform) => number | null | undefined;
  /** Embedded: hostname / label typed in for the user (overrides the URL prefill when set). */
  prefill?: { hostname?: string; label?: string };
  /** Embedded: called once when the connection is tested, saved and ready. */
  onConnected?: (s: { connection_id?: number; asset_id?: number; platform: Platform | null }) => void;
} = {}) {
  // Search the platform picker (name, protocol / what it audits). Its own URL namespace so it never
  // collides with a page that embeds the wizard.
  const platformSearch = useLocalSearch(PLATFORMS, {
    ns: 'w', noun: 'platforms', placeholder: 'Search platforms: Windows, Oracle, SSH, Kubernetes…',
    fields: [{ key: 'label', label: 'Platform' }, { key: 'subtitle', label: 'Protocol / purpose' }],
    text: (p, f) => (f === 'subtitle' ? p.subtitle : p.label),
  });
  const router = useRouter();
  const navigate = (path: string) => router.push(path);
  // Spec: this wizard onboards new infrastructure — must be gated to
  // Tenant Admin / Scanning Admin (both with compliance:agents:manage).
  const { hasPermission, isLoading: permsLoading } = usePermissions();
  const canConnect = hasPermission('compliance:agents:manage');

  // ALL hooks must run unconditionally — permission early-return goes AFTER
  // the hook block. Returning above useState/useEffect reintroduces the
  // "Rendered fewer hooks than expected" crash when perms resolve to denied.
  const [picked, setPicked] = useState<Platform | null>(null);
  const [mode, setMode] = useState<ConnectMode>('manual'); // default to manual — enterprise reality
  const [issuing, setIssuing] = useState(false);
  const [tokenData, setTokenData] = useState<IssueTokenResp | null>(null);
  const [status, setStatus] = useState<StatusResp | null>(null);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Pre-fill state read from URL params. When the operator clicks
  // "Connect" on an asset row in /assets, we navigate here with
  // ?asset_id=N&hostname=H&platform=windows so the form opens with
  // hostname already typed in — the operator only enters username +
  // password. The /assets list page does the asset→platform translation
  // from os_family so the URL is self-contained.
  const [prefillHostname, setPrefillHostname] = useState<string>('');
  const [prefillAssetId, setPrefillAssetId] = useState<number | null>(null);
  const [prefillLabel, setPrefillLabel] = useState<string>('');
  // Bulk-connect — set when /assets sends `?asset_ids=1,2,3`. Holds the
  // list of asset rows we'll iterate handshake against after the
  // operator enters credentials once.
  const [bulkAssetIds, setBulkAssetIds] = useState<number[]>([]);
  useEffect(() => {
    if (prefill?.hostname) setPrefillHostname(prefill.hostname);
    if (prefill?.label) setPrefillLabel(prefill.label);
  }, [prefill?.hostname, prefill?.label]);

  // React to ?asset_id / ?hostname / ?platform / ?asset_ids URL params.
  // useSearchParams() is reactive — if Next.js client-routes to the wizard
  // with a different asset_id (e.g. the operator clicked "Connect this
  // asset" from two different asset pages in the same session), state
  // re-syncs instead of stale-binding the first asset id.
  const searchParams = useSearchParams();
  useEffect(() => {
    if (!searchParams) return;
    const p = searchParams.get('platform') as Platform | null;
    const host = searchParams.get('hostname');
    const aid = searchParams.get('asset_id');
    const aidsCsv = searchParams.get('asset_ids');
    const lbl = searchParams.get('label');
    if (host) setPrefillHostname(host);
    if (lbl) setPrefillLabel(lbl);
    if (aid && !Number.isNaN(Number(aid))) setPrefillAssetId(Number(aid));
    else setPrefillAssetId(null);  // clear stale id when navigating without one
    if (aidsCsv) {
      const ids = aidsCsv.split(',')
        .map((s) => Number(s.trim()))
        .filter((n) => !Number.isNaN(n) && n > 0);
      if (ids.length > 0) setBulkAssetIds(ids);
    }
    const valid = ['windows', 'linux', 'cisco', 'oracle', 'mssql', 'postgres',
                   'mysql', 'mongodb', 'redis', 'proxysql', 'ad', 'aws', 'digitalocean', 'digitalocean_api', 'azure', 'gcp', 'k8s', 'snmp'] as const;
    // Prefer explicit initialPlatform (embedded discovery popup) over URL.
    const boot = initialPlatform || p;
    if (boot && (valid as readonly string[]).includes(boot) && !picked) {
      // Defer to next tick so the empty-state UI doesn't flash first.
      void startWizard(boot as Platform);
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchParams, initialPlatform]);

  // Once we have a nonce, poll status every 3s
  useEffect(() => {
    if (!tokenData?.nonce) return;
    const tick = async () => {
      try {
        const r = await apiClient.get(`/connect-wizard/status/${tokenData.nonce}`);
        setStatus(r.data as StatusResp);
        if ((r.data as StatusResp).state === 'ready') {
          return true;
        }
      } catch (e) {
        // ignore transient
      }
      return false;
    };
    let stop = false;
    const loop = async () => {
      while (!stop) {
        const done = await tick();
        if (done) break;
        await new Promise((r) => setTimeout(r, 3000));
      }
    };
    loop();
    return () => { stop = true; };
  }, [tokenData?.nonce]);

  async function startWizard(p: Platform) {
    // AD / LDAP has its own credential-driven discovery flow (no per-host
    // token needed — the bind enumerates the whole domain). Route there
    // instead of the standard handshake path.
    if (p === 'ad') {
      router.push('/admin/integrations/connect/ad-discover');
      return;
    }
    setPicked(p);
    setError(null);
    setIssuing(true);
    try {
      const r = await apiClient.post('/connect-wizard/issue-token', { platform: p });
      setTokenData(r.data as IssueTokenResp);
    } catch (e: any) {
      setError(e?.response?.data?.detail || e?.message || 'Failed to start wizard');
    } finally {
      setIssuing(false);
    }
  }

  const oneLiner = useMemo(() => {
    if (!tokenData) return '';
    // Build the backend URL the operator's target host will download from.
    // Priority: NEXT_PUBLIC_BACKEND_URL (the explicit deploy-time public URL,
    // set in .env / staging .env.production) → window origin (works in
    // single-port deployments where backend and frontend share a hostname).
    // The legacy ":5000" port swap was a dev-only convenience that broke
    // every deployment using a different backend port — drop it entirely.
    const envBackend = process.env.NEXT_PUBLIC_BACKEND_URL;
    const base = (envBackend && envBackend.replace(/\/$/, '')) || window.location.origin;
    // script_url already includes "/grc/connect-wizard/..." from backend
    const url = `${base}${tokenData.script_url}`;
    if (picked === 'windows') {
      return `iwr ${url} -UseBasicParsing | Select-Object -ExpandProperty Content | iex`;
    }
    if (picked === 'linux') {
      return `curl -fsSL ${url} | sudo bash`;
    }
    return url;
  }, [tokenData, picked]);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(oneLiner);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {/* clipboard blocked */}
  };

  // Embedded: the asset this login binds to depends on the platform picked; tell the host page once it is ready.
  const boundAssetId = (assetIdFor && picked ? assetIdFor(picked) : undefined) ?? prefillAssetId;
  useEffect(() => {
    if (status?.state === 'ready' && onConnected) onConnected({ connection_id: status.connection_id, asset_id: status.asset_id, platform: picked });
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [status?.state]);

  // Once ready, push the operator either back to the asset they came from
  // (so the Compliance tab can refresh AI Classification + matched benchmark
  // with the new connection data), or to the dashboard when the wizard was
  // opened standalone (no anchor). Embedded mode stays put — the parent
  // popup owns dismissal.
  useEffect(() => {
    if (embedded) return;
    if (status?.state === 'ready') {
      const target = prefillAssetId
        ? `/assets/${prefillAssetId}?tab=compliance`
        : '/asset-discovery';
      const t = setTimeout(() => navigate(target), 4000);
      return () => clearTimeout(t);
    }
  }, [status?.state, navigate, prefillAssetId, embedded]);

  // Permission gate — AFTER every hook above. Returning earlier crashes React
  // when perms flip from loading → denied (fewer hooks on the next render).
  if (!permsLoading && !canConnect) {
    return (
      <div className={embedded ? 'p-6' : 'min-h-screen bg-slate-50'}>
        <div className={embedded ? '' : 'max-w-2xl mx-auto px-4 py-16'}>
          <div className="bg-white rounded-xl shadow-lg border border-slate-200 p-8 text-center">
            <div className="text-5xl mb-3">🔒</div>
            <h1 className="text-xl font-semibold text-slate-900 mb-2">Connect Wizard is locked</h1>
            <p className="text-sm text-slate-600 mb-4">
              Onboarding new Windows / Linux / AWS targets is restricted to users with the
              {' '}<strong>compliance:agents:manage</strong> permission (Tenant Admin or
              Scanning Admin role). Ask your tenant admin to grant the right role.
            </p>
            {!embedded && (
              <button
                onClick={() => navigate('/asset-discovery')}
                className="px-4 py-2 bg-primary-600 text-[color:var(--color-on-base,#0a0a0a)] text-sm rounded-md hover:bg-primary-700"
              >
                ← Back to dashboard
              </button>
            )}
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className={embedded ? '' : 'min-h-screen bg-slate-50'}>
      <div className={embedded ? 'px-2 py-2' : 'max-w-3xl mx-auto px-4 py-8'}>
        {!embedded && (
          <div className="text-center mb-8">
            <h1 className="text-3xl font-bold text-slate-900 mb-2">Connect your first server</h1>
            <p className="text-slate-600">
              CAIVA needs at least one connected server to scan against. Pick a platform — we&apos;ll generate a one-liner that sets up everything for you.
            </p>
          </div>
        )}

        {!tokenData && !initialPlatform && (
          <>
            {/* Quick-start callout — explain the one-device-at-a-time flow.
                Each connection authenticates with a username + password
                stored encrypted at rest. Operators with 100+ assets work
                through the IT Assets list one row at a time. */}
            {!embedded && (
            <div className="mb-6 rounded-xl border border-slate-200 bg-slate-50 p-4">
              <div className="flex items-start gap-3">
                <span className="text-2xl">🔑</span>
                <div className="flex-1">
                  <h3 className="text-sm font-semibold text-slate-900">One device at a time</h3>
                  <p className="mt-1 text-xs text-slate-600 leading-relaxed">
                    Each connection pairs ONE credential (username + password) with ONE target host. CAIVA encrypts the password with your tenant&apos;s Fernet key and only uses it at scan time.
                  </p>
                  <p className="mt-2 text-xs text-slate-600">
                    <strong>Got assets in IT Assets already?</strong>{' '}
                    Skip this picker — go to{' '}
                    <a href="/assets" className="underline font-semibold text-primary-700 hover:text-primary-800">
                      IT Assets
                    </a>{' '}
                    and click the <strong>Connect</strong> button on the asset row. The wizard opens with the hostname pre-filled — you only enter username + password.
                  </p>
                </div>
              </div>
            </div>
            )}

            {/* Grouped platform picker — match Hassan's reference layout. */}
            <div className="mb-4">{platformSearch.bar}</div>
            {platformSearch.none}
            {PLATFORM_GROUPS.map((g) => {
              const lookup = new Map(platformSearch.shown.map((p) => [p.id, p]));
              if (!g.ids.some((id) => lookup.has(id))) return null;
              return (
                <div key={g.key} className="mb-6">
                  <div className="mb-2 flex items-baseline justify-between gap-3">
                    <h2 className="text-sm font-semibold uppercase tracking-wide text-slate-700">
                      {g.title}
                    </h2>
                  </div>
                  <p className="mb-3 text-xs leading-relaxed text-slate-500">
                    {g.hint}
                  </p>
                  <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                    {g.ids.map((id) => {
                      const p = lookup.get(id);
                      if (!p) return null;
                      return (
                        <button
                          key={p.id}
                          onClick={() => startWizard(p.id)}
                          disabled={issuing}
                          className={`group p-6 rounded-xl border-2 transition-all text-left cursor-pointer ${
                            picked === p.id
                              ? 'border-primary-500 bg-primary-50'
                              : 'border-slate-200 bg-white hover:border-primary-300 hover:shadow-md'
                          }`}
                        >
                          <div className="text-4xl mb-2">{p.logo}</div>
                          <div className="font-semibold text-slate-900 mb-1">{p.label}</div>
                          <div className="text-xs text-slate-600">{p.subtitle}</div>
                        </button>
                      );
                    })}
                  </div>
                </div>
              );
            })}

            {error && (
              <div className="rounded-lg bg-rose-50 border border-rose-200 p-3 text-sm text-rose-700 mb-4">
                {error}
              </div>
            )}

            {!embedded && (
              <div className="text-center">
                <button
                  onClick={() => navigate('/asset-discovery')}
                  className="text-sm text-slate-500 hover:text-slate-700 hover:underline"
                >
                  Skip for now — I&apos;ll connect later
                </button>
              </div>
            )}
          </>
        )}

        {/* Embedded / URL-bootstrapped: wait for issue-token before the form. */}
        {!tokenData && initialPlatform && (
          <div className="rounded-xl border border-slate-200 bg-white p-6 text-center text-sm text-slate-600">
            {error ? (
              <div className="text-rose-700">
                <p className="mb-3">{error}</p>
                <button
                  type="button"
                  className="text-primary-600 hover:underline"
                  onClick={() => void startWizard(initialPlatform)}
                >
                  Retry
                </button>
              </div>
            ) : (
              <p>{issuing ? 'Starting connection…' : 'Preparing form…'}</p>
            )}
          </div>
        )}

        {/* The installer-script mode (one-liner PowerShell that the IT team
            paste into the target Windows server) was removed per operator
            feedback. The Manual Credentials path covers every onboarding
            scenario without asking the customer to run arbitrary code, and
            the wizard's live pre-flight catches bad creds before save. */}

        {tokenData && status?.state !== 'ready' && picked === 'aws' && (
          <AwsForm
            token={tokenData.token}
            onCancel={() => {
              setTokenData(null); setPicked(null); setStatus(null);
              if (initialPlatform) void startWizard(initialPlatform);
            }}
          />
        )}

        {tokenData && status?.state !== 'ready' && picked === 'digitalocean_api' && (
          <DoAccountForm
            token={tokenData.token}
            onCancel={() => { setTokenData(null); setPicked(null); setStatus(null); }}
          />
        )}

        {tokenData && status?.state !== 'ready' && picked === 'gcp' && (
          <GcpProjectForm
            token={tokenData.token}
            onCancel={() => { setTokenData(null); setPicked(null); setStatus(null); }}
          />
        )}

        {tokenData && status?.state !== 'ready' && picked === 'azure' && (
          <AzureSubscriptionForm
            token={tokenData.token}
            onCancel={() => { setTokenData(null); setPicked(null); setStatus(null); }}
          />
        )}

        {tokenData && status?.state !== 'ready' && picked && ['postgres', 'mssql', 'mysql', 'oracle', 'mongodb', 'redis', 'proxysql'].includes(picked) && (
          <SqlDbForm
            platform={picked as SqlPlatformId}
            token={tokenData.token}
            initialHostname={prefillHostname}
            initialLabel={prefillLabel}
            assetId={boundAssetId}
            onCancel={() => {
              setTokenData(null); setPicked(null); setStatus(null);
              if (initialPlatform) void startWizard(initialPlatform);
            }}
          />
        )}

        {/* Bulk-connect form — entered from /assets when the operator
            ticks N rows and clicks "Connect N selected". Same backend
            handshake endpoint, just iterated per asset with progress. */}
        {tokenData && status?.state !== 'ready' && picked && bulkAssetIds.length > 0 && (picked === 'windows' || picked === 'linux' || picked === 'digitalocean') && (
          <BulkCredsForm
            platform={picked}
            token={tokenData.token}
            assetIds={bulkAssetIds}
            onCancel={() => { setTokenData(null); setPicked(null); setStatus(null); setBulkAssetIds([]); }}
          />
        )}

        {tokenData && status?.state !== 'ready' && picked && bulkAssetIds.length === 0 && (picked === 'windows' || picked === 'linux' || picked === 'digitalocean') && (
          <ManualCredsForm
            platform={picked}
            token={tokenData.token}
            initialHostname={prefillHostname}
            initialLabel={prefillLabel}
            assetId={boundAssetId}
            onCancel={() => { setTokenData(null); setPicked(null); setStatus(null); }}
          />
        )}

        {/* Platforms whose full credential schema isn't shipped yet show
            a preview card so the operator knows what to expect. Each one
            has a backend runner ready (extended_runners.py), they just
            need a per-platform form (TNS hostname, MSSQL instance, AD
            base DN, AWS access key, etc.). Track in the deferred Phase 2
            of the CIS Module Updated drop. */}
        {tokenData && status?.state !== 'ready' && picked === 'snmp' && (
          <SnmpForm
            token={tokenData.token}
            initialHostname={prefillHostname}
            initialLabel={prefillLabel}
            assetId={boundAssetId}
            onCancel={() => { setTokenData(null); setPicked(null); setStatus(null); }}
          />
        )}

        {tokenData && status?.state !== 'ready' && picked === 'k8s' && (
          <K8sKubeconfigForm
            initialHostname={prefillHostname}
            initialLabel={prefillLabel}
            onCancel={() => { setTokenData(null); setPicked(null); setStatus(null); }}
          />
        )}

        {tokenData && status?.state !== 'ready' && picked && !['windows', 'linux', 'digitalocean', 'digitalocean_api', 'gcp', 'azure', 'aws', 'postgres', 'mssql', 'mysql', 'oracle', 'mongodb', 'redis', 'proxysql', 'snmp', 'k8s'].includes(picked) && (
          <div className="bg-white rounded-xl shadow-md p-8 border border-amber-200 max-w-3xl mx-auto text-center">
            <div className="text-5xl mb-3">🚧</div>
            <h2 className="text-xl font-bold text-slate-900 mb-2">
              {PLATFORMS.find(p => p.id === picked)?.label} wizard coming soon
            </h2>
            <p className="text-sm text-slate-600 mb-4">
              The backend runner for this platform is ready. The per-platform credential form
              (e.g. {picked === 'cisco' ? 'enable secret + SSH user' :
                picked === 'ad' ? 'bind DN + base DN' :
                picked === 'k8s' ? 'kubeconfig file or server + token' :
                'platform-specific credentials'}) is in the next drop.
            </p>
            <p className="text-xs text-slate-500 mb-4">
              {picked === 'ad'
                ? <>To import users from Active Directory / LDAP now, use{' '}
                    <a href="/admin?tab=connectors" className="underline">Administration → Connectors → Directory</a>.</>
                : <>Until then, scan this platform without a login from Vulnerabilities → Scan.</>}
            </p>
            <button
              onClick={() => { setTokenData(null); setPicked(null); setStatus(null); }}
              className="text-sm text-primary-600 hover:underline"
            >
              ← Pick a different platform
            </button>
          </div>
        )}

        {status?.state === 'ready' && (
          <div className="bg-white rounded-xl shadow-md p-8 border-2 border-emerald-300 text-center">
            <div className="text-5xl mb-3">✅</div>
            <h2 className="text-2xl font-bold text-slate-900 mb-2">Connected!</h2>
            <p className="text-slate-600 mb-4">
              <strong className="text-slate-900">{status.hostname}</strong> is now ready to scan.
            </p>
            {status.os_name && (
              <p className="text-sm text-slate-500 mb-4">Detected OS: {status.os_name}</p>
            )}
            {prefillAssetId ? (
              <>
                <div className="text-xs text-slate-500">
                  Returning you to the asset&apos;s Compliance tab in a moment so the AI Classification
                  and matched benchmark refresh with the new connection data…
                </div>
                <button
                  onClick={() => navigate(`/assets/${prefillAssetId}?tab=compliance`)}
                  className="mt-5 px-5 py-2 bg-primary-600 text-[color:var(--color-on-base,#0a0a0a)] rounded-lg text-sm font-medium hover:bg-primary-700"
                >
                  Back to this asset →
                </button>
              </>
            ) : (
              <>
                <div className="text-xs text-slate-400">
                  Taking you to your dashboard in a moment…
                </div>
                <button
                  onClick={() => navigate('/asset-discovery')}
                  className="mt-5 px-5 py-2 bg-primary-600 text-[color:var(--color-on-base,#0a0a0a)] rounded-lg text-sm font-medium hover:bg-primary-700"
                >
                  Go to dashboard now →
                </button>
              </>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

// ─── Manual credentials form ─────────────────────────────────────────────────
// Used when the customer's IT team has ALREADY provisioned a service account
// on the target machine. Customer just enters IP/hostname + creds and we
// store the connection. No installer needed.
//
// Works for Windows (WinRM 5986), Linux SSH (22), DigitalOcean droplets (22),
// routers/firewalls/appliances where running our script is impossible.
function ManualCredsForm({
  platform,
  token,
  onCancel,
  initialHostname = '',
  initialLabel = '',
  assetId = null,
}: {
  platform: 'windows' | 'linux' | 'digitalocean';
  token: string;
  onCancel: () => void;
  /** Pre-fill the hostname field. Used when the operator clicks
   *  "Connect" on an asset row — the asset's host_name is passed in
   *  via URL so they only enter username + password. */
  initialHostname?: string;
  /** Pre-fill the friendly label field (defaults to the asset's name
   *  when the wizard was opened from an asset's Compliance tab). */
  initialLabel?: string;
  /** Asset row to associate with the resulting connection. */
  assetId?: number | null;
}) {
  // Port is auto-selected based on platform (DEFAULT_PORTS lookup).
  // No longer exposed as a UI field — the operator should not have to
  // know that WinRM HTTPS is 5986 or SSH is 22. Custom ports for the
  // rare non-standard deployment are still supported via PUT on the
  // connection record after creation (/integrations/connections page).
  const port = DEFAULT_PORTS[platform];
  const userHint = platform === 'windows'
    ? 'Service account on the Windows server (e.g., ava_scanner)'
    : 'Linux user with read-only audit rights (e.g., ava_scanner)';
  const [hostname, setHostname] = useState(initialHostname);
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [label, setLabel] = useState(initialLabel);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState(false);
  // Sync prop -> state on prop change (same React useState-lazy-init issue
  // documented in SqlDbForm). Without these effects, prefill values that
  // arrive via useSearchParams() AFTER first render are silently dropped.
  useEffect(() => {
    if (initialLabel && !label) setLabel(initialLabel);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialLabel]);
  useEffect(() => {
    if (initialHostname && !hostname) setHostname(initialHostname);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialHostname]);

  const platformLabel = platform === 'windows' ? 'Windows Server' : platform === 'digitalocean' ? 'DigitalOcean Droplet' : 'Linux Server';
  const logo = platform === 'windows' ? '🪟' : platform === 'digitalocean' ? '🌊' : '🐧';

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      // The handshake endpoint signs with the tenant_token. We pass the
      // operator-provided host/user/password so the backend stores them
      // exactly as the IT team prepared.
      //
      // Trim every string before sending — pasting from a CSV / using Tab
      // to navigate fields can leave behind a trailing tab or whitespace
      // that Windows/Linux auth rejects as "credentials wrong". Backend
      // also strips defensively, but trimming here gives an immediate
      // signal to the operator (the form keeps the cleaned value too).
      const cleanHost = (hostname || '').trim();
      const cleanLabel = (label || '').trim();
      const cleanUser = (username || '').trim();
      const cleanPwd = (password || '').trim();
      const r = await apiClient.post('/connect-wizard/handshake', {
        tenant_token: token,
        hostname: cleanHost,
        display_label: cleanLabel || cleanHost,
        os_name: platformLabel,
        winrm_endpoint: platform === 'windows' ? `https://${cleanHost}:${port}/wsman` : null,
        ssh_endpoint: platform !== 'windows' ? `ssh://${cleanHost}:${port}` : null,
        service_account: cleanUser,
        agent_password: cleanPwd,
        // When the wizard was opened from an asset row's "Connect"
        // button, carry the asset_id so the backend can directly bind
        // the resulting connection to that asset row (instead of the
        // fallback host_name match, which breaks for IP-vs-FQDN typos).
        asset_id: assetId ?? undefined,
      });
      if (r.status >= 200 && r.status < 300) {
        setSuccess(true);
      }
    } catch (e: any) {
      // The wizard handshake returns a structured pre-flight error when
      // it can prove the credentials are bad. Render the hint so the
      // operator knows EXACTLY what to fix before retrying — no more
      // "saved as connected but every scan fails" surprise.
      const d = e?.response?.data?.detail;
      if (d && typeof d === 'object' && d.preflight_failed) {
        const code = d.code || 'unknown';
        const codeLabel: Record<string, string> = {
          auth_failed: 'Authentication rejected',
          network_unreachable: 'Cannot reach target host',
          ssl_error: 'TLS handshake failed',
          config_error: 'Configuration incomplete',
          unknown: 'Pre-flight error',
        };
        setError(
          `${codeLabel[code] || 'Pre-flight error'} — ${d.message}\n\nWhat to do: ${d.hint}`
        );
      } else if (typeof d === 'string') {
        setError(d);
      } else {
        setError(e?.message || 'Failed to register server');
      }
    } finally {
      setSubmitting(false);
    }
  }

  if (success) {
    return (
      <div className="bg-white rounded-xl shadow-md p-8 border-2 border-emerald-300 text-center">
        <div className="text-5xl mb-3">✅</div>
        <h2 className="text-2xl font-bold text-slate-900 mb-2">Connected!</h2>
        <p className="text-slate-600 mb-4">
          <strong className="text-slate-900">{hostname}</strong> is now ready to scan.
        </p>
        <button
          onClick={() => window.location.href = '/asset-discovery'}
          className="mt-3 px-5 py-2 bg-primary-600 text-[color:var(--color-on-base,#0a0a0a)] rounded-lg text-sm font-medium hover:bg-primary-700"
        >
          Go to dashboard →
        </button>
      </div>
    );
  }

  // Field input class shared across all rows for visual consistency.
  const inputCls =
    "block w-full rounded-md border border-slate-300 bg-white px-3 py-2.5 text-sm text-slate-900 " +
    "placeholder:text-slate-400 shadow-sm transition " +
    "focus:border-primary-600 focus:outline-none focus:ring-2 focus:ring-primary-100";

  return (
    <div className="bg-white rounded-xl shadow-lg border border-slate-200 overflow-hidden">
      {/* Header strip — platform icon + breadcrumb */}
      <div className="bg-slate-900 px-6 py-5 flex items-center gap-4 text-white">
        <div className="w-12 h-12 rounded-lg bg-white/10 flex items-center justify-center text-2xl">
          {logo}
        </div>
        <div className="flex-1">
          <div className="text-xs uppercase tracking-wide text-slate-300 mb-0.5">Connect Wizard · Step 2 of 2</div>
          <h2 className="text-lg font-semibold leading-tight">{platformLabel} — Manual Credentials</h2>
        </div>
        <div className="hidden sm:flex items-center gap-1.5 px-3 py-1 bg-emerald-500/20 text-emerald-300 rounded-full text-xs font-medium">
          <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse"></span>
          End-to-end encrypted
        </div>
      </div>

      {/* Body */}
      <div className="px-6 py-6">
        {assetId && initialHostname && (
          <div className="mb-4 flex items-center gap-2 rounded-lg border border-primary-200 bg-primary-50 px-3 py-2 text-xs text-primary-900">
            <span className="text-base">🔗</span>
            <div>
              <span className="font-semibold">Connecting to asset #{assetId}</span> ·
              {' '}hostname pre-filled from your IT Assets entry.
              {' '}Just enter the username + password and click Connect.
            </div>
          </div>
        )}
        <p className="text-sm text-slate-600 mb-5 leading-relaxed">
          Your IT team has already provisioned a read-only service account on the target host.
          Paste its connection details below — we&apos;ll run a live pre-flight check before saving anything,
          so you&apos;ll know immediately if something is wrong.
        </p>

        <form onSubmit={submit} className="space-y-6">
          {/* Section 1 — Connection details */}
          <fieldset>
            <legend className="text-xs font-semibold uppercase tracking-wider text-slate-500 mb-3 flex items-center gap-2">
              <span className="w-5 h-5 rounded bg-primary-100 text-primary-700 flex items-center justify-center text-[10px] font-bold">1</span>
              Connection details
            </legend>
            <div className="grid grid-cols-1 gap-4">
              <div>
                <label className="flex items-center justify-between mb-1.5">
                  <span className="text-sm font-medium text-slate-700">Friendly label</span>
                  <span className="text-xs text-slate-400">Shown in your asset list</span>
                </label>
                <input
                  type="text"
                  value={label}
                  onChange={(e) => setLabel(e.target.value)}
                  placeholder="Production Web Server · DC-01 · App-Tier-Node-3"
                  required
                  className={inputCls}
                />
              </div>

              <div>
                <div>
                  <label className="flex items-center justify-between mb-1.5">
                    <span className="text-sm font-medium text-slate-700">Hostname or IP address</span>
                    <span className="text-xs text-slate-400">FQDN preferred — we auto-probe the port</span>
                  </label>
                  <input
                    type="text"
                    value={hostname}
                    onChange={(e) => setHostname(e.target.value)}
                    placeholder={platform === 'windows' ? 'win-srv01.company.com   or   10.0.0.5' : 'host.company.com   or   203.0.113.42'}
                    required
                    className={inputCls + " font-mono"}
                  />
                </div>
              </div>
              {/* Port input intentionally removed — auto-selected via
                  DEFAULT_PORTS lookup. The "Advanced: custom port"
                  affordance moved to the post-creation edit page on
                  /integrations/connections (rare case, doesn't belong in
                  the first-onboard flow). */}
              <p className="text-xs text-slate-500 -mt-2 flex items-start gap-1.5">
                <svg className="w-3.5 h-3.5 mt-0.5 flex-shrink-0 text-slate-400" fill="currentColor" viewBox="0 0 20 20">
                  <path fillRule="evenodd" d="M18 10a8 8 0 11-16 0 8 8 0 0116 0zm-7-4a1 1 0 11-2 0 1 1 0 012 0zM9 9a1 1 0 000 2v3a1 1 0 001 1h1a1 1 0 100-2v-3a1 1 0 00-1-1H9z" clipRule="evenodd" />
                </svg>
                We auto-probe the standard {platform === 'windows' ? 'WinRM HTTPS (5986)' : 'SSH (22)'} port.
                Edit the connection later on the Integrations page if your server uses a custom port.
              </p>
            </div>
          </fieldset>

          {/* Section 2 — Authentication */}
          <fieldset>
            <legend className="text-xs font-semibold uppercase tracking-wider text-slate-500 mb-3 flex items-center gap-2">
              <span className="w-5 h-5 rounded bg-primary-100 text-primary-700 flex items-center justify-center text-[10px] font-bold">2</span>
              Authentication (read-only service account)
            </legend>
            <div className="grid grid-cols-1 gap-4">
              <div>
                <label className="flex items-center justify-between mb-1.5">
                  <span className="text-sm font-medium text-slate-700">Username</span>
                  <span className="text-xs text-slate-400">Service account name</span>
                </label>
                <input
                  type="text"
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  placeholder={platform === 'windows' ? 'ava_scanner' : 'audit_readonly'}
                  required
                  autoComplete="off"
                  spellCheck={false}
                  className={inputCls + " font-mono"}
                />
                <p className="mt-1.5 text-xs text-slate-500">{userHint}</p>
              </div>

              <div>
                <label className="flex items-center justify-between mb-1.5">
                  <span className="text-sm font-medium text-slate-700">Password</span>
                  <span className="text-xs text-emerald-700 flex items-center gap-1">
                    <svg className="w-3 h-3" fill="currentColor" viewBox="0 0 20 20">
                      <path fillRule="evenodd" d="M5 9V7a5 5 0 0110 0v2a2 2 0 012 2v5a2 2 0 01-2 2H5a2 2 0 01-2-2v-5a2 2 0 012-2zm8-2v2H7V7a3 3 0 016 0z" clipRule="evenodd" />
                    </svg>
                    Fernet-encrypted at rest
                  </span>
                </label>
                <input
                  type="password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="Paste the service-account password"
                  required
                  autoComplete="new-password"
                  className={inputCls + " font-mono tracking-wider"}
                />
                <p className="mt-1.5 text-xs text-slate-500">
                  Encrypted with your tenant&apos;s per-tenant key. Never logged, never echoed back, only used at scan time.
                </p>
              </div>
            </div>
          </fieldset>

          {/* Live pre-flight notice */}
          <div className="rounded-lg bg-slate-50 border border-slate-200 p-3 flex items-start gap-3">
            <svg className="w-5 h-5 text-slate-500 mt-0.5 flex-shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M9 12l2 2 4-4m5.618-4.016A11.955 11.955 0 0112 2.944a11.955 11.955 0 01-8.618 3.04A12.02 12.02 0 003 9c0 5.591 3.824 10.29 9 11.622 5.176-1.332 9-6.03 9-11.622 0-1.042-.133-2.052-.382-3.016z" />
            </svg>
            <div className="text-xs text-slate-600 leading-relaxed">
              <strong className="text-slate-900">Live pre-flight check.</strong> When you click <em>Connect server</em>, we open a real
              {' '}{platform === 'windows' ? 'WinRM' : 'SSH'} session and run a single read-only <code className="px-1 py-0.5 bg-slate-200 rounded text-[10px]">whoami</code> against the target.
              If it fails (wrong password, host unreachable, port blocked), we tell you exactly what — <strong>no broken connection is saved.</strong>
            </div>
          </div>

          {/* Inline error */}
          {error && (
            <div className="rounded-lg bg-rose-50 border border-rose-200 p-3 text-sm text-rose-700 whitespace-pre-line">{error}</div>
          )}

          {/* Action bar */}
          <div className="flex flex-col-reverse sm:flex-row gap-2 pt-2 border-t border-slate-100">
            <button
              type="button"
              onClick={onCancel}
              className="px-4 py-2.5 text-sm font-medium text-slate-700 rounded-md border border-slate-300 hover:bg-slate-50 transition"
            >
              ← Back to platform pick
            </button>
            <button
              type="submit"
              disabled={submitting}
              className="flex-1 px-4 py-2.5 text-sm font-semibold text-[color:var(--color-on-base,#0a0a0a)] bg-primary-600 rounded-md hover:bg-primary-700 disabled:opacity-50 disabled:cursor-not-allowed transition shadow-sm flex items-center justify-center gap-2"
            >
              {submitting ? (
                <>
                  <svg className="animate-spin h-4 w-4" viewBox="0 0 24 24" fill="none">
                    <circle cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="3" strokeOpacity="0.25" />
                    <path d="M22 12a10 10 0 00-10-10" stroke="currentColor" strokeWidth="3" strokeLinecap="round" />
                  </svg>
                  Running pre-flight…
                </>
              ) : (
                <>
                  Connect server
                  <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M14 5l7 7m0 0l-7 7m7-7H3" />
                  </svg>
                </>
              )}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

// ─── AWS credential form ─────────────────────────────────────────────────────

// AWS quick-connect form. The customer creates an IAM read-only programmatic
// user with ReadOnlyAccess policy, then paste the access key here. We POST
// directly to the handshake endpoint with those credentials.
function DoAccountForm({ token, onCancel }: { token: string; onCancel: () => void }) {
  const [label, setLabel] = useState('');
  const [apiToken, setApiToken] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      const cleanLabel = (label || '').trim();
      const cleanToken = (apiToken || '').trim();
      const r = await apiClient.post('/connect-wizard/handshake', {
        tenant_token: token,
        hostname: cleanLabel || 'digitalocean-account',
        os_name: 'DigitalOcean Account',
        // The token is carried in the same field the other cloud/host forms use;
        // the backend stores it as the read-only DigitalOcean API token.
        agent_password: cleanToken,
      });
      if (r.status >= 200 && r.status < 300) setSuccess(true);
    } catch (e: any) {
      const d = e?.response?.data?.detail;
      setError(typeof d === 'string' ? d : (d?.message || e?.message || 'Failed to connect DigitalOcean account'));
    } finally {
      setSubmitting(false);
    }
  }

  if (success) {
    return (
      <div className="bg-white rounded-xl shadow-md p-8 border-2 border-emerald-300 text-center">
        <div className="text-5xl mb-3">✅</div>
        <h2 className="text-2xl font-bold text-slate-900 mb-2">DigitalOcean Account Connected!</h2>
        <p className="text-slate-600 mb-4">CAIVA discovered your account resources (droplets, volumes, VPCs, databases, Kubernetes…). Open the asset to see them.</p>
        <button onClick={() => window.location.href = '/assets'}
          className="mt-3 px-5 py-2 bg-primary-600 text-white rounded-lg text-sm font-medium hover:bg-primary-700">
          Go to inventory →
        </button>
      </div>
    );
  }

  return (
    <form onSubmit={submit} className="bg-white rounded-xl shadow-md p-8 border border-slate-200 max-w-xl mx-auto">
      <div className="flex items-center gap-2 mb-1"><span className="text-2xl">🌊</span>
        <h2 className="text-lg font-bold text-slate-900">Connect DigitalOcean account</h2></div>
      <p className="text-sm text-slate-500 mb-5">A read-only DigitalOcean API token enumerates every resource in the account. Generate one at DigitalOcean → API → Tokens (read scope).</p>
      <label className="block text-xs font-medium text-slate-700 mb-1">Account label</label>
      <input value={label} onChange={(e) => setLabel(e.target.value)} placeholder="My DigitalOcean account"
        className="w-full mb-4 rounded-lg border border-slate-300 px-3 py-2 text-sm" />
      <label className="block text-xs font-medium text-slate-700 mb-1">API token (read-only)</label>
      <input type="password" value={apiToken} onChange={(e) => setApiToken(e.target.value)} placeholder="dop_v1_…" required
        className="w-full mb-4 rounded-lg border border-slate-300 px-3 py-2 text-sm font-mono" />
      {error && <div className="mb-4 rounded-lg bg-red-50 border border-red-200 px-3 py-2 text-sm text-red-700 whitespace-pre-line">{error}</div>}
      <div className="flex gap-2">
        <button type="submit" disabled={submitting || !apiToken.trim()}
          className="rounded-lg bg-primary-600 px-4 py-2 text-sm font-medium text-white hover:bg-primary-700 disabled:opacity-50">
          {submitting ? 'Connecting…' : 'Connect account'}
        </button>
        <button type="button" onClick={onCancel} className="rounded-lg border border-slate-300 px-4 py-2 text-sm text-slate-600">Cancel</button>
      </div>
    </form>
  );
}


// Google Cloud project: a service-account JSON key (pasted or picked from a file). The backend mints a token,
// reads the project and lists one Vertex AI page before saving; the key is stored encrypted and never shown again.
function GcpProjectForm({ token, onCancel }: { token: string; onCancel: () => void }) {
  const [label, setLabel] = useState('');
  const [projectId, setProjectId] = useState('');
  const [locations, setLocations] = useState('');
  const [keyJson, setKeyJson] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState(false);

  const keyInfo = useMemo(() => {
    try {
      const k = JSON.parse(keyJson);
      return k && k.type === 'service_account' ? { email: String(k.client_email || ''), project: String(k.project_id || '') } : null;
    } catch { return null; }
  }, [keyJson]);

  async function pickFile(e: React.ChangeEvent<HTMLInputElement>) {
    const f = e.target.files?.[0];
    if (f) setKeyJson(await f.text());
    e.target.value = '';
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      const project = projectId.trim() || keyInfo?.project || '';
      const r = await apiClient.post('/connect-wizard/handshake', {
        tenant_token: token,
        hostname: label.trim() || project || 'gcp-project',
        os_name: 'GCP Project',
        service_account: keyInfo?.email || undefined,
        gcp_service_account_json: keyJson,
        gcp_project_id: projectId.trim() || undefined,
        gcp_locations: locations.trim() || undefined,
      });
      if (r.status >= 200 && r.status < 300) { setSuccess(true); setKeyJson(''); }
    } catch (e: any) {
      const d = e?.response?.data?.detail;
      setError(typeof d === 'string' ? d : (d?.message || e?.message || 'Failed to connect the Google Cloud project'));
    } finally {
      setSubmitting(false);
    }
  }

  if (success) {
    return (
      <div className="bg-white rounded-xl shadow-md p-8 border-2 border-emerald-300 text-center">
        <div className="text-5xl mb-3">✅</div>
        <h2 className="text-2xl font-bold text-slate-900 mb-2">Google Cloud project connected!</h2>
        <p className="text-slate-600 mb-4">CAIVA read the project and its Vertex AI endpoints and models. Open the asset&apos;s AI tab to see them.</p>
        <button onClick={() => window.location.href = '/assets'}
          className="mt-3 px-5 py-2 bg-primary-600 text-white rounded-lg text-sm font-medium hover:bg-primary-700">
          Go to inventory →
        </button>
      </div>
    );
  }

  return (
    <form onSubmit={submit} className="bg-white rounded-xl shadow-md p-8 border border-slate-200 max-w-xl mx-auto">
      <div className="flex items-center gap-2 mb-1"><span className="text-2xl">🟨</span>
        <h2 className="text-lg font-bold text-slate-900">Connect Google Cloud project</h2></div>
      <p className="text-sm text-slate-500 mb-5">
        Create a service account with the read-only roles <span className="font-mono">Viewer</span> and{' '}
        <span className="font-mono">Vertex AI Viewer</span>, add a JSON key, and paste it here. The key is stored
        encrypted and is never shown again.
      </p>
      <label className="block text-xs font-medium text-slate-700 mb-1">Project label</label>
      <input value={label} onChange={(e) => setLabel(e.target.value)} placeholder="Production GCP"
        className="w-full mb-4 rounded-lg border border-slate-300 px-3 py-2 text-sm" />
      <label className="block text-xs font-medium text-slate-700 mb-1">Service-account key (JSON)</label>
      <textarea value={keyJson} onChange={(e) => setKeyJson(e.target.value)} required rows={6} spellCheck={false}
        autoComplete="off" placeholder='{"type": "service_account", "project_id": "…", "private_key": "…", "client_email": "…"}'
        className="w-full rounded-lg border border-slate-300 px-3 py-2 text-xs font-mono" />
      <div className="flex items-center justify-between mt-1 mb-4 text-xs">
        <label className="text-primary-600 hover:underline cursor-pointer">
          Choose key file…
          <input type="file" accept="application/json,.json" onChange={pickFile} className="sr-only" />
        </label>
        <span className={keyJson && !keyInfo ? 'text-red-600' : 'text-slate-500'}>
          {!keyJson ? '' : keyInfo ? `Service account ${keyInfo.email}` : 'Not a service-account JSON key'}
        </span>
      </div>
      <label className="block text-xs font-medium text-slate-700 mb-1">Project id (optional)</label>
      <input value={projectId} onChange={(e) => setProjectId(e.target.value)} placeholder={keyInfo?.project || 'from the key file'}
        className="w-full mb-4 rounded-lg border border-slate-300 px-3 py-2 text-sm font-mono" />
      <label className="block text-xs font-medium text-slate-700 mb-1">Vertex AI locations (optional, comma-separated, up to 10)</label>
      <input value={locations} onChange={(e) => setLocations(e.target.value)} placeholder="us-central1, europe-west4 (default: the 10 main regions)"
        className="w-full mb-4 rounded-lg border border-slate-300 px-3 py-2 text-sm font-mono" />
      {error && <div className="mb-4 rounded-lg bg-red-50 border border-red-200 px-3 py-2 text-sm text-red-700 whitespace-pre-line break-words">{error}</div>}
      <div className="flex gap-2">
        <button type="submit" disabled={submitting || !keyInfo}
          className="rounded-lg bg-primary-600 px-4 py-2 text-sm font-medium text-white hover:bg-primary-700 disabled:opacity-50">
          {submitting ? 'Connecting…' : 'Connect project'}
        </button>
        <button type="button" onClick={onCancel} className="rounded-lg border border-slate-300 px-4 py-2 text-sm text-slate-600">Cancel</button>
      </div>
    </form>
  );
}


// Azure subscription: a service principal (tenant id + client id + client secret) and the subscription it reads.
// The backend gets an Entra ID token, lists one resource-group page and one Azure AI account page before saving;
// the secret is stored encrypted and never shown again. One subscription per connection (connect again for more).
function AzureSubscriptionForm({ token, onCancel }: { token: string; onCancel: () => void }) {
  const [label, setLabel] = useState('');
  const [tenantId, setTenantId] = useState('');
  const [clientId, setClientId] = useState('');
  const [secret, setSecret] = useState('');
  const [subscriptionId, setSubscriptionId] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState(false);
  const ready = !!(tenantId.trim() && clientId.trim() && secret && subscriptionId.trim());

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      const r = await apiClient.post('/connect-wizard/handshake', {
        tenant_token: token,
        hostname: label.trim() || subscriptionId.trim(),
        os_name: 'Azure Subscription',
        service_account: clientId.trim(),
        azure_tenant_id: tenantId.trim(),
        azure_client_id: clientId.trim(),
        azure_client_secret: secret,
        azure_subscription_id: subscriptionId.trim(),
      });
      if (r.status >= 200 && r.status < 300) { setSuccess(true); setSecret(''); }
    } catch (e: any) {
      const d = e?.response?.data?.detail;
      setError(typeof d === 'string' ? d : (d?.message || e?.message || 'Failed to connect the Azure subscription'));
    } finally {
      setSubmitting(false);
    }
  }

  if (success) {
    return (
      <div className="bg-white rounded-xl shadow-md p-8 border-2 border-emerald-300 text-center">
        <div className="text-5xl mb-3">✅</div>
        <h2 className="text-2xl font-bold text-slate-900 mb-2">Azure subscription connected!</h2>
        <p className="text-slate-600 mb-4">CAIVA read the subscription&apos;s resources and its Azure OpenAI / AI Services accounts. Open the asset&apos;s AI tab to see them.</p>
        <button onClick={() => window.location.href = '/assets'}
          className="mt-3 px-5 py-2 bg-primary-600 text-white rounded-lg text-sm font-medium hover:bg-primary-700">
          Go to inventory →
        </button>
      </div>
    );
  }

  const field = 'w-full mb-4 rounded-lg border border-slate-300 px-3 py-2 text-sm';
  return (
    <form onSubmit={submit} className="bg-white rounded-xl shadow-md p-8 border border-slate-200 max-w-xl mx-auto">
      <div className="flex items-center gap-2 mb-1"><span className="text-2xl">🟦</span>
        <h2 className="text-lg font-bold text-slate-900">Connect Azure subscription</h2></div>
      <p className="text-sm text-slate-500 mb-5">
        Register an app in Entra ID, add a client secret, and give it the read-only <span className="font-mono">Reader</span> role
        on the subscription (<span className="font-mono">Cognitive Services User</span> also works for the AI accounts). To list
        Azure OpenAI assistants, also grant <span className="font-mono">Cognitive Services OpenAI User</span> on each OpenAI
        account. The secret is stored encrypted and is never shown again.
      </p>
      <label className="block text-xs font-medium text-slate-700 mb-1">Subscription label</label>
      <input value={label} onChange={(e) => setLabel(e.target.value)} placeholder="Production Azure" className={field} />
      <label className="block text-xs font-medium text-slate-700 mb-1">Directory (tenant) id</label>
      <input value={tenantId} onChange={(e) => setTenantId(e.target.value)} required autoComplete="off" spellCheck={false}
        placeholder="00000000-0000-0000-0000-000000000000" className={`${field} font-mono`} />
      <label className="block text-xs font-medium text-slate-700 mb-1">Application (client) id</label>
      <input value={clientId} onChange={(e) => setClientId(e.target.value)} required autoComplete="off" spellCheck={false}
        placeholder="00000000-0000-0000-0000-000000000000" className={`${field} font-mono`} />
      <label className="block text-xs font-medium text-slate-700 mb-1">Client secret (value)</label>
      <input type="password" value={secret} onChange={(e) => setSecret(e.target.value)} required autoComplete="new-password"
        className={`${field} font-mono`} />
      <label className="block text-xs font-medium text-slate-700 mb-1">Subscription id</label>
      <input value={subscriptionId} onChange={(e) => setSubscriptionId(e.target.value)} required autoComplete="off" spellCheck={false}
        placeholder="00000000-0000-0000-0000-000000000000" className={`${field} font-mono`} />
      {error && <div className="mb-4 rounded-lg bg-red-50 border border-red-200 px-3 py-2 text-sm text-red-700 whitespace-pre-line break-words">{error}</div>}
      <div className="flex gap-2">
        <button type="submit" disabled={submitting || !ready}
          className="rounded-lg bg-primary-600 px-4 py-2 text-sm font-medium text-white hover:bg-primary-700 disabled:opacity-50">
          {submitting ? 'Connecting…' : 'Connect subscription'}
        </button>
        <button type="button" onClick={onCancel} className="rounded-lg border border-slate-300 px-4 py-2 text-sm text-slate-600">Cancel</button>
      </div>
    </form>
  );
}


// SNMP device (no login) — a read-only SNMPv2c community string. Host + community
// go through the same handshake; the backend stores the community as the connection
// secret (integration_type snmp_v2c) and validates it with a live SNMP GET.
function SnmpForm({ token, onCancel, initialHostname = '', initialLabel = '', assetId = null }: { token: string; onCancel: () => void; initialHostname?: string; initialLabel?: string; assetId?: number | null }) {
  const [label, setLabel] = useState(initialLabel);
  const [hostname, setHostname] = useState(initialHostname);
  const [port, setPort] = useState<number>(161);
  const [community, setCommunity] = useState('public');
  const [version, setVersion] = useState<'v2c' | 'v3'>('v2c');
  const [v3User, setV3User] = useState('');
  const [authProto, setAuthProto] = useState<'MD5' | 'SHA' | 'SHA256'>('SHA');
  const [authPass, setAuthPass] = useState('');
  const [privProto, setPrivProto] = useState<'AES' | 'none'>('AES');
  const [privPass, setPrivPass] = useState('');
  const [context, setContext] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState(false);
  useEffect(() => { if (initialHostname && !hostname) setHostname(initialHostname); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [initialHostname]);
  useEffect(() => { if (initialLabel && !label) setLabel(initialLabel); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [initialLabel]);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      const cleanHost = (hostname || '').trim();
      const cleanLabel = (label || '').trim();
      const cleanComm = (community || '').trim() || 'public';
      const r = await apiClient.post('/connect-wizard/handshake', {
        tenant_token: token,
        hostname: cleanHost,
        display_label: cleanLabel || cleanHost,
        os_name: 'SNMP device',
        agent_password: version === 'v2c' ? cleanComm : undefined,   // v2c community rides in the secret field
        db_port: port,               // handshake reads db_port for the SNMP UDP port
        asset_id: assetId ?? undefined,
        ...(version === 'v3' ? {
          snmp_version: 'v3',
          snmp_user: v3User.trim(),
          snmp_auth_proto: authProto,
          snmp_auth_pass: authPass,
          snmp_priv_proto: privProto,
          snmp_priv_pass: privProto === 'none' ? undefined : privPass,
          snmp_context: context.trim() || undefined,
        } : {}),
      });
      if (r.status >= 200 && r.status < 300) setSuccess(true);
    } catch (e: any) {
      const d = e?.response?.data?.detail;
      if (d && typeof d === 'object' && d.preflight_failed) setError(`${d.message}\n\nWhat to do: ${d.hint}`);
      else setError(typeof d === 'string' ? d : (d?.message || e?.message || 'Failed to connect SNMP device'));
    } finally {
      setSubmitting(false);
    }
  }

  if (success) {
    return (
      <div className="bg-white rounded-xl shadow-md p-8 border-2 border-emerald-300 text-center">
        <div className="text-5xl mb-3">✅</div>
        <h2 className="text-2xl font-bold text-slate-900 mb-2">SNMP device connected!</h2>
        <p className="text-slate-600 mb-4"><strong className="text-slate-900">{hostname}</strong> answered SNMP{version} and is now in inventory.</p>
        <button onClick={() => window.location.href = '/assets'} className="mt-3 px-5 py-2 bg-primary-600 text-white rounded-lg text-sm font-medium hover:bg-primary-700">Go to inventory →</button>
      </div>
    );
  }

  return (
    <form onSubmit={submit} className="bg-white rounded-xl shadow-md p-8 border border-slate-200 max-w-xl mx-auto">
      <div className="flex items-center gap-2 mb-1"><span className="text-2xl">📶</span>
        <h2 className="text-lg font-bold text-slate-900">Connect SNMP device</h2></div>
      <p className="text-sm text-slate-500 mb-5">Read-only SNMP over UDP 161 — routers, switches, firewalls, printers, UPS, NAS. Enter the device IP/host and its read community string (v2c) or SNMPv3 user.</p>
      <label className="block text-xs font-medium text-slate-700 mb-1">Friendly label</label>
      <input value={label} onChange={(e) => setLabel(e.target.value)} placeholder="core-switch-01"
        className="w-full mb-4 rounded-lg border border-slate-300 px-3 py-2 text-sm" />
      <div className="grid grid-cols-3 gap-3 mb-4">
        <div className="col-span-2">
          <label className="block text-xs font-medium text-slate-700 mb-1">Host or IP</label>
          <input value={hostname} onChange={(e) => setHostname(e.target.value)} placeholder="192.168.1.1" required
            className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm font-mono" />
        </div>
        <div>
          <label className="block text-xs font-medium text-slate-700 mb-1">Port</label>
          <input type="number" min={1} max={65535} value={port} onChange={(e) => setPort(Math.max(1, Math.min(65535, Number(e.target.value) || 161)))}
            className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm font-mono" />
        </div>
      </div>
      <label className="block text-xs font-medium text-slate-700 mb-1">SNMP version</label>
      <div role="radiogroup" aria-label="SNMP version" className="inline-flex mb-4 rounded-lg border border-slate-300 overflow-hidden">
        {(['v2c', 'v3'] as const).map((v) => (
          <button key={v} type="button" role="radio" aria-checked={version === v} onClick={() => setVersion(v)}
            className={`px-4 py-1.5 text-sm ${version === v ? 'bg-primary-600 text-white' : 'bg-white text-slate-600 hover:bg-slate-50'}`}>
            {v === 'v2c' ? 'v2c (community)' : 'v3 (user + auth)'}
          </button>
        ))}
      </div>
      {version === 'v2c' ? (
        <>
          <label className="block text-xs font-medium text-slate-700 mb-1">Community string (read-only)</label>
          <input type="password" value={community} onChange={(e) => setCommunity(e.target.value)} placeholder="public" required
            className="w-full mb-4 rounded-lg border border-slate-300 px-3 py-2 text-sm font-mono" />
        </>
      ) : (
        <>
          <label className="block text-xs font-medium text-slate-700 mb-1">SNMPv3 user</label>
          <input value={v3User} onChange={(e) => setV3User(e.target.value)} placeholder="caiva-ro" required autoComplete="off"
            className="w-full mb-4 rounded-lg border border-slate-300 px-3 py-2 text-sm font-mono" />
          <div className="grid grid-cols-3 gap-3 mb-4">
            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">Auth protocol</label>
              <select value={authProto} onChange={(e) => setAuthProto(e.target.value as 'MD5' | 'SHA' | 'SHA256')}
                className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm">
                <option value="SHA">SHA-1</option>
                <option value="SHA256">SHA-256</option>
                <option value="MD5">MD5</option>
              </select>
            </div>
            <div className="col-span-2">
              <label className="block text-xs font-medium text-slate-700 mb-1">Auth password (min 8 characters)</label>
              <input type="password" value={authPass} onChange={(e) => setAuthPass(e.target.value)} required minLength={8} autoComplete="new-password"
                className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm font-mono" />
            </div>
          </div>
          <div className="grid grid-cols-3 gap-3 mb-4">
            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">Privacy protocol</label>
              <select value={privProto} onChange={(e) => setPrivProto(e.target.value as 'AES' | 'none')}
                className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm">
                <option value="AES">AES-128</option>
                <option value="none">None (authNoPriv)</option>
              </select>
            </div>
            <div className="col-span-2">
              <label className="block text-xs font-medium text-slate-700 mb-1">Privacy password (min 8 characters)</label>
              <input type="password" value={privPass} onChange={(e) => setPrivPass(e.target.value)} disabled={privProto === 'none'}
                required={privProto !== 'none'} minLength={8} autoComplete="new-password"
                className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm font-mono disabled:bg-slate-100" />
            </div>
          </div>
          <label className="block text-xs font-medium text-slate-700 mb-1">Context name (optional)</label>
          <input value={context} onChange={(e) => setContext(e.target.value)} placeholder="usually empty"
            className="w-full mb-4 rounded-lg border border-slate-300 px-3 py-2 text-sm font-mono" />
        </>
      )}
      {error && <div className="mb-4 rounded-lg bg-red-50 border border-red-200 px-3 py-2 text-sm text-red-700 whitespace-pre-line">{error}</div>}
      <div className="flex gap-2">
        <button type="submit" disabled={submitting || !hostname.trim()}
          className="rounded-lg bg-primary-600 px-4 py-2 text-sm font-medium text-white hover:bg-primary-700 disabled:opacity-50">
          {submitting ? 'Connecting…' : 'Connect device'}
        </button>
        <button type="button" onClick={onCancel} className="rounded-lg border border-slate-300 px-4 py-2 text-sm text-slate-600">Cancel</button>
      </div>
    </form>
  );
}


function AwsForm({ token, onCancel }: { token: string; onCancel: () => void }) {
  const [accountName, setAccountName] = useState('');
  const [region, setRegion] = useState('us-east-1');
  const [accessKey, setAccessKey] = useState('');
  const [secretKey, setSecretKey] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      // Trim every input — IAM access keys pasted from the AWS console
      // sometimes carry a trailing newline (single-line input that wraps
      // in the browser), and the backend pre-flight rejects them as
      // "auth_failed" with no clue what's wrong. Trim defensively.
      const cleanName = (accountName || '').trim();
      const cleanRegion = (region || '').trim() || 'us-east-1';
      const cleanAccessKey = (accessKey || '').trim();
      const cleanSecretKey = (secretKey || '').trim();
      const r = await apiClient.post('/connect-wizard/handshake', {
        tenant_token: token,
        hostname: cleanName || `aws-${cleanRegion}`,
        os_name: `AWS Account · ${cleanRegion}`,
        service_account: cleanAccessKey,
        agent_password: cleanSecretKey,
      });
      if (r.status >= 200 && r.status < 300) {
        setSuccess(true);
      }
    } catch (e: any) {
      // Same structured pre-flight error format as the WinRM/SSH form —
      // surface the hint so the operator knows exactly what to fix.
      const d = e?.response?.data?.detail;
      if (d && typeof d === 'object' && d.preflight_failed) {
        const code = d.code || 'unknown';
        const codeLabel: Record<string, string> = {
          auth_failed: 'AWS rejected credentials',
          network_unreachable: 'Cannot reach AWS STS',
          config_error: 'Configuration incomplete',
          unknown: 'Pre-flight error',
        };
        setError(`${codeLabel[code] || 'Pre-flight error'} — ${d.message}\n\nWhat to do: ${d.hint}`);
      } else if (typeof d === 'string') {
        setError(d);
      } else {
        setError(e?.message || 'Failed to register AWS account');
      }
    } finally {
      setSubmitting(false);
    }
  }

  if (success) {
    return (
      <div className="bg-white rounded-xl shadow-md p-8 border-2 border-emerald-300 text-center">
        <div className="text-5xl mb-3">✅</div>
        <h2 className="text-2xl font-bold text-slate-900 mb-2">AWS Account Connected!</h2>
        <p className="text-slate-600 mb-4">CAIVA can now run read-only CIS AWS Foundations scans against this account.</p>
        <div className="text-xs text-slate-400">Reloading…</div>
        <button
          onClick={() => window.location.href = '/asset-discovery'}
          className="mt-5 px-5 py-2 bg-primary-600 text-[color:var(--color-on-base,#0a0a0a)] rounded-lg text-sm font-medium hover:bg-primary-700"
        >
          Go to dashboard →
        </button>
      </div>
    );
  }

  return (
    <div className="bg-white rounded-xl shadow-md p-6 border border-slate-200">
      <div className="flex items-center gap-3 mb-4">
        <span className="text-3xl">☁️</span>
        <div>
          <h2 className="font-semibold text-slate-900">Connect AWS Account</h2>
          <p className="text-xs text-slate-600">
            Paste an IAM <strong>ReadOnlyAccess</strong> key. CAIVA never modifies your AWS — only reads config for scanning.
          </p>
        </div>
      </div>

      <details className="mb-4 text-xs text-slate-600 bg-primary-50 rounded-lg p-3 border border-primary-200">
        <summary className="cursor-pointer font-medium text-primary-900">
          How to create a read-only IAM key (2 minutes)
        </summary>
        <ol className="list-decimal ml-5 mt-2 space-y-1">
          <li>Sign in to AWS Console → IAM → Users → <strong>Create user</strong></li>
          <li>Username: <code className="bg-white px-1 rounded">ava-scanner</code></li>
          <li>Attach policies directly: <code className="bg-white px-1 rounded">ReadOnlyAccess</code> + <code className="bg-white px-1 rounded">SecurityAudit</code></li>
          <li>After creation → Security credentials → <strong>Create access key</strong> → Use case: "Application running outside AWS"</li>
          <li>Copy the Access Key ID and Secret Access Key, paste below</li>
        </ol>
      </details>

      <form onSubmit={submit} className="space-y-3">
        <div>
          <label className="block text-xs font-medium text-slate-700 mb-1">Account label</label>
          <input
            type="text"
            value={accountName}
            onChange={(e) => setAccountName(e.target.value)}
            placeholder="Production AWS"
            required
            className="block w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-primary-500 focus:ring-1 focus:ring-primary-500"
          />
        </div>
        <div>
          <label className="block text-xs font-medium text-slate-700 mb-1">Region</label>
          <select
            value={region}
            onChange={(e) => setRegion(e.target.value)}
            className="block w-full rounded-lg border border-slate-300 px-3 py-2 text-sm bg-white focus:border-primary-500 focus:ring-1 focus:ring-primary-500"
          >
            {['us-east-1','us-east-2','us-west-1','us-west-2','eu-west-1','eu-central-1','ap-south-1','ap-southeast-1','ap-northeast-1','me-south-1','me-central-1'].map((r) => (
              <option key={r} value={r}>{r}</option>
            ))}
          </select>
        </div>
        <div>
          <label className="block text-xs font-medium text-slate-700 mb-1">Access Key ID</label>
          <input
            type="text"
            value={accessKey}
            onChange={(e) => setAccessKey(e.target.value)}
            placeholder="AKIAIOSFODNN7EXAMPLE"
            required
            className="block w-full rounded-lg border border-slate-300 px-3 py-2 text-sm font-mono focus:border-primary-500 focus:ring-1 focus:ring-primary-500"
          />
        </div>
        <div>
          <label className="block text-xs font-medium text-slate-700 mb-1">Secret Access Key</label>
          <input
            type="password"
            value={secretKey}
            onChange={(e) => setSecretKey(e.target.value)}
            placeholder="••••••••••••••••••••••••••••••••••••••••"
            required
            className="block w-full rounded-lg border border-slate-300 px-3 py-2 text-sm font-mono focus:border-primary-500 focus:ring-1 focus:ring-primary-500"
          />
          <p className="mt-1 text-[10px] text-slate-500">
            Encrypted at rest with your tenant's per-tenant key. Never logged or echoed back.
          </p>
        </div>

        {error && (
          <div className="rounded-lg bg-rose-50 border border-rose-200 p-2 text-xs text-rose-700">{error}</div>
        )}

        <div className="flex gap-2 pt-2">
          <button
            type="button"
            onClick={onCancel}
            className="px-4 py-2 text-sm text-slate-700 rounded-lg border border-slate-300 hover:bg-slate-50"
          >
            ← Back
          </button>
          <button
            type="submit"
            disabled={submitting}
            className="flex-1 px-4 py-2 text-sm font-medium text-[color:var(--color-on-base,#0a0a0a)] bg-primary-600 rounded-lg hover:bg-primary-700 disabled:opacity-50"
          >
            {submitting ? 'Registering…' : 'Connect AWS Account'}
          </button>
        </div>
      </form>
    </div>
  );
}


// ─── BulkCredsForm ─────────────────────────────────────────────────────
// Operator selected N assets on /assets and clicked "Connect N selected".
// They enter shared credentials ONCE; we iterate handshake per asset and
// show live progress. Failures don't abort the batch — each asset gets
// its own success/error row so the operator can fix problem hosts after.
function BulkCredsForm({
  platform,
  token,
  assetIds,
  onCancel,
}: {
  platform: 'windows' | 'linux' | 'digitalocean';
  token: string;
  assetIds: number[];
  onCancel: () => void;
}) {
  const port = DEFAULT_PORTS[platform];
  const platformLabel = platform === 'windows' ? 'Windows Server' : platform === 'digitalocean' ? 'DigitalOcean Droplet' : 'Linux Server';

  type AssetRow = { id: number; name: string; host_name: string | null };
  const [assets, setAssets] = useState<AssetRow[]>([]);
  const [loadingAssets, setLoadingAssets] = useState(true);
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [running, setRunning] = useState(false);
  // Per-asset result: { id → 'pending'|'running'|'ok'|'error', error: msg }
  const [results, setResults] = useState<Record<number, { status: 'pending' | 'running' | 'ok' | 'error'; message?: string }>>(
    {}
  );

  // Fetch the asset rows so we can show name + host_name in the queue
  // and POST the right hostname per handshake.
  useEffect(() => {
    let aborted = false;
    (async () => {
      try {
        const r = await apiClient.get('/assets', { params: { limit: 5000 } });
        const list = (r.data?.assets ?? r.data ?? []) as Array<{ id: number; name: string; host_name: string | null }>;
        if (aborted) return;
        const picked = list.filter((a) => assetIds.includes(a.id));
        setAssets(picked);
        // Seed pending status for all selected
        const seed: Record<number, { status: 'pending' }> = {};
        picked.forEach((a) => { seed[a.id] = { status: 'pending' }; });
        setResults(seed);
      } finally {
        if (!aborted) setLoadingAssets(false);
      }
    })();
    return () => { aborted = true; };
  }, [assetIds]);

  async function runBulk(e: React.FormEvent) {
    e.preventDefault();
    if (!username || !password) return;
    setRunning(true);
    const cleanUser = username.trim();
    const cleanPwd = password.trim();
    for (const asset of assets) {
      if (!asset.host_name) {
        setResults((prev) => ({ ...prev, [asset.id]: { status: 'error', message: 'No host_name on this asset.' } }));
        continue;
      }
      setResults((prev) => ({ ...prev, [asset.id]: { status: 'running' } }));
      try {
        const cleanHost = asset.host_name.trim();
        await apiClient.post('/connect-wizard/handshake', {
          tenant_token: token,
          hostname: cleanHost,
          display_label: asset.name || cleanHost,
          os_name: platformLabel,
          winrm_endpoint: platform === 'windows' ? `https://${cleanHost}:${port}/wsman` : null,
          ssh_endpoint: platform !== 'windows' ? `ssh://${cleanHost}:${port}` : null,
          service_account: cleanUser,
          agent_password: cleanPwd,
          asset_id: asset.id,
        });
        setResults((prev) => ({ ...prev, [asset.id]: { status: 'ok' } }));
      } catch (e: any) {
        const d = e?.response?.data?.detail;
        const msg = (d && typeof d === 'object' ? d.message || d.hint : d) || e?.message || 'Handshake failed';
        setResults((prev) => ({ ...prev, [asset.id]: { status: 'error', message: String(msg) } }));
      }
    }
    setRunning(false);
  }

  const okCount = Object.values(results).filter((r) => r.status === 'ok').length;
  const errCount = Object.values(results).filter((r) => r.status === 'error').length;
  const doneCount = okCount + errCount;
  const total = assets.length;

  return (
    <div className="bg-white rounded-xl shadow-md border border-slate-200 max-w-3xl mx-auto">
      <div className="border-b border-slate-200 px-6 py-4">
        <h2 className="text-lg font-semibold text-slate-900">
          Bulk connect · {total} {platformLabel.toLowerCase()}{total === 1 ? '' : 's'}
        </h2>
        <p className="mt-1 text-xs text-slate-500">
          Same credentials applied to every selected asset. We POST handshake one host at a time and show pass / fail below.
        </p>
      </div>

      <div className="px-6 py-6">
        <form onSubmit={runBulk} className="space-y-4 mb-5">
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">Username (shared)</label>
              <input
                type="text"
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                placeholder={platform === 'windows' ? 'ava_scanner' : 'audit_readonly'}
                disabled={running}
                required
                className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm font-mono disabled:bg-slate-50"
              />
            </div>
            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">Password (shared)</label>
              <input
                type="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="••••••••••••"
                disabled={running}
                required
                className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm font-mono disabled:bg-slate-50"
              />
            </div>
          </div>
          <div className="flex items-center justify-between gap-3">
            <button
              type="button"
              onClick={onCancel}
              disabled={running}
              className="text-sm text-slate-600 hover:text-slate-900 disabled:opacity-50"
            >
              ← Cancel
            </button>
            <button
              type="submit"
              disabled={running || loadingAssets || !username || !password}
              className="rounded-md bg-primary-600 px-4 py-2 text-sm font-semibold text-[color:var(--color-on-base,#0a0a0a)] hover:bg-primary-700 disabled:opacity-50"
            >
              {running
                ? `Running… ${doneCount} of ${total}`
                : doneCount === total && total > 0
                ? 'Done — review below'
                : `Connect all ${total}`}
            </button>
          </div>
        </form>

        {/* Queue with live status */}
        {loadingAssets ? (
          <div className="text-sm text-slate-500">Loading selected assets…</div>
        ) : (
          <div className="space-y-1.5 max-h-96 overflow-y-auto rounded-md border border-slate-200 p-2 bg-slate-50">
            {assets.map((a) => {
              const r = results[a.id] || { status: 'pending' };
              const tone =
                r.status === 'ok' ? 'border-emerald-200 bg-emerald-50 text-emerald-800' :
                r.status === 'error' ? 'border-rose-200 bg-rose-50 text-rose-800' :
                r.status === 'running' ? 'border-primary-200 bg-primary-50 text-primary-800' :
                'border-slate-200 bg-white text-slate-700';
              return (
                <div key={a.id} className={`rounded-md border px-3 py-1.5 text-xs ${tone}`}>
                  <div className="flex items-center justify-between gap-2">
                    <div className="min-w-0 flex-1">
                      <div className="font-medium truncate">{a.name}</div>
                      <div className="font-mono text-[10px] opacity-70 truncate">
                        {a.host_name || '(no host_name)'}
                      </div>
                    </div>
                    <div className="text-[11px] font-semibold whitespace-nowrap">
                      {r.status === 'pending' ? '…' :
                       r.status === 'running' ? '↻ running' :
                       r.status === 'ok' ? '✓ connected' :
                       '✗ failed'}
                    </div>
                  </div>
                  {r.status === 'error' && r.message && (
                    <div className="mt-1 text-[11px] italic opacity-80 break-words">{r.message}</div>
                  )}
                </div>
              );
            })}
          </div>
        )}

        {doneCount === total && total > 0 && (
          <div className="mt-4 rounded-md border border-slate-200 bg-slate-50 p-3 text-xs text-slate-700">
            <strong>Done.</strong>{' '}
            {okCount} connected,{' '}
            {errCount > 0 ? <span className="text-rose-700">{errCount} failed</span> : <span>0 failed</span>}.
            {errCount > 0 && ' Hover the ✗ rows for the per-asset error — fix on the target host then click Connect on each failed row individually from /assets.'}
          </div>
        )}
      </div>
    </div>
  );
}

// Kubernetes: the scan lane authenticates with a KUBECONFIG saved as a discovery login (kind k8s, scoped to
// the cluster's API address) — the same store every other scan credential uses. Saving it also registers the
// cluster as a Kubernetes asset so the scan launcher routes it to the Kubernetes lane (ava-k8s-scan tools).
function K8sKubeconfigForm({ onCancel, initialHostname = '', initialLabel = '' }: { onCancel: () => void; initialHostname?: string; initialLabel?: string }) {
  const [label, setLabel] = useState(initialLabel);
  const [server, setServer] = useState(initialHostname);
  const [kubeconfig, setKubeconfig] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const host = server.trim().replace(/^https?:\/\//, '').replace(/[:/].*$/, '');
  const isIp = /^\d{1,3}(\.\d{1,3}){3}$/.test(host);
  const valid = label.trim() && host && /apiVersion:|clusters:/.test(kubeconfig);

  const save = async () => {
    if (!valid || busy) return;
    setBusy(true); setErr(null);
    try {
      await apiClient.post('/discovery/credentials', {
        name: label.trim(), kind: 'k8s', secret: kubeconfig,
        applies_to_cidrs: isIp ? [`${host}/32`] : null,
      });
      await apiClient.post('/assets', {
        name: label.trim(), asset_type: 'infrastructure', os_family: 'kubernetes',
        ...(isIp ? { ip_address: host } : { host_name: host }),
        description: `Kubernetes cluster API (${server.trim()})`,
      });
      setDone(`${label.trim()} saved — scan it from Vulnerabilities → Scan (Container / K8s lane).`);
    } catch (e: any) {
      setErr(e?.response?.data?.detail ? String(e.response.data.detail) : 'Could not save the cluster connection.');
    } finally {
      setBusy(false);
    }
  };

  const box = 'w-full border border-slate-300 rounded-lg px-3 py-2 text-sm';
  if (done) {
    return (
      <div className="bg-white rounded-xl shadow-md p-8 border border-green-200 max-w-3xl mx-auto text-center">
        <div className="text-4xl mb-2">✅</div>
        <p className="text-sm text-slate-700">{done}</p>
        <button onClick={onCancel} className="mt-4 text-sm text-primary-600 hover:underline">← Add another connection</button>
      </div>
    );
  }
  return (
    <div className="bg-white rounded-xl shadow-md p-8 border border-slate-200 max-w-3xl mx-auto space-y-4">
      <div>
        <h2 className="text-lg font-bold text-slate-900">☸️ Kubernetes cluster — kubeconfig</h2>
        <p className="text-sm text-slate-600 mt-1">
          Paste a kubeconfig for a <b>read-only</b> service account (view + get secrets/RBAC). It is encrypted on save,
          used only by the Kubernetes scan tools (kubescape, kubeaudit, trivy k8s, kubectl checks) and never shown again.
        </p>
      </div>
      <label className="block text-sm font-medium text-slate-700">Friendly label
        <input className={box} value={label} onChange={(e) => setLabel(e.target.value)} placeholder="Prod cluster · core-banking" />
      </label>
      <label className="block text-sm font-medium text-slate-700">API server address (IP or hostname)
        <input className={box} value={server} onChange={(e) => setServer(e.target.value)} placeholder="10.20.0.50 or k8s-api.bank.local" />
      </label>
      <label className="block text-sm font-medium text-slate-700">Kubeconfig (YAML)
        <textarea className={`${box} font-mono h-48`} value={kubeconfig} onChange={(e) => setKubeconfig(e.target.value)}
          placeholder={'apiVersion: v1\nclusters:\n- cluster:\n    server: https://…:6443'} autoComplete="off" spellCheck={false} />
      </label>
      {kubeconfig && !/apiVersion:|clusters:/.test(kubeconfig) && (
        <p className="text-xs text-amber-700">This doesn't look like a kubeconfig (no apiVersion / clusters section).</p>
      )}
      {err && <p className="text-sm text-red-700">{err}</p>}
      <div className="flex items-center justify-between">
        <button onClick={onCancel} className="text-sm text-slate-600 hover:underline">← Pick a different platform</button>
        <button onClick={save} disabled={!valid || busy}
          className="px-4 py-2 rounded-lg bg-primary-600 text-white text-sm font-medium disabled:opacity-50">
          {busy ? 'Saving…' : 'Save cluster'}
        </button>
      </div>
    </div>
  );
}
