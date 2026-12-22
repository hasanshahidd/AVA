'use client';

import React, { useMemo, useState, useEffect } from 'react';
import Link from 'next/link';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Plug, Plus, RefreshCw, CheckCircle, AlertCircle, Loader2, X, ExternalLink,
  Ticket, Activity, ShieldAlert, MessageSquare, BookOpenCheck, Trash2, Mic, Cpu, Fingerprint, Globe,
  Cloud, Boxes, Timer,
} from 'lucide-react';
import {
  connectorsApi, integrationsApi, cloudConnectorsApi, ssoApi, adminApi,
  type ConnectorProviderMeta, type ConnectorRow, type CloudConnector, type LdapConfig, type ConnectorAutoSyncSettings,
} from '@/lib/api';
import { AUTO_SYNC_CHOICES, clockTime, intervalLabel } from '@/components/integrations/autoSync';
import { useToast } from '@/components/ui/ToastProvider';
import { AwsIcon, AzureIcon, GcpIcon, NessusIcon } from '@/components/integrations/ProviderIcons';
import { ConnectorLogo } from '@/components/integrations/ConnectorLogo';

// Visual metadata per category — drives the section header + icon per card.
const CATEGORY_META: Record<string, { label: string; icon: typeof Ticket; description: string; }> = {
  ticketing:  { label: 'Ticketing',     icon: Ticket,         description: 'Push vulnerabilities and exceptions to your ITSM. Two-way status sync.' },
  siem:       { label: 'SIEM',          icon: Activity,       description: 'Pull active-exploitation signals to enrich vulnerability priority.' },
  edr:        { label: 'Endpoint / EDR', icon: Cpu,           description: 'Pull endpoint detections and host posture to enrich vulnerability priority.' },
  identity:   { label: 'Identity',      icon: Fingerprint,    description: 'Pull sign-in and audit telemetry from your IdP to flag risky identity activity.' },
  directory:  { label: 'Directory',     icon: Fingerprint,    description: 'Import users from your directory (on-prem AD / LDAP or a cloud IdP) into User Management.' },
  pentest:    { label: 'Pen-test',      icon: ShieldAlert,    description: 'Pull confirmed exploit sessions to boost vulnerability priority.' },
  collab:     { label: 'Collaboration', icon: MessageSquare,  description: 'Post alerts and findings to your team channels.' },
  transcribe: { label: 'Transcription', icon: Mic,            description: 'Pull meeting transcripts to auto-create committee meeting minutes.' },
  easm_source:{ label: 'EASM Sources',  icon: Globe,          description: 'Passive external attack-surface intel — enrich asset discovery with internet-exposure data.' },
  cmdb:       { label: 'CMDB',           icon: Boxes,          description: 'Import configuration items from your external CMDB into the asset inventory.' },
};

const CATEGORY_ORDER = ['ticketing', 'siem', 'edr', 'identity', 'pentest', 'collab', 'transcribe', 'easm_source', 'cmdb', 'directory'] as const;

import { Drill, FilterChips, LegendRows, StackBar, SmartSearch, TileMenu, usePageFilters, useUrlSmartSearch, merge, type Datum } from '@/components/interactive';
import { applyLocal } from '@/lib/interactive/localEntity';
import { loadConnectors, type ConnectorEntRow } from '@/lib/interactive/cData';
import { CONN_FACETS, CONN_GET, CONN_HEALTH } from '@/lib/interactive/entities/connectors';

// Generic mark for CNAPP vendors without a bundled logo (lucide's size prop is wider than IconProps).
const CloudGlyph = ({ size, className }: { size?: number; className?: string }) => <Cloud size={size} className={className} />;

const CLOUD_PROVIDERS = [
  { provider: 'aws_inspector', label: 'AWS Inspector v2', icon: AwsIcon, description: 'Cross-account assume-role — we never store an AWS access key.' },
  { provider: 'azure_defender', label: 'Microsoft Defender for Cloud', icon: AzureIcon, description: 'Service principal scoped to Security Reader; secret encrypted at rest.' },
  { provider: 'gcp_scc', label: 'Google Cloud SCC', icon: GcpIcon, description: 'Service-account JSON key, scoped to org-level read-only roles.' },
  { provider: 'aws_security_hub', label: 'AWS Security Hub', icon: AwsIcon, description: 'Aggregated ASFF findings. Same assume-role model as Inspector, no AWS key stored.' },
  { provider: 'wiz', label: 'Wiz', icon: CloudGlyph, description: 'Open vulnerability findings per cloud resource, via a read-only Wiz service account.' },
  { provider: 'prisma_cloud', label: 'Prisma Cloud', icon: CloudGlyph, description: 'Open CSPM policy alerts via a read-only Prisma Cloud access key.' },
  { provider: 'lacework', label: 'Lacework FortiCNAPP', icon: CloudGlyph, description: 'Active host CVEs per machine via a Lacework API key.' },
  { provider: 'oci_cloud_guard', label: 'Oracle Cloud Guard', icon: CloudGlyph, description: 'Active Cloud Guard problems across the tenancy via a read-only OCI signing key.' },
  // API gateways (API Security): each API becomes an IT asset; no-auth routes and traffic signals become findings.
  { provider: 'kong', label: 'Kong Gateway / Konnect', icon: CloudGlyph, description: 'Services, routes and auth plugins via a read-only Kong admin or Konnect token.' },
  { provider: 'azure_apim', label: 'Azure API Management', icon: AzureIcon, description: 'APIs, operations, auth policies and last-day traffic via a reader service principal.' },
  { provider: 'aws_api_gateway', label: 'AWS API Gateway', icon: AwsIcon, description: 'REST and HTTP APIs, routes, authorizers and CloudWatch error rates. Assume-role, no AWS key stored.' },
  { provider: 'apigee', label: 'Google Apigee', icon: GcpIcon, description: 'API proxies, deployments, auth policies and analytics via a read-only service account.' },
] as const;

// Cloud connectors that add the APIs they read to the API list ("api_discovery" in the credentials JSON, on by default).
const CLOUD_API_SOURCES = new Set(['kong', 'azure_apim', 'aws_api_gateway', 'apigee', 'aws_security_hub']);

function FindsApisBadge({ on }: { on?: boolean }) {
  return (
    <Link href="/assets?tab=apis" onClick={(e) => e.stopPropagation()}
      className="shrink-0 rounded px-1.5 py-0.5 text-[10px] font-medium bg-sky-50 text-sky-700 hover:underline"
      title={(on === undefined ? 'API discovery: the APIs this connector reports are added to the API list (switch in the connection settings).'
        : on ? 'API discovery is on for this connection.' : 'API discovery is off for this connection.') + ' Click to open the API list.'}>
      {on === undefined ? 'Finds APIs' : on ? 'APIs on' : 'APIs off'}
    </Link>
  );
}

export default function ConnectorsAdminPage() {
  const [openSetupFor, setOpenSetupFor] = useState<ConnectorProviderMeta | null>(null);
  const [editingConnector, setEditingConnector] = useState<ConnectorRow | null>(null);
  /** Category buttons above the catalogue: null = every category. */
  const [catPick, setCatPick] = useState<string | null>(null);

  const { data: catalog, isLoading: catalogLoading } = useQuery({
    queryKey: ['connectors', 'providers'],
    queryFn: async () => (await connectorsApi.listProviders()).data,
  });

  const { data: connections, isLoading: connsLoading } = useQuery({
    queryKey: ['connectors', 'list'],
    queryFn: async () => (await connectorsApi.list()).data.items,
  });

  // Group existing connections by provider so each provider card can show
  // how many connections of that kind the tenant already has.
  const connectionsByProvider = useMemo(() => {
    const map: Record<string, ConnectorRow[]> = {};
    for (const c of connections || []) {
      (map[c.provider] ||= []).push(c);
    }
    return map;
  }, [connections]);

  const isLoading = catalogLoading || connsLoading;
  const { data: autoSync } = useQuery({
    queryKey: ['connectors', 'auto-sync'],
    queryFn: async () => (await connectorsApi.getAutoSync()).data,
  });

  // ---- interactive layer: every connection (connectors + scanners + cloud) as one list; tiles, cards and drawer count it the same way ----
  const [s, setS] = useUrlSmartSearch('pf', 'f');
  const pf = usePageFilters();
  const allQ = useQuery({ queryKey: ['idash', 'connectors-all', (connections || []).length], queryFn: loadConnectors, refetchInterval: 30000 });
  const rows: ConnectorEntRow[] = allQ.data ?? [];
  const under = (d: Record<string, string> = {}) => applyLocal(rows, merge(pf.filters, d), CONN_FACETS, CONN_GET);
  const lf = merge(pf.filters, s.filters);
  const hits = applyLocal(rows, lf, CONN_FACETS, CONN_GET, s.q, s.matchOn);
  const catalogOnly = Object.keys(lf).every((k) => k === 'category' || k === 'provider');
  const catalogFilters = Object.fromEntries(Object.entries(lf).filter(([k]) => k === 'category' || k === 'provider'));
  /** A provider card stays visible when the provider itself matches the search / category / provider filter, or one of its connections matches. */
  const show = (provider: string, label: string, category: string) =>
    hits.some((r) => r.provider === provider && r.category === category) ||
    (catalogOnly && applyLocal([{ provider, provider_label: label, category, name: '' } as unknown as ConnectorEntRow], catalogFilters, CONN_FACETS, CONN_GET, s.q, ['provider', 'provider_label', 'category']).length > 0);
  const healthParts: Datum[] = CONN_HEALTH.map((h) => ({ key: h.value, label: h.label, n: under({ health: h.value }).length, c: h.color, filters: { health: h.value } }));
  const CAT_COLORS = ['#005B96', '#0E9F6E', '#7C3AED', '#D97706', '#DB2777', '#0891B2', '#64748B', '#B45309'];
  const catParts: Datum[] = Array.from(new Set(rows.map((r) => r.category))).sort().map((c, i) => ({ key: c, label: c[0].toUpperCase() + c.slice(1), n: under({ category: c }).length, c: CAT_COLORS[i % CAT_COLORS.length], filters: { category: c } }));
  const visibleProviders = catalog ? catalog.providers.filter((p) => show(p.provider, p.label, p.category)).length
    + (show('nessus', 'Tenable Nessus', 'scanner') ? 1 : 0) + CLOUD_PROVIDERS.filter((p) => show(p.provider, p.label, 'cloud')).length + (show('ldap', 'Active Directory / LDAP', 'directory') ? 1 : 0) : 0;
  const catCount = (c: string) => !catalog ? 0 : c === 'cloud' ? CLOUD_PROVIDERS.filter((p) => show(p.provider, p.label, 'cloud')).length
    : catalog.providers.filter((p) => p.category === c && show(p.provider, p.label, p.category)).length
      + (c === 'pentest' && show('nessus', 'Tenable Nessus', 'scanner') ? 1 : 0) + (c === 'directory' && show('ldap', 'Active Directory / LDAP', 'directory') ? 1 : 0);
  const catButtons = [...CATEGORY_ORDER.map((c) => ({ key: c as string, label: CATEGORY_META[c].label })), { key: 'cloud', label: 'Cloud' }]
    .map((b) => ({ ...b, n: catCount(b.key) })).filter((b) => b.n > 0);

  return (
    <div className="space-y-3">
      <header className="flex items-start justify-between gap-4">
        <div>
          <h2 className="text-base font-semibold text-slate-900 flex items-center gap-2">
            <Plug className="h-4 w-4 text-primary-600" strokeWidth={1.75} />
            Connectors
          </h2>
          <p className="text-xs text-slate-500 mt-0.5">
            Every integration in one place — ticketing, SIEM, EDR, identity, pen-test, vulnerability
            scanners and cloud. Credentials are encrypted at rest; OAuth2 authorises per-tenant.
          </p>
        </div>
        {catalog && !catalog.encryption_enabled && (
          <div className="flex items-center gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
            <AlertCircle className="h-4 w-4" />
            <span>
              <strong>Dev mode:</strong> CONNECTOR_MASTER_KEY not set. Credentials are stored unencrypted.
            </span>
          </div>
        )}
      </header>

      <div><FilterChips entity="connectors" label="Page filtered by" floating /></div>
      <div className="grid gap-2 lg:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)_minmax(0,1fr)]" data-connector-status>
        <div className="rounded-lg border border-slate-200 bg-white p-3" data-tile>
          <div className="mb-2 flex items-center justify-between"><h3 className="text-xs font-semibold text-slate-900">Connections</h3><TileMenu entity="connectors" title="Connections" /></div>
          <div className="grid grid-cols-5 gap-2">
            {[{ l: 'All', f: {} as Record<string, string>, c: '#0F172A' }, ...CONN_HEALTH.map((h) => ({ l: h.label, f: { health: h.value } as Record<string, string>, c: h.color }))].map((k) => { const n = under(k.f).length; return (
              <Drill key={k.l} as="div" entity="connectors" filters={k.f} count={n} label={k.l === 'All' ? 'All connections' : `Connections · ${k.l}`} variant="cell" className="cursor-pointer rounded-md border border-slate-200 px-2 py-1.5 hover:border-primary-300">
                <div className="text-lg font-semibold leading-none tabular-nums" style={{ color: k.c }}>{allQ.isLoading ? '…' : n}</div>
                <div className="mt-1 text-[10.5px] font-medium text-slate-500">{k.l}</div>
              </Drill>
            ); })}
          </div>
        </div>
        <div className="rounded-lg border border-slate-200 bg-white p-3" data-tile>
          <div className="mb-2 flex items-center justify-between"><h3 className="text-xs font-semibold text-slate-900">Connections by health</h3><TileMenu entity="connectors" title="Connections by health" /></div>
          <StackBar entity="connectors" parts={healthParts} label="Connections by health" />
          <div className="mt-1.5"><LegendRows entity="connectors" parts={healthParts} total={healthParts.reduce((a, p) => a + p.n, 0)} /></div>
        </div>
        <div className="rounded-lg border border-slate-200 bg-white p-3" data-tile>
          <div className="mb-2 flex items-center justify-between"><h3 className="text-xs font-semibold text-slate-900">Connections by category</h3><TileMenu entity="connectors" title="Connections by category" /></div>
          {catParts.length ? <><StackBar entity="connectors" parts={catParts} label="Connections by category" /><div className="mt-1.5"><LegendRows entity="connectors" parts={catParts} total={catParts.reduce((a, p) => a + p.n, 0)} /></div></> : <p className="text-xs text-slate-400">No connections yet.</p>}
        </div>
      </div>
      {autoSync && <AutoSyncBlock settings={autoSync} />}
      <SmartSearch entity="connectors" value={s} onChange={setS} chips={false} placeholder="Search providers and connections: name, provider, category, console URL…">
        <span className="whitespace-nowrap text-xs text-slate-500"><b className="text-slate-900" data-register-total={allQ.isLoading ? undefined : hits.length}><Drill entity="connectors" scope="none" filters={lf} count={hits.length} disabled={!!s.q} label="Connections in this list" variant="text" as="span">{hits.length}</Drill></b> connection{hits.length === 1 ? '' : 's'} · <b className="text-slate-900" data-provider-total={visibleProviders}><button type="button" title="Show the provider list below" className="cursor-pointer hover:text-[#005B96] hover:underline" onClick={() => document.querySelector('[data-provider-section]')?.scrollIntoView({ behavior: 'smooth', block: 'start' })}>{visibleProviders}</button></b> provider{visibleProviders === 1 ? '' : 's'}</span>
      </SmartSearch>
      {catalog && catButtons.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="Show connectors of one category" data-category-filter>
          {[{ key: null as string | null, label: 'All', n: catButtons.reduce((a, b) => a + b.n, 0) }, ...catButtons].map((b) => {
            const on = catPick === b.key;
            return (
              <button key={b.key ?? 'all'} type="button" onClick={() => setCatPick(b.key)} aria-pressed={on} data-category={b.key ?? 'all'}
                className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-semibold transition-colors ${on ? 'border-[var(--color-base)] bg-[var(--color-base)] text-white' : 'border-slate-200 bg-white text-slate-600 hover:border-[var(--color-base)] hover:text-[var(--color-base)]'}`}>
                {b.label}<span className={`tabular-nums ${on ? 'text-white/80' : 'text-slate-400'}`}>{b.n}</span>
              </button>
            );
          })}
        </div>
      )}

      {catalog && visibleProviders === 0 && (
        <div className="rounded-lg border border-slate-200 bg-white p-8 text-center text-sm text-slate-500" data-register-state="empty">
          No provider or connection matches. <button type="button" className="font-semibold text-primary-700 underline" onClick={() => { setS({ q: '', matchOn: [], filters: {} }); pf.clear(); }}>Clear filters</button>
        </div>
      )}

      {isLoading && (
        <div className="flex items-center gap-2 text-sm text-slate-500">
          <Loader2 className="h-4 w-4 animate-spin" />
          Loading provider catalogue…
        </div>
      )}

      {catalog && CATEGORY_ORDER.filter((c) => !catPick || c === catPick).map((category) => {
        const providers = catalog.providers.filter((p) => p.category === category && show(p.provider, p.label, p.category));
        const scanner = category === 'pentest' && show('nessus', 'Tenable Nessus', 'scanner');
        if (providers.length === 0 && !scanner) return null;
        const meta = CATEGORY_META[category];
        const Icon = meta.icon;
        return (
          <section key={category} className="space-y-1.5" data-provider-section>
            <div className="flex items-center gap-2">
              <Icon className="h-4 w-4 text-slate-500" />
              <h3 className="text-xs font-semibold text-slate-700 uppercase tracking-wide">
                {meta.label}
              </h3>
              <span className="text-xs text-slate-400">— {meta.description}</span>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 items-stretch gap-3">
              {/* On-prem AD / LDAP is its own one-per-tenant config (sso_router), listed first. */}
              {category === 'directory' && <LdapCard />}
              {providers.map((p) => (
                <ProviderCard
                  key={p.provider}
                  provider={p}
                  connections={connectionsByProvider[p.provider] || []}
                  onAdd={() => setOpenSetupFor(p)}
                  onEdit={(c) => setEditingConnector(c)}
                  autoSync={autoSync}
                />
              ))}
              {/* Nessus sits with the offensive-security tools; its connections show inline. */}
              {scanner && <ScannerCard />}
            </div>
          </section>
        );
      })}

      {/* Cloud posture — each provider shows its own connectors inline. */}
      {catalog && (!catPick || catPick === 'cloud') && CLOUD_PROVIDERS.some((p) => show(p.provider, p.label, 'cloud')) && (
        <section className="space-y-1.5">
          <div className="flex items-center gap-2">
            <Cloud className="h-4 w-4 text-slate-500" />
            <h3 className="text-xs font-semibold text-slate-700 uppercase tracking-wide">Cloud</h3>
            <span className="text-xs text-slate-400">— Pull vulnerability and posture findings from your cloud platforms and CNAPP tools.</span>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 items-stretch gap-3">
            {CLOUD_PROVIDERS.filter((p) => show(p.provider, p.label, 'cloud')).map((p) => (
              <CloudProviderCard key={p.provider} provider={p.provider} label={p.label} icon={p.icon} description={p.description} />
            ))}
          </div>
        </section>
      )}

      {openSetupFor && (
        <SetupModal
          provider={openSetupFor}
          existing={null}
          onClose={() => setOpenSetupFor(null)}
        />
      )}
      {editingConnector && catalog && (
        (() => {
          const meta = catalog.providers.find((p) => p.provider === editingConnector.provider);
          if (!meta) return null;
          return (
            <SetupModal
              provider={meta}
              existing={editingConnector}
              onClose={() => setEditingConnector(null)}
            />
          );
        })()
      )}
    </div>
  );
}

// ─── Auto-sync timers (all connectors + per category) ────────────────

type TimerDraft = { default: number; categories: Record<string, number | null> };

function AutoSyncBlock({ settings }: { settings: ConnectorAutoSyncSettings }) {
  const qc = useQueryClient();
  const { toast } = useToast();
  const [draft, setDraft] = useState<TimerDraft | null>(null);
  const save = useMutation({
    mutationFn: (d: TimerDraft) => connectorsApi.putAutoSync(d),
    onSuccess: () => {
      setDraft(null);
      toast({ title: 'Auto-sync timers saved', message: 'Each connector follows its new timer from the next minute.' });
      qc.invalidateQueries({ queryKey: ['connectors'] });
    },
    onError: (e: any) => toast({ title: 'Timers not saved', message: e?.response?.data?.detail || e?.message || 'Request failed', type: 'error' }),
  });
  const cur: TimerDraft = draft ?? { default: settings.default, categories: settings.categories };
  const label = (c: string) => CATEGORY_META[c]?.label ?? c;
  const selCls = 'rounded-md border border-slate-200 bg-white px-1.5 py-1 text-xs text-slate-700 disabled:bg-slate-50';
  return (
    <div className="rounded-lg border border-slate-200 bg-white p-3" data-auto-sync-settings>
      <div className="flex flex-wrap items-center gap-2">
        <Timer className="h-4 w-4 text-slate-500" />
        <h3 className="text-xs font-semibold text-slate-900">Auto-sync</h3>
        <span className="text-xs text-slate-500">
          How often connectors sync on their own. A connector&apos;s own timer beats its category, which beats all connectors.
          {!settings.can_edit && ' Only Administrators can change these.'}
        </span>
        {settings.can_edit && draft && (
          <span className="ml-auto flex gap-2">
            <button type="button" className="text-xs text-slate-500 hover:text-slate-700" onClick={() => setDraft(null)}>Cancel</button>
            <button type="button" disabled={save.isPending} onClick={() => save.mutate(cur)}
              className="rounded-md bg-primary-600 px-2.5 py-1 text-xs font-semibold text-white hover:bg-primary-700 disabled:opacity-60">
              {save.isPending ? 'Saving…' : 'Save timers'}
            </button>
          </span>
        )}
      </div>
      <div className="mt-2 grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-5">
        <label className="flex flex-col gap-0.5 text-[10.5px] font-semibold text-slate-600">
          All connectors
          {settings.can_edit ? (
            <select className={selCls} value={cur.default} onChange={(e) => setDraft({ ...cur, default: Number(e.target.value) })}>
              {AUTO_SYNC_CHOICES.map((m) => <option key={m} value={m}>{m ? `Every ${intervalLabel(m)}` : 'Off'}</option>)}
            </select>
          ) : <span className="text-xs font-normal text-slate-700">{cur.default ? `Every ${intervalLabel(cur.default)}` : 'Off'}</span>}
        </label>
        {settings.category_list.map((c) => {
          const v = cur.categories[c];
          return (
            <label key={c} className="flex flex-col gap-0.5 text-[10.5px] font-semibold text-slate-600">
              {label(c)}
              {settings.can_edit ? (
                <select className={selCls} value={v ?? ''}
                  onChange={(e) => setDraft({ ...cur, categories: { ...cur.categories, [c]: e.target.value === '' ? null : Number(e.target.value) } })}>
                  <option value="">Same as all ({intervalLabel(cur.default)})</option>
                  {AUTO_SYNC_CHOICES.map((m) => <option key={m} value={m}>{m ? `Every ${intervalLabel(m)}` : 'Off'}</option>)}
                </select>
              ) : <span className="text-xs font-normal text-slate-700">{v == null ? `Same as all (${intervalLabel(cur.default)})` : v ? `Every ${intervalLabel(v)}` : 'Off'}</span>}
            </label>
          );
        })}
      </div>
      <p className="mt-2 text-[10.5px] text-slate-400">
        Directory connectors also switch off CAIVA users who were removed or disabled in the directory (never more than a fifth of them in one run).
        The on-prem AD / LDAP and Entra sync to Help Desk has its own timer under Help Desk → Integrations → Directory sync.
      </p>
    </div>
  );
}

/** One connection's own timer (Administrators) or its timer as text (everyone else). */
function ConnTimer({ conn, autoSync }: { conn: ConnectorRow; autoSync?: ConnectorAutoSyncSettings }) {
  const qc = useQueryClient();
  const { toast } = useToast();
  const m = useMutation({
    mutationFn: (v: number | null) => connectorsApi.update(conn.id, { sync_interval_minutes: v }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['connectors', 'list'] }),
    onError: (e: any) => toast({ title: 'Timer not saved', message: e?.response?.data?.detail || e?.message || 'Request failed', type: 'error' }),
  });
  const eff = conn.effective_interval_minutes;
  if (eff == null) return null;
  const inherited = autoSync ? (autoSync.categories[conn.category] ?? autoSync.default) : null;
  const title = eff ? `Auto-sync every ${intervalLabel(eff)} · next ${clockTime(conn.next_sync_at)}` : 'Auto-sync off';
  if (!autoSync?.can_edit) {
    return <span className="shrink-0 text-[10.5px] text-slate-400" title={title}>{eff ? intervalLabel(eff) : 'Off'}</span>;
  }
  return (
    <select aria-label={`Auto-sync timer for ${conn.connection_name}`} title={title} disabled={m.isPending}
      value={conn.sync_interval_minutes ?? ''} onChange={(e) => m.mutate(e.target.value === '' ? null : Number(e.target.value))}
      className="w-[78px] shrink-0 rounded border border-slate-200 bg-white px-1 py-0.5 text-[10.5px] text-slate-600">
      <option value="">Auto ({intervalLabel(inherited)})</option>
      {AUTO_SYNC_CHOICES.map((v) => <option key={v} value={v}>{intervalLabel(v)}</option>)}
    </select>
  );
}

// ─── Inline connection row (shared by scanner + cloud cards) ─────────

function ConnRow({ name, status, onTest, testing, onSync, syncing, onRemove }: {
  name: string; status: string;
  onTest: () => void; testing?: boolean;
  onSync: () => void; syncing?: boolean;
  onRemove: () => void;
}) {
  return (
    <div className="flex items-center gap-2 text-xs">
      <StatusDot status={status} />
      <span className="flex-1 truncate text-left text-slate-700" title={status}>{name}</span>
      <button type="button" onClick={onTest} disabled={testing} className="text-slate-400 hover:text-primary-600" title="Test / health-check">
        {testing ? <Loader2 className="h-3 w-3 animate-spin" /> : <BookOpenCheck className="h-3 w-3" />}
      </button>
      <button type="button" onClick={onSync} disabled={syncing} className="text-slate-400 hover:text-primary-600" title="Sync now">
        {syncing ? <Loader2 className="h-3 w-3 animate-spin" /> : <RefreshCw className="h-3 w-3" />}
      </button>
      <button type="button" onClick={onRemove} className="text-slate-400 hover:text-rose-600" title="Remove">
        <Trash2 className="h-3 w-3" />
      </button>
    </div>
  );
}

// ─── Nessus (vulnerability scanner) card — inline connections ────────

type ScannerConn = { id: number; connection_name: string; status: string };

function ScannerCard() {
  const qc = useQueryClient();
  const { toast } = useToast();
  const [addOpen, setAddOpen] = useState(false);

  const { data } = useQuery({
    queryKey: ['connections'],
    queryFn: () => integrationsApi.listConnections({ scanners_only: true }),
  });
  const conns: ScannerConn[] = (data?.data?.connections ?? []) as ScannerConn[];
  const invalidate = () => qc.invalidateQueries({ queryKey: ['connections'] });

  const testM = useMutation({
    mutationFn: (id: number) => integrationsApi.testConnection(id),
    onSuccess: (r) => { toast({ title: r?.data?.success ? 'Connection OK' : 'Connection failed', message: r?.data?.message }); invalidate(); },
  });
  const syncM = useMutation({ mutationFn: (id: number) => integrationsApi.triggerSync(id), onSuccess: () => { toast({ title: 'Sync queued' }); invalidate(); } });
  const delM = useMutation({ mutationFn: (id: number) => integrationsApi.deleteConnection(id, true), onSuccess: () => { toast({ title: 'Connection removed' }); invalidate(); } });

  return (
    <div className="group flex h-full flex-col rounded-xl border border-slate-200 bg-white p-4 transition-all hover:border-[var(--color-base)] hover:shadow-sm">
      <div className="flex items-start gap-2.5">
        <div className="grid h-[52px] w-[52px] shrink-0 place-items-center overflow-hidden rounded-lg border border-slate-200 bg-white">
          <NessusIcon size={30} />
        </div>
        <div className="min-w-0 flex-1">
          <div className="flex min-w-0 items-center gap-1.5">
            <h4 className="min-w-0 truncate text-sm font-semibold text-slate-900">Tenable Nessus</h4>
            {conns.length > 0 && (
              <Drill entity="connectors" scope="none" filters={{ kind: 'scanner' }} count={conns.length} label="Scanner connections" variant="none" className="inline-flex shrink-0 cursor-pointer items-center gap-1 whitespace-nowrap rounded-full border-0 bg-emerald-50 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-700">
                <CheckCircle className="h-2.5 w-2.5" />{conns.length} connected
              </Drill>
            )}
          </div>
          <p className="mt-1 line-clamp-2 [display:-webkit-box] h-[36px] text-xs leading-[18px] text-slate-500" title="Authenticated vulnerability scanner. Pull findings into the register; two-way sync and auto-close on re-scan.">Authenticated vulnerability scanner. Pull findings into the register; two-way sync and auto-close on re-scan.</p>
        </div>
      </div>

      {conns.length > 0 && (
        <div className="mt-3 space-y-1.5 border-t border-slate-100 pt-3">
          {conns.map((c) => (
            <ConnRow key={c.id} name={c.connection_name} status={c.status}
              onTest={() => testM.mutate(c.id)} testing={testM.isPending}
              onSync={() => syncM.mutate(c.id)} syncing={syncM.isPending}
              onRemove={() => { if (confirm(`Remove "${c.connection_name}"?`)) delM.mutate(c.id); }} />
          ))}
        </div>
      )}

      <div className="min-h-3 flex-1" />
      <button type="button" onClick={() => setAddOpen(true)} aria-label="Add Nessus connection"
        className="mt-auto w-full inline-flex items-center justify-center gap-1.5 rounded-lg border border-dashed border-slate-300 px-3 py-1.5 text-xs font-medium text-slate-600 hover:border-primary-400 hover:text-primary-600 transition-colors">
        <Plus className="h-3.5 w-3.5" /> Add connection
      </button>

      {addOpen && <ScannerAddModal onClose={() => setAddOpen(false)} onSaved={() => { invalidate(); setAddOpen(false); }} />}
    </div>
  );
}

// ─── Cloud posture card (per provider) — inline connectors ───────────

function CloudProviderCard({ provider, label, icon: Icon, description }: {
  provider: string; label: string;
  icon: React.ComponentType<{ size?: number; className?: string }>;
  description: string;
}) {
  const qc = useQueryClient();
  const { toast } = useToast();
  const [addOpen, setAddOpen] = useState(false);

  const { data } = useQuery({ queryKey: ['cloud-connectors'], queryFn: () => cloudConnectorsApi.list() });
  const all: CloudConnector[] = data?.data ?? [];
  const conns = all.filter((c) => c.provider === provider);
  const invalidate = () => qc.invalidateQueries({ queryKey: ['cloud-connectors'] });

  const statusOf = (c: CloudConnector): string =>
    !c.is_active ? 'disconnected'
      : c.last_health_status === 'ok' || c.last_health_status === 'healthy' ? 'connected'
      : c.last_health_status ? 'error'
      : 'pending';

  const hcM = useMutation({ mutationFn: (id: number) => cloudConnectorsApi.healthCheck(id), onSuccess: (r) => { toast({ title: `Health: ${r?.data?.status ?? 'checked'}`, message: r?.data?.detail }); invalidate(); } });
  const syncM = useMutation({ mutationFn: (id: number) => cloudConnectorsApi.sync(id), onSuccess: () => { toast({ title: 'Sync queued' }); invalidate(); } });
  const delM = useMutation({ mutationFn: (id: number) => cloudConnectorsApi.delete(id), onSuccess: () => { toast({ title: 'Connector removed' }); invalidate(); } });

  return (
    <div className="group flex h-full flex-col rounded-xl border border-slate-200 bg-white p-4 transition-all hover:border-[var(--color-base)] hover:shadow-sm">
      <div className="flex items-start gap-2.5">
        <div className="grid h-[52px] w-[52px] shrink-0 place-items-center overflow-hidden rounded-lg border border-slate-200 bg-white">
          <Icon size={30} />
        </div>
        <div className="min-w-0 flex-1">
          <div className="flex min-w-0 items-center gap-1.5">
            <h4 className="min-w-0 truncate text-sm font-semibold text-slate-900" title={label}>{label}</h4>
            {CLOUD_API_SOURCES.has(provider) && <FindsApisBadge />}
            {conns.length > 0 && (
              <Drill entity="connectors" scope="none" filters={{ kind: 'cloud', provider }} count={conns.length} label={`${label} connections`} variant="none" className="inline-flex shrink-0 cursor-pointer items-center gap-1 whitespace-nowrap rounded-full border-0 bg-emerald-50 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-700">
                <CheckCircle className="h-2.5 w-2.5" />{conns.length} connected
              </Drill>
            )}
          </div>
          <p className="mt-1 line-clamp-2 [display:-webkit-box] h-[36px] text-xs leading-[18px] text-slate-500" title={description}>{description}</p>
        </div>
      </div>

      {conns.length > 0 && (
        <div className="mt-3 space-y-1.5 border-t border-slate-100 pt-3">
          {conns.map((c) => (
            <ConnRow key={c.id} name={c.display_name} status={statusOf(c)}
              onTest={() => hcM.mutate(c.id)} testing={hcM.isPending}
              onSync={() => syncM.mutate(c.id)} syncing={syncM.isPending}
              onRemove={() => { if (confirm(`Delete connector "${c.display_name}"? This won't remove assets or vulns it has synced.`)) delM.mutate(c.id); }} />
          ))}
        </div>
      )}

      <div className="min-h-3 flex-1" />
      <button type="button" onClick={() => setAddOpen(true)} aria-label={`Add ${label} connection`}
        className="mt-auto w-full inline-flex items-center justify-center gap-1.5 rounded-lg border border-dashed border-slate-300 px-3 py-1.5 text-xs font-medium text-slate-600 hover:border-primary-400 hover:text-primary-600 transition-colors">
        <Plus className="h-3.5 w-3.5" /> Add connection
      </button>

      {addOpen && <CloudAddModal provider={provider} label={label} onClose={() => setAddOpen(false)} onSaved={() => { invalidate(); setAddOpen(false); }} />}
    </div>
  );
}

function StatusDot({ status }: { status: string }) {
  const color =
    status === 'connected' ? 'bg-emerald-500' :
    status === 'error' ? 'bg-rose-500' :
    status === 'disconnected' ? 'bg-slate-400' :
    'bg-amber-400';
  return <span className={`h-1.5 w-1.5 rounded-full ${color} shrink-0`} title={status} />;
}

// ─── Modal shell (shared by the scanner + cloud add modals) ──────────

function ModalShell({ title, subtitle, onClose, children }: {
  title: string; subtitle?: string; onClose: () => void; children: React.ReactNode;
}) {
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
      <div className="w-full max-w-lg max-h-[90vh] overflow-hidden rounded-xl bg-white shadow-2xl flex flex-col">
        <header className="flex items-start justify-between gap-2 border-b border-slate-200 px-5 py-4">
          <div>
            <h3 className="text-base font-semibold text-slate-900">{title}</h3>
            {subtitle && <p className="text-xs text-slate-500 mt-1">{subtitle}</p>}
          </div>
          <button type="button" onClick={onClose} className="text-slate-400 hover:text-slate-600">
            <X className="h-4 w-4" />
          </button>
        </header>
        {children}
      </div>
    </div>
  );
}

const INPUT_CLS = 'w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-primary-500 focus:outline-none focus:ring-1 focus:ring-primary-500';

// ─── Scanner (Nessus) add modal ──────────────────────────────────────

function ScannerAddModal({ onClose, onSaved }: { onClose: () => void; onSaved: () => void }) {
  const { toast } = useToast();
  const m = useMutation({
    mutationFn: (data: Record<string, unknown>) => integrationsApi.createConnection(data),
    onSuccess: (r) => {
      const res = r?.data?.test_result ?? r?.data;
      toast({ title: 'Nessus connection created', message: res?.message });
      onSaved();
    },
    onError: (err: any) => toast({ title: 'Create failed', message: err?.response?.data?.detail || String(err) }),
  });

  const submit = (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    // Payload copied verbatim from the old scanner page's handleCreate.
    m.mutate({
      connection_name: f.get('connection_name') as string,
      integration_type: 'nessus',
      console_url: f.get('console_url') as string,
      console_port: parseInt(f.get('console_port') as string) || 8834,
      access_key: (f.get('access_key') as string) || undefined,
      secret_key: (f.get('secret_key') as string) || undefined,
      api_key: (f.get('api_key') as string) || undefined,
      username: (f.get('username') as string) || undefined,
      password: (f.get('password') as string) || undefined,
      sync_schedule: (f.get('sync_schedule') as string) || '0 */4 * * *',
    });
  };

  return (
    <ModalShell title="Add Tenable Nessus connection" subtitle="Authenticated scanner — credentials encrypted at rest." onClose={onClose}>
      <form onSubmit={submit} className="flex flex-col flex-1 min-h-0">
        <div className="flex-1 overflow-y-auto px-5 py-4 space-y-4">
          <div>
            <label className="block text-xs font-medium text-slate-700 mb-1">Connection name <span className="text-rose-500">*</span></label>
            <input name="connection_name" required className={INPUT_CLS} placeholder="Production Nessus" />
          </div>
          <div>
            <label className="block text-xs font-medium text-slate-700 mb-1">Console URL <span className="text-rose-500">*</span></label>
            <input name="console_url" type="url" required className={INPUT_CLS} placeholder="https://nessus.company.com" />
          </div>
          <div>
            <label className="block text-xs font-medium text-slate-700 mb-1">Console port</label>
            <input name="console_port" defaultValue="8834" className={INPUT_CLS} />
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">Access key <span className="ml-1 text-[10px] font-normal text-slate-400">(Tenable API)</span></label>
              <input name="access_key" type="password" className={INPUT_CLS} />
            </div>
            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">Secret key</label>
              <input name="secret_key" type="password" className={INPUT_CLS} />
            </div>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">Username <span className="ml-1 text-[10px] font-normal text-slate-400">(optional)</span></label>
              <input name="username" className={INPUT_CLS} />
            </div>
            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">Password <span className="ml-1 text-[10px] font-normal text-slate-400">(optional)</span></label>
              <input name="password" type="password" className={INPUT_CLS} />
            </div>
          </div>
          <div>
            <label className="block text-xs font-medium text-slate-700 mb-1">Sync schedule (cron)</label>
            <input name="sync_schedule" defaultValue="0 */4 * * *" className={INPUT_CLS} />
          </div>
        </div>
        <footer className="flex justify-end gap-2 border-t border-slate-200 px-5 py-3">
          <button type="button" onClick={onClose} disabled={m.isPending} className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50">Cancel</button>
          <button type="submit" disabled={m.isPending} className="inline-flex items-center gap-2 rounded-lg bg-primary-600 px-4 py-2 text-sm font-medium text-[#0a0a0a] hover:bg-primary-700 disabled:opacity-50">
            {m.isPending ? <><Loader2 className="h-4 w-4 animate-spin" /> Creating + testing…</> : <><CheckCircle className="h-4 w-4" /> Create connection</>}
          </button>
        </footer>
      </form>
    </ModalShell>
  );
}

// ─── Cloud add modal ─────────────────────────────────────────────────

function CloudAddModal({ provider, label, onClose, onSaved }: {
  provider: string; label: string; onClose: () => void; onSaved: () => void;
}) {
  const { toast } = useToast();
  const [displayName, setDisplayName] = useState('');
  const [creds, setCreds] = useState('{}');
  const [hours, setHours] = useState(6);

  // Prefill the credentials JSON with the provider's template (stamps the
  // tenant's stable External ID etc.) so the user only fills their own values.
  const { data: setup } = useQuery({
    queryKey: ['cloud-setup', provider],
    queryFn: () => cloudConnectorsApi.setupInfo(provider).then((r) => r.data),
  });
  useEffect(() => {
    if (setup?.credentials_template) setCreds(JSON.stringify(setup.credentials_template, null, 2));
  }, [setup]);

  const m = useMutation({
    mutationFn: (payload: Parameters<typeof cloudConnectorsApi.create>[0]) => cloudConnectorsApi.create(payload),
    onSuccess: () => { toast({ title: `${label} connector created` }); onSaved(); },
    onError: (err: any) => toast({ title: 'Create failed', message: err?.response?.data?.detail || String(err) }),
  });

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    let parsed: Record<string, unknown>;
    try { parsed = JSON.parse(creds); } catch { toast({ title: 'Credentials must be valid JSON.' }); return; }
    m.mutate({ provider, display_name: displayName, credentials: parsed, sync_schedule_seconds: hours * 3600 });
  };

  return (
    <ModalShell title={`Add ${label} connection`} subtitle="Read-only cloud posture — credentials encrypted at rest." onClose={onClose}>
      <form onSubmit={submit} className="flex flex-col flex-1 min-h-0">
        <div className="flex-1 overflow-y-auto px-5 py-4 space-y-4">
          <div>
            <label className="block text-xs font-medium text-slate-700 mb-1">Display name <span className="text-rose-500">*</span></label>
            <input required value={displayName} onChange={(e) => setDisplayName(e.target.value)} className={INPUT_CLS} placeholder={`${label} (primary)`} />
          </div>
          <div>
            <label className="block text-xs font-medium text-slate-700 mb-1">Credentials (JSON)</label>
            <textarea value={creds} onChange={(e) => setCreds(e.target.value)} rows={8}
              className={`${INPUT_CLS} font-mono text-xs`} spellCheck={false} />
            {setup?.security_summary && (
              <p className="mt-1 text-[11px] text-slate-500">{setup.security_summary}</p>
            )}
          </div>
          <div>
            <label className="block text-xs font-medium text-slate-700 mb-1">Sync schedule (hours)</label>
            <input type="number" min={1} value={hours} onChange={(e) => setHours(parseInt(e.target.value) || 6)} className={INPUT_CLS} />
          </div>
        </div>
        <footer className="flex justify-end gap-2 border-t border-slate-200 px-5 py-3">
          <button type="button" onClick={onClose} disabled={m.isPending} className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50">Cancel</button>
          <button type="submit" disabled={m.isPending} className="inline-flex items-center gap-2 rounded-lg bg-primary-600 px-4 py-2 text-sm font-medium text-[#0a0a0a] hover:bg-primary-700 disabled:opacity-50">
            {m.isPending ? <><Loader2 className="h-4 w-4 animate-spin" /> Creating…</> : <><CheckCircle className="h-4 w-4" /> Create connector</>}
          </button>
        </footer>
      </form>
    </ModalShell>
  );
}

// ─── Provider card (registry connectors) ──────────────────────────────

interface ProviderCardProps {
  provider: ConnectorProviderMeta;
  connections: ConnectorRow[];
  onAdd: () => void;
  onEdit: (c: ConnectorRow) => void;
  autoSync?: ConnectorAutoSyncSettings;
}

function ProviderCard({ provider, connections, onAdd, onEdit, autoSync }: ProviderCardProps) {
  const queryClient = useQueryClient();
  const { toast } = useToast();

  const testMutation = useMutation({
    mutationFn: (id: number) => connectorsApi.test(id),
    onSuccess: (resp) => {
      toast({
        title: resp.data.success ? 'Connection OK' : 'Connection failed',
        message: resp.data.message,
      });
      queryClient.invalidateQueries({ queryKey: ['connectors', 'list'] });
    },
  });
  const syncMutation = useMutation({
    mutationFn: (id: number) => connectorsApi.sync(id),
    onSuccess: () => {
      toast({ title: 'Sync started', message: 'It runs in the background. Devices it reports appear in Inventory within a minute; filter by Reported by.' });
      queryClient.invalidateQueries({ queryKey: ['connectors', 'list'] });
    },
  });
  const deleteMutation = useMutation({
    mutationFn: (id: number) => connectorsApi.remove(id),
    onSuccess: () => {
      toast({ title: 'Connector removed' });
      queryClient.invalidateQueries({ queryKey: ['connectors', 'list'] });
    },
  });

  return (
    <div className="group flex h-full flex-col rounded-xl border border-slate-200 bg-white p-4 transition-all hover:border-[var(--color-base)] hover:shadow-sm">
      <div className="flex items-start gap-3">
        <ConnectorLogo provider={provider.provider} label={provider.label} size={52} />
        <div className="min-w-0 flex-1">
          <div className="flex min-w-0 items-center gap-1.5">
            <h4 className="min-w-0 truncate text-sm font-semibold text-slate-900" title={provider.label}>{provider.label}</h4>
            {connections.length > 0 && (
              <Drill entity="connectors" scope="none" filters={{ kind: 'connector', provider: provider.provider }} count={connections.length} label={`${provider.label} connections`} variant="none" className="inline-flex shrink-0 cursor-pointer items-center gap-1 whitespace-nowrap rounded-full border-0 bg-emerald-50 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-700">
                <CheckCircle className="h-2.5 w-2.5" />{connections.length} connected
              </Drill>
            )}
            {provider.fields.some((f) => f.key === 'api_discovery') && <FindsApisBadge />}
            {provider.beta && (
              <span className="shrink-0 rounded px-1.5 py-0.5 text-[10px] font-medium uppercase bg-amber-100 text-amber-700">
                Beta
              </span>
            )}
            {provider.auth_method === 'oauth2' && (
              <span className="shrink-0 rounded px-1.5 py-0.5 text-[10px] font-medium bg-[var(--color-base-soft)] text-[var(--color-base)]">
                OAuth2
              </span>
            )}
          </div>
          <p className="mt-1 line-clamp-2 [display:-webkit-box] h-[36px] text-xs leading-[18px] text-slate-500" title={provider.description}>{provider.description}</p>
        </div>
        {provider.docs_url && (
          <a
            href={provider.docs_url}
            target="_blank"
            rel="noopener noreferrer"
            className="shrink-0 text-slate-400 hover:text-[var(--color-base)]"
            title="Vendor docs"
          >
            <ExternalLink className="h-3.5 w-3.5" />
          </a>
        )}
      </div>

      {connections.length > 0 && (
        <div className="mt-3 space-y-1.5 border-t border-slate-100 pt-3">
          {connections.map((c) => (
            <div key={c.id} className="flex items-center gap-2 text-xs">
              <StatusDot status={c.status} />
              <button
                type="button"
                onClick={() => onEdit(c)}
                className="flex-1 text-left text-slate-700 hover:text-primary-600 truncate"
              >
                {c.connection_name}
              </button>
              {provider.fields.some((f) => f.key === 'api_discovery') && <FindsApisBadge on={c.provider_config?.api_discovery === 'true'} />}
              <ConnTimer conn={c} autoSync={autoSync} />
              <button
                type="button"
                onClick={() => testMutation.mutate(c.id)}
                disabled={testMutation.isPending}
                className="text-slate-400 hover:text-primary-600"
                title="Test"
              >
                {testMutation.isPending ? <Loader2 className="h-3 w-3 animate-spin" /> : <BookOpenCheck className="h-3 w-3" />}
              </button>
              <button
                type="button"
                onClick={() => syncMutation.mutate(c.id)}
                disabled={syncMutation.isPending}
                className="text-slate-400 hover:text-primary-600"
                title="Sync now"
              >
                {syncMutation.isPending ? <Loader2 className="h-3 w-3 animate-spin" /> : <RefreshCw className="h-3 w-3" />}
              </button>
              <button
                type="button"
                onClick={() => { if (confirm(`Remove "${c.connection_name}"?`)) deleteMutation.mutate(c.id); }}
                className="text-slate-400 hover:text-rose-600"
                title="Remove"
              >
                <Trash2 className="h-3 w-3" />
              </button>
            </div>
          ))}
        </div>
      )}

      <div className="min-h-3 flex-1" />
      <button
        type="button"
        onClick={onAdd}
        aria-label={`Add ${provider.label} connection`}
        className="mt-auto w-full inline-flex items-center justify-center gap-1.5 rounded-lg border border-dashed border-slate-300 px-3 py-1.5 text-xs font-medium text-slate-600 hover:border-primary-400 hover:text-primary-600 transition-colors"
      >
        <Plus className="h-3.5 w-3.5" />
        Add connection
      </button>
    </div>
  );
}

// ─── Setup modal (registry connectors) ────────────────────────────────

interface SetupModalProps {
  provider: ConnectorProviderMeta;
  existing: ConnectorRow | null;
  onClose: () => void;
}

function SetupModal({ provider, existing, onClose }: SetupModalProps) {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const isEdit = Boolean(existing);

  const [connectionName, setConnectionName] = useState(existing?.connection_name || `${provider.label} (primary)`);
  // Pre-fill with existing console_url + non-credential config; credentials
  // never round-trip back from the API.
  const initialFields: Record<string, string> = {};
  if (existing?.console_url) initialFields.console_url = existing.console_url;
  if (existing?.provider_config) {
    for (const [k, v] of Object.entries(existing.provider_config)) {
      if (k.startsWith('_')) continue;
      initialFields[k] = typeof v === 'string' ? v : JSON.stringify(v);
    }
  }
  const [fields, setFields] = useState<Record<string, string>>(initialFields);

  const setField = (key: string, value: string) =>
    setFields((prev) => ({ ...prev, [key]: value }));

  const createMutation = useMutation({
    mutationFn: () => connectorsApi.create({
      provider: provider.provider,
      connection_name: connectionName,
      console_url: fields.console_url,
      fields,
    }),
    onSuccess: (resp) => {
      const result = resp.data.test_result;
      toast({
        title: result.success ? 'Connector created — connection OK' : 'Connector created — test failed',
        message: result.message,
      });
      queryClient.invalidateQueries({ queryKey: ['connectors', 'list'] });
      if (provider.auth_method === 'oauth2' && resp.data.connection.id) {
        // For OAuth2 providers, kick off the consent flow right after save.
        connectorsApi.oauthStart(provider.provider, resp.data.connection.id).then((r) => {
          window.open(r.data.authorize_url, '_blank', 'noopener,width=720,height=820');
        }).catch((err) => {
          toast({
            title: 'OAuth start failed',
            message: err?.response?.data?.detail || String(err),
          });
        });
      }
      onClose();
    },
    onError: (err: any) => {
      toast({
        title: 'Connector creation failed',
        message: err?.response?.data?.detail || String(err),
      });
    },
  });

  const updateMutation = useMutation({
    mutationFn: () => connectorsApi.update(existing!.id, {
      connection_name: connectionName,
      console_url: fields.console_url,
      fields,
    }),
    onSuccess: () => {
      toast({ title: 'Connector updated' });
      queryClient.invalidateQueries({ queryKey: ['connectors', 'list'] });
      onClose();
    },
  });

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (isEdit) updateMutation.mutate(); else createMutation.mutate();
  };

  const isSubmitting = createMutation.isPending || updateMutation.isPending;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
      <div className="w-full max-w-2xl max-h-[90vh] overflow-hidden rounded-xl bg-white shadow-2xl flex flex-col">
        <header className="flex items-start justify-between gap-2 border-b border-slate-200 px-5 py-4">
          <div>
            <h3 className="text-base font-semibold text-slate-900 flex items-center gap-2">
              {isEdit ? 'Edit' : 'Add'} {provider.label} connection
              {provider.beta && (
                <span className="px-1.5 py-0.5 rounded text-[10px] font-medium bg-amber-100 text-amber-700 uppercase">
                  Beta
                </span>
              )}
            </h3>
            <p className="text-xs text-slate-500 mt-1">{provider.description}</p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="text-slate-400 hover:text-slate-600"
          >
            <X className="h-4 w-4" />
          </button>
        </header>

        <form onSubmit={handleSubmit} className="flex-1 overflow-y-auto px-5 py-4 space-y-4">
          <div>
            <label className="block text-xs font-medium text-slate-700 mb-1">
              Connection name
            </label>
            <input
              type="text"
              required
              value={connectionName}
              onChange={(e) => setConnectionName(e.target.value)}
              className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-primary-500 focus:outline-none focus:ring-1 focus:ring-primary-500"
              placeholder={`${provider.label} (primary)`}
            />
            <p className="mt-1 text-xs text-slate-500">
              A label for this connection. You can wire multiple {provider.label} connections (e.g. dev and prod).
            </p>
          </div>

          {provider.fields.map((field) => (
            <div key={field.key}>
              <label className="block text-xs font-medium text-slate-700 mb-1">
                {field.label}
                {field.required && <span className="text-rose-500 ml-0.5">*</span>}
                {field.is_credential && !isEdit && (
                  <span className="ml-2 text-[10px] font-normal text-slate-400">(encrypted at rest)</span>
                )}
                {field.is_credential && isEdit && (
                  <span className="ml-2 text-[10px] font-normal text-slate-400">(leave blank to keep existing)</span>
                )}
              </label>
              {field.kind === 'toggle' ? (
                <label className="inline-flex items-center gap-2 text-sm text-slate-700">
                  <input
                    type="checkbox"
                    checked={(fields[field.key] || '') === 'true'}
                    onChange={(e) => setField(field.key, e.target.checked ? 'true' : '')}
                    className="h-4 w-4 rounded border-slate-300 text-primary-600 focus:ring-primary-500"
                  />
                  {field.placeholder || 'Enable'}
                </label>
              ) : field.kind === 'select' ? (
                <select
                  required={field.required}
                  value={fields[field.key] || ''}
                  onChange={(e) => setField(field.key, e.target.value)}
                  className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm focus:border-primary-500 focus:outline-none focus:ring-1 focus:ring-primary-500"
                >
                  <option value="" disabled>Select…</option>
                  {(field.options || []).map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
                </select>
              ) : field.kind === 'textarea' ? (
                <textarea
                  required={field.required && !isEdit}
                  value={fields[field.key] || ''}
                  onChange={(e) => setField(field.key, e.target.value)}
                  placeholder={field.placeholder}
                  rows={3}
                  className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm font-mono focus:border-primary-500 focus:outline-none focus:ring-1 focus:ring-primary-500"
                />
              ) : (
                <input
                  type={field.kind === 'password' ? 'password' : field.kind === 'url' ? 'url' : 'text'}
                  required={field.required && (!isEdit || !field.is_credential)}
                  value={fields[field.key] || ''}
                  onChange={(e) => setField(field.key, e.target.value)}
                  placeholder={field.placeholder}
                  className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-primary-500 focus:outline-none focus:ring-1 focus:ring-primary-500"
                />
              )}
              {field.help_text && (
                <p className="mt-1 text-xs text-slate-500">{field.help_text}</p>
              )}
            </div>
          ))}

          {provider.auth_method === 'oauth2' && !isEdit && (
            <div className="rounded-lg border border-primary-200 bg-primary-50 p-3 text-xs text-primary-800">
              <strong>OAuth2 flow:</strong> after saving, a popup will open the {provider.label} consent screen.
              Authorise once and refresh tokens are stored encrypted for ongoing sync.
            </div>
          )}
        </form>

        <footer className="flex justify-end gap-2 border-t border-slate-200 px-5 py-3">
          <button
            type="button"
            onClick={onClose}
            disabled={isSubmitting}
            className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
          >
            Cancel
          </button>
          <button
            type="submit"
            onClick={handleSubmit}
            disabled={isSubmitting}
            className="inline-flex items-center gap-2 rounded-lg bg-primary-600 px-4 py-2 text-sm font-medium text-[#0a0a0a] hover:bg-primary-700 disabled:opacity-50"
          >
            {isSubmitting ? (
              <>
                <Loader2 className="h-4 w-4 animate-spin" />
                {isEdit ? 'Saving…' : 'Creating + testing…'}
              </>
            ) : (
              <>
                <CheckCircle className="h-4 w-4" />
                {isEdit ? 'Save changes' : 'Create connector'}
              </>
            )}
          </button>
        </footer>
      </div>
    </div>
  );
}


// ─── Directory (Active Directory / LDAP) card — one config per tenant ─
// Matches the connector-card pattern: a compact card whose button opens a
// SetupModal-style modal. The bind password is entered per Test / Sync and
// never stored; Sync imports users into User Management.
function LdapCard() {
  const [open, setOpen] = useState(false);
  const { data: cfg } = useQuery({
    queryKey: ['ldap', 'config'],
    queryFn: async () => (await ssoApi.getLdap()).data,
  });
  const configured = Boolean(cfg?.configured);

  return (
    <div className="group flex h-full flex-col rounded-xl border border-slate-200 bg-white p-4 transition-all hover:border-[var(--color-base)] hover:shadow-sm">
      <div className="flex items-start gap-3">
        <div className="grid h-[52px] w-[52px] shrink-0 place-items-center overflow-hidden rounded-lg border border-slate-200 bg-white">
          <Fingerprint className="h-7 w-7 text-slate-500" strokeWidth={1.75} />
        </div>
        <div className="min-w-0 flex-1">
          <div className="flex min-w-0 items-center gap-1.5">
            <h4 className="min-w-0 truncate text-sm font-semibold text-slate-900">Active Directory / LDAP</h4>
            {configured && (
              <span className="inline-flex shrink-0 items-center gap-1 whitespace-nowrap rounded-full bg-emerald-50 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-700">
                <CheckCircle className="h-2.5 w-2.5" />connected
              </span>
            )}
          </div>
          <p className="mt-1 line-clamp-2 [display:-webkit-box] h-[36px] text-xs leading-[18px] text-slate-500">
            Import users from your on-prem Active Directory / LDAP into User Management.
          </p>
        </div>
      </div>

      {configured && cfg?.ldap_server && (
        <div className="mt-3 flex items-center gap-2 border-t border-slate-100 pt-3 text-xs">
          <StatusDot status={cfg.last_test_status === 'ok' ? 'connected' : 'pending'} />
          <button type="button" onClick={() => setOpen(true)}
            className="flex-1 truncate text-left text-slate-700 hover:text-primary-600" title={cfg.ldap_base_dn || ''}>
            {cfg.ldap_server}
          </button>
        </div>
      )}

      <div className="min-h-3 flex-1" />
      <button type="button" onClick={() => setOpen(true)}
        className="mt-auto w-full inline-flex items-center justify-center gap-1.5 rounded-lg border border-dashed border-slate-300 px-3 py-1.5 text-xs font-medium text-slate-600 hover:border-primary-400 hover:text-primary-600 transition-colors">
        <Plus className="h-3.5 w-3.5" /> {configured ? 'Configure directory' : 'Connect directory'}
      </button>

      {open && <LdapModal onClose={() => setOpen(false)} />}
    </div>
  );
}

// ─── Directory setup modal ───────────────────────────────────────────

function LdapModal({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient();
  const { data } = useQuery({ queryKey: ['ldap', 'config'], queryFn: async () => (await ssoApi.getLdap()).data });
  const { data: roles } = useQuery({ queryKey: ['admin', 'roles'], queryFn: async () => (await adminApi.getRoles()).data });
  const [cfg, setCfg] = useState<Partial<LdapConfig>>({ ldap_user_filter: '(&(objectClass=user)(objectCategory=person))' });
  const [pw, setPw] = useState('');
  const [probe, setProbe] = useState({ username: '', password: '' });
  const [busy, setBusy] = useState<null | 'save' | 'test' | 'sync' | 'signin'>(null);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  useEffect(() => { if (data?.configured) setCfg(data); }, [data]);

  const set = (k: keyof LdapConfig, v: string) => setCfg((p) => ({ ...p, [k]: v }));
  const errText = (e: any) => e?.response?.data?.detail || e?.message || 'Request failed';
  const refresh = () => qc.invalidateQueries({ queryKey: ['ldap', 'config'] });

  const save = async () => {
    setBusy('save'); setMsg(null);
    try {
      const r = await ssoApi.saveLdap({
        ldap_server: cfg.ldap_server || '',
        ldap_base_dn: cfg.ldap_base_dn || '',
        ldap_bind_dn: cfg.ldap_bind_dn || '',
        ldap_user_filter: cfg.ldap_user_filter || '',
        ldap_login_enabled: !!cfg.ldap_login_enabled,
        ldap_jit_enabled: !!cfg.ldap_jit_enabled,
        ...(cfg.ldap_jit_role_id ? { ldap_jit_role_id: cfg.ldap_jit_role_id } : {}),
        ldap_jit_group_dn: cfg.ldap_jit_group_dn || '',
        is_enabled: true,
      });
      setCfg(r.data); refresh();
      setMsg({ ok: true, text: 'Directory connection saved.' });
    } catch (e) { setMsg({ ok: false, text: errText(e) }); } finally { setBusy(null); }
  };
  const test = async () => {
    if (!pw) { setMsg({ ok: false, text: 'Enter the bind password to test.' }); return; }
    setBusy('test'); setMsg(null);
    try { const r = await ssoApi.testLdap(pw); refresh(); setMsg({ ok: true, text: r.data.message || 'Bind succeeded.' }); }
    catch (e) { setMsg({ ok: false, text: errText(e) }); } finally { setBusy(null); }
  };
  const sync = async () => {
    if (!pw) { setMsg({ ok: false, text: 'Enter the bind password to sync.' }); return; }
    setBusy('sync'); setMsg(null);
    try {
      const r = await ssoApi.syncLdap(pw);
      setMsg({ ok: true, text: `Imported ${r.data.total_imported} user(s) — ${r.data.created} new, ${r.data.updated} updated, ${r.data.skipped} skipped.` });
    } catch (e) { setMsg({ ok: false, text: errText(e) }); } finally { setBusy(null); }
  };

  const testSignin = async () => {
    if (!probe.username || !probe.password) { setMsg({ ok: false, text: 'Enter a directory username and password to test sign-in.' }); return; }
    setBusy('signin'); setMsg(null);
    try {
      const r = await ssoApi.testLdapSignin(probe.username, probe.password);
      setMsg({ ok: r.data.ok, text: r.data.ok
        ? `Sign-in would succeed.${r.data.login_enabled ? '' : ' (Directory sign-in is currently OFF — tick the box and Save to allow it.)'}`
        : `Sign-in would fail: ${r.data.reason}` });
    } catch (e) { setMsg({ ok: false, text: errText(e) }); } finally { setBusy(null); setProbe((p) => ({ ...p, password: '' })); }
  };

  const field = (label: string, key: keyof LdapConfig, placeholder: string, required = false) => (
    <div>
      <label className="block text-xs font-medium text-slate-700 mb-1">
        {label}{required && <span className="text-rose-500 ml-0.5">*</span>}
      </label>
      <input value={(cfg[key] as string) || ''} onChange={(e) => set(key, e.target.value)}
        placeholder={placeholder} className={INPUT_CLS} />
    </div>
  );

  const busyAny = busy !== null;

  return (
    <ModalShell title="Active Directory / LDAP"
      subtitle="Import users from your on-prem directory. The bind password is used for Test / Sync and never stored."
      onClose={onClose}>
      <div className="flex-1 overflow-y-auto px-5 py-4 space-y-4">
        {field('LDAP server', 'ldap_server', 'ldap://dc01.bank.local:389', true)}
        {field('Base DN', 'ldap_base_dn', 'DC=bank,DC=local', true)}
        {field('Bind DN', 'ldap_bind_dn', 'CN=svc-ava,OU=Service,DC=bank,DC=local', true)}
        {field('User filter', 'ldap_user_filter', '(&(objectClass=user)(objectCategory=person))')}
        <div>
          <label className="block text-xs font-medium text-slate-700 mb-1">
            Bind password <span className="ml-1 text-[10px] font-normal text-slate-400">(used for Test / Sync, never stored)</span>
          </label>
          <input type="password" value={pw} onChange={(e) => setPw(e.target.value)} placeholder="••••••••" className={INPUT_CLS} />
        </div>
        <div className="rounded-lg border border-slate-200 p-3 space-y-3">
          <label className="flex items-start gap-2 text-sm text-slate-800">
            <input type="checkbox" className="mt-0.5" checked={!!cfg.ldap_login_enabled}
              onChange={(e) => setCfg((p) => ({ ...p, ldap_login_enabled: e.target.checked }))} />
            <span>
              Allow sign-in with directory (LDAP/AD) password
              <span className="block text-xs text-slate-500">
                Imported directory users sign in with their AD password (checked over TLS, never stored; AD&apos;s password policy applies).
                Local accounts, including admins, always keep their local password. Click Save to apply.
              </span>
            </span>
          </label>
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-[1fr_1fr_auto]">
            <input value={probe.username} onChange={(e) => setProbe((p) => ({ ...p, username: e.target.value }))}
              placeholder="Directory username or email" aria-label="Test sign-in username" className={INPUT_CLS} />
            <input type="password" value={probe.password} onChange={(e) => setProbe((p) => ({ ...p, password: e.target.value }))}
              placeholder="Their password" aria-label="Test sign-in password" autoComplete="off" className={INPUT_CLS} />
            <button type="button" onClick={testSignin} disabled={busyAny}
              className="inline-flex items-center justify-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50">
              {busy === 'signin' ? <Loader2 className="h-4 w-4 animate-spin" /> : <BookOpenCheck className="h-4 w-4" />} Test sign-in
            </button>
          </div>
        </div>
        <div className="rounded-lg border border-slate-200 p-3 space-y-3">
          <label className="flex items-start gap-2 text-sm text-slate-800">
            <input type="checkbox" className="mt-0.5" checked={!!cfg.ldap_jit_enabled}
              onChange={(e) => setCfg((p) => ({ ...p, ldap_jit_enabled: e.target.checked }))} />
            <span>
              Create the account on first LDAP sign-in
              <span className="block text-xs text-slate-500">
                How this works: when someone with no CAIVA account signs in with their work email (their userPrincipalName)
                and directory password, CAIVA checks the password against the directory, reads their own entry under the
                base DN, and creates their account with the directory email and name and the role below. It needs
                directory sign-in (above) on and the base DN set. Repeated wrong passwords for the same name (the password
                policy&apos;s lockout threshold) lock that name for the policy&apos;s lockout time. Every account it creates is written to the audit log; an email
                that already belongs to a local account is refused, never linked.
              </span>
            </span>
          </label>
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">Role for new accounts<span className="text-rose-500 ml-0.5">*</span></label>
              <select value={cfg.ldap_jit_role_id ?? ''} aria-label="Role for new directory accounts"
                onChange={(e) => setCfg((p) => ({ ...p, ldap_jit_role_id: e.target.value ? Number(e.target.value) : null }))}
                className={INPUT_CLS}>
                <option value="">Pick a role</option>
                {(roles || []).map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
              </select>
            </div>
            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">Only members of this group (optional)</label>
              <input value={cfg.ldap_jit_group_dn || ''} onChange={(e) => setCfg((p) => ({ ...p, ldap_jit_group_dn: e.target.value }))}
                placeholder="CN=CAIVA Users,OU=Groups,DC=bank,DC=local" className={INPUT_CLS} />
              <span className="mt-1 block text-[11px] text-slate-500">Members of nested groups count too. Blank = anyone in the base DN.</span>
            </div>
          </div>
        </div>
        {msg && (
          <div className={`flex items-start gap-1.5 text-xs ${msg.ok ? 'text-emerald-600' : 'text-rose-600'}`}>
            {msg.ok ? <CheckCircle className="h-3.5 w-3.5 mt-px shrink-0" /> : <AlertCircle className="h-3.5 w-3.5 mt-px shrink-0" />}
            <span>{msg.text}</span>
          </div>
        )}
      </div>
      <footer className="flex items-center justify-between gap-2 border-t border-slate-200 px-5 py-3">
        <div className="flex gap-2">
          <button type="button" onClick={test} disabled={busyAny}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50">
            {busy === 'test' ? <Loader2 className="h-4 w-4 animate-spin" /> : <BookOpenCheck className="h-4 w-4" />} Test
          </button>
          <button type="button" onClick={sync} disabled={busyAny}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50">
            {busy === 'sync' ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />} Sync users
          </button>
        </div>
        <div className="flex gap-2">
          <button type="button" onClick={onClose} disabled={busyAny}
            className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50">Cancel</button>
          <button type="button" onClick={save} disabled={busyAny}
            className="inline-flex items-center gap-2 rounded-lg bg-primary-600 px-4 py-2 text-sm font-medium text-[#0a0a0a] hover:bg-primary-700 disabled:opacity-50">
            {busy === 'save' ? <Loader2 className="h-4 w-4 animate-spin" /> : <CheckCircle className="h-4 w-4" />} Save
          </button>
        </div>
      </footer>
    </ModalShell>
  );
}
