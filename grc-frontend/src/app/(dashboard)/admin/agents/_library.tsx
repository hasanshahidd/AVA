'use client';

/**
 * Agent library, like the Connectors page: a card per agent you actually install — the Windows, Linux and macOS
 * agents, and an agent per product that has its own login (databases). Owner rule 2026-12-07: everything without a
 * login (browsers, office, chat, AI apps, VPN, remote access, security tools, web servers…) has no agent of its own;
 * the host's agent reads it, so it is listed once, under "Read by the host agent". A card opens its page: Install,
 * Dashboard and List. A "Not built yet" card never shows a command.
 *
 * Embedded (Track as asset -> Agent): `embed` opens the library on one software's
 * category with its card highlighted; picking a card hands it to the drawer, which
 * tracks the software and shows that agent's install command for the new asset.
 */
import { useEffect, useMemo, useState } from 'react';
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import {
  Search, X, Globe, MessagesSquare, Sparkles, FileText, MonitorSmartphone, ShieldCheck, Lock, Code2, Database,
  Server, Mail, Users, Boxes, Workflow, Activity, ArrowLeftRight, Archive, Cpu, Cloud, Briefcase,
} from 'lucide-react';
import { WindowsLogo, LinuxLogo, AppleLogo } from '@phosphor-icons/react';
import { Drill } from '@/components/interactive';
import SoftwareAgentInstall from '@/components/agents/SoftwareAgentInstall';
import { softwareAgentsApi, LEVEL_LABEL, type LibraryAgent, type AgentLevel } from '@/lib/interactive/softwareAgents';
import type { useToast } from '@/components/ui/ToastProvider';
import type { AgentRow } from '@/lib/interactive/cData';
import { InstallAgent } from './_install-os';

// no login: read by the Windows / Linux / macOS agent already on the machine, no agent of its own
const hostRead = (a: LibraryAgent) => a.read_by === 'host';

const CATEGORIES: { key: string; label: string; icon: typeof Globe }[] = [
  { key: 'os', label: 'Operating systems', icon: Cpu },
  { key: 'database', label: 'Databases', icon: Database },
  { key: 'web', label: 'Web and app servers', icon: Server },
  { key: 'browser', label: 'Browsers', icon: Globe },
  { key: 'communication', label: 'Communication and meetings', icon: MessagesSquare },
  { key: 'ai', label: 'AI apps', icon: Sparkles },
  { key: 'office', label: 'Office and productivity', icon: FileText },
  { key: 'remote', label: 'Remote access', icon: MonitorSmartphone },
  { key: 'vpn', label: 'VPN clients', icon: Lock },
  { key: 'security', label: 'Security tools', icon: ShieldCheck },
  { key: 'developer', label: 'Developer tools and runtimes', icon: Code2 },
  { key: 'mail', label: 'Mail servers', icon: Mail },
  { key: 'directory', label: 'Directory services', icon: Users },
  { key: 'collaboration', label: 'Collaboration servers', icon: Briefcase },
  { key: 'virtualization', label: 'Containers and virtualization', icon: Boxes },
  { key: 'messaging', label: 'Messaging and queues', icon: Workflow },
  { key: 'monitoring', label: 'Monitoring and backup agents', icon: Activity },
  { key: 'transfer', label: 'File transfer', icon: ArrowLeftRight },
  { key: 'utilities', label: 'Archivers and utilities', icon: Archive },
];
const CAT_LABEL = Object.fromEntries(CATEGORIES.map((c) => [c.key, c.label]));

// Brand-coloured monograms (no third-party logo files are bundled for these products).
const BRAND: Record<string, [string, string]> = {
  postgresql: ['Pg', '#336791'], mysql: ['My', '#00758F'], mariadb: ['Ma', '#003545'], mssql: ['SQL', '#A91D22'],
  apache: ['Ap', '#D22128'], nginx: ['Nx', '#009639'], iis: ['IIS', '#0078D4'], oracle: ['Or', '#C74634'],
  mongodb: ['Mo', '#13AA52'], redis: ['Rd', '#DC382D'], elasticsearch: ['Es', '#005571'], chrome: ['Ch', '#1A73E8'],
  edge: ['Ed', '#0C59A4'], firefox: ['Ff', '#E66000'], whatsapp: ['Wa', '#25D366'], teams: ['Tm', '#5059C9'],
  slack: ['Sl', '#4A154B'], zoom: ['Zm', '#0B5CFF'], claude: ['Cl', '#D97757'], chatgpt: ['AI', '#10A37F'],
  docker: ['Dk', '#2496ED'], kubernetes: ['K8', '#326CE5'], anydesk: ['Ad', '#EF443B'], teamviewer: ['Tv', '#0E8EE9'],
};

function Logo({ a, size = 36 }: { a: { key: string; name: string; category: string }; size?: number }) {
  const box = 'grid shrink-0 place-items-center rounded-lg border border-slate-200 bg-white';
  const st = { width: size, height: size };
  if (a.key === 'windows') return <div className={box} style={st}><WindowsLogo size={size * 0.55} weight="fill" color="#0078D4" /></div>;
  if (a.key === 'linux') return <div className={box} style={st}><LinuxLogo size={size * 0.6} weight="fill" color="#1F2937" /></div>;
  if (a.key === 'macos') return <div className={box} style={st}><AppleLogo size={size * 0.55} weight="fill" color="#1F2937" /></div>;
  if (['aws', 'azure', 'digitalocean', 'gcp'].includes(a.key)) return <div className={box} style={st}><Cloud size={size * 0.5} color="#005B96" /></div>;
  const [mono, color] = BRAND[a.key] ?? [a.name.replace(/[^A-Za-z0-9]/g, '').slice(0, 2), '#475569'];
  return <div className="grid shrink-0 place-items-center rounded-lg text-[11px] font-bold text-white" style={{ ...st, background: color }} aria-hidden>{mono}</div>;
}

const LEVEL_TONE: Record<AgentLevel, string> = {
  os: 'bg-emerald-50 text-emerald-700 border-emerald-200', full: 'bg-emerald-50 text-emerald-700 border-emerald-200',
  app: 'bg-sky-50 text-sky-700 border-sky-200', planned: 'bg-slate-100 text-slate-500 border-slate-200',
};
const OS_LABEL: Record<string, string> = { linux: 'Linux', windows: 'Windows', macos: 'macOS' };

// Cloud VMs run the Linux agent (one card, not four): only where you paste the command differs.
const CLOUD_VMS: [string, string][] = [
  ['AWS EC2', 'Run on the instance, or paste into its User data.'],
  ['Microsoft Azure VM', 'Run on the VM, or add it as a Custom Script Extension.'],
  ['Google Cloud VM', 'Run on the Compute Engine VM, or set it as a startup-script.'],
  ['DigitalOcean Droplet', 'Run on the Droplet, or paste into its User data (cloud-init).'],
];

type Props = {
  canManage?: boolean;
  toast?: ReturnType<typeof useToast>;
  /** installed agents for a library card, counted with the agents entity's own matcher */
  installed?: (key: string) => { n: number; lastSeen: string | null; rows?: AgentRow[] };
  /** inside the Track-as-asset drawer: open on this category, highlight this card, a click picks it */
  embed?: { category?: string | null; highlight?: string | null; picked?: string | null; onPick: (a: LibraryAgent) => void };
  /** the Agents page tabs: 'agents' = the cards to install, 'host' = what the host agent reads; unset = both */
  part?: 'agents' | 'host';
};

function ago(iso: string | null): string {
  if (!iso) return 'never';
  const s = Math.max(0, Math.floor((Date.now() - new Date(/[zZ]$|[+-]\d{2}:?\d{2}$/.test(iso) ? iso : `${iso}Z`).getTime()) / 1000));
  return s < 3600 ? `${Math.floor(s / 60)}m ago` : s < 86400 ? `${Math.floor(s / 3600)}h ago` : `${Math.floor(s / 86400)}d ago`;
}

export default function AgentLibrary({ canManage = false, toast, installed, embed, part }: Props) {
  const lib = useQuery({ queryKey: ['agent-library'], queryFn: softwareAgentsApi.library, staleTime: 60000 });
  const [q, setQ] = useState('');
  const [level, setLevel] = useState<'all' | 'built' | 'planned'>('all');
  const [open, setOpen] = useState<LibraryAgent | null>(null);
  const [onlyCat, setOnlyCat] = useState<string | null>(embed?.category ?? null);
  const all = useMemo(() => (lib.data?.agents ?? []).filter((a) => !hostRead(a) && (!embed || a.category !== 'os')), [lib.data, embed]);
  const matches = (a: LibraryAgent) => !q || `${a.name} ${a.key} ${CAT_LABEL[a.category] ?? ''} ${a.collects.join(' ')}`.toLowerCase().includes(q.toLowerCase());
  const shown = all.filter((a) => (level === 'all' || (level === 'planned' ? !a.built : a.built)) && (!onlyCat || a.category === onlyCat) && matches(a));
  const byHost = (lib.data?.agents ?? []).filter((a) => hostRead(a) && matches(a));
  const hi = embed?.picked ?? embed?.highlight ?? null;
  useEffect(() => {   // bring the highlighted card into view once the library has loaded
    if (!embed?.highlight || !lib.data) return;
    const t = window.setTimeout(() => document.querySelector(`[data-agent-card="${embed.highlight}"]`)?.scrollIntoView({ block: 'nearest' }), 150);
    return () => window.clearTimeout(t);
  }, [embed?.highlight, lib.data]);
  const libAll = (lib.data?.agents ?? []).filter((a) => !hostRead(a));
  const nHost = (lib.data?.agents ?? []).filter((a) => hostRead(a)).length;
  const cats = part === 'host' ? [] : CATEGORIES.filter((c) => shown.some((a) => a.category === c.key));
  const showHost = !embed && part !== 'agents';

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(null); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open]);

  return (
    <section className="space-y-3" data-agent-library>
      <div className="flex flex-wrap items-center gap-2 rounded-xl border border-slate-200 bg-white p-3 shadow-sm">
        {part === 'host' ? (
          <h2 className="mr-1 text-sm font-bold text-slate-900">Read by the host agent <span className="ml-1 text-xs font-medium text-slate-500" data-library-host-count={nHost}>{q ? `${byHost.length} of ${nHost}` : nHost} products</span></h2>
        ) : <>
        <h2 className="mr-1 text-sm font-bold text-slate-900">Agent library</h2>
        {([['all', `${libAll.length} agents`, 'text-slate-900'], ['built', `${libAll.filter((a) => a.built).length} ready to install`, 'text-emerald-700'],
          ['planned', `${libAll.filter((a) => !a.built).length} not built yet`, 'text-slate-500']] as const).map(([k, l, tone]) => (
          <button key={k} type="button" onClick={() => setLevel(k)} aria-pressed={level === k} data-library-level={k}
            title={k === 'all' ? 'Show every agent' : `Show only the agents ${l}`}
            className={`rounded-full border px-2.5 py-1 text-xs font-semibold transition ${level === k ? 'border-[#005B96] bg-[#E6F0F7]' : 'border-slate-200 hover:border-[#005B96]'} ${tone}`}>{l}</button>
        ))}
        {!embed && nHost > 0 && (part === 'agents' ? (
          <Link href="/agents?tab=host" className="text-xs font-semibold text-sky-700 hover:underline" data-library-host-count={nHost}>
            + {nHost} products read by the host agent
          </Link>
        ) : (
          <button type="button" className="text-xs font-semibold text-sky-700 hover:underline" data-library-host-count={nHost}
            onClick={() => document.querySelector('[data-library-host-read]')?.scrollIntoView({ behavior: 'smooth', block: 'start' })}>
            + {nHost} products read by the host agent
          </button>
        ))}
        {embed ? (
          onlyCat ? (
            <span className="text-xs text-slate-600" data-library-only={onlyCat}>Showing {CAT_LABEL[onlyCat] ?? onlyCat} ·{' '}
              <button type="button" className="font-semibold text-[#005B96] hover:underline" onClick={() => setOnlyCat(null)}>Show all categories</button></span>
          ) : embed.category ? (
            <button type="button" className="text-xs font-semibold text-[#005B96] hover:underline" onClick={() => setOnlyCat(embed.category ?? null)}>Back to {CAT_LABEL[embed.category] ?? embed.category}</button>
          ) : null
        ) : <span className="text-xs text-slate-500">in {CATEGORIES.filter((c) => libAll.some((a) => a.category === c.key)).length} categories</span>}
        </>}
        <div className="relative ml-auto w-72 max-w-full">
          <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-400" />
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder={part === 'host' ? 'Find a product: Chrome, Zoom, VPN…' : 'Find an agent: PostgreSQL, Chrome, VPN…'} aria-label={part === 'host' ? 'Find a product' : 'Find an agent'}
            className="w-full rounded-lg border border-slate-300 py-1.5 pl-8 pr-2 text-xs focus:border-[#005B96] focus:outline-none" data-library-search />
        </div>
      </div>
      {lib.isError && <div className="rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs text-rose-700">The agent library could not be loaded. <button className="font-semibold underline" onClick={() => lib.refetch()}>Retry</button></div>}
      {lib.isLoading && <div className="grid grid-cols-2 gap-2 lg:grid-cols-4">{Array.from({ length: 8 }).map((_, i) => <div key={i} className="h-28 animate-pulse rounded-xl bg-slate-100" />)}</div>}
      {lib.data && part !== 'host' && shown.length === 0 && <div className="rounded-lg border border-slate-200 bg-white p-6 text-center text-xs text-slate-500">No agent matches. <button className="font-semibold text-[#005B96] underline" onClick={() => { setQ(''); setLevel('all'); }}>Clear filters</button></div>}
      {cats.map((c) => {
        const Icon = c.icon;
        const items = shown.filter((a) => a.category === c.key);
        return (
          <div key={c.key} className="space-y-1.5" data-library-category={c.key}>
            <div className="flex items-center gap-2">
              <Icon className="h-4 w-4 text-slate-500" />
              <h3 className="text-xs font-bold uppercase tracking-wide text-slate-700">{c.label}</h3>
              <span className="text-xs text-slate-400">{items.length}</span>
            </div>
            <div className={`grid grid-cols-1 items-stretch gap-2 sm:grid-cols-2 ${embed ? '' : 'lg:grid-cols-4'}`}>
              {items.map((a) => <Card key={a.key} a={a} installed={installed} on={a.key === hi} onOpen={() => (embed ? embed.onPick(a) : setOpen(a))} />)}
            </div>
          </div>
        );
      })}
      {showHost && part === 'host' && lib.data && byHost.length === 0 && <div className="rounded-lg border border-slate-200 bg-white p-6 text-center text-xs text-slate-500">No product matches. <button className="font-semibold text-[#005B96] underline" onClick={() => setQ('')}>Clear search</button></div>}
      {showHost && byHost.length > 0 && (part === 'host' || level !== 'planned') && !onlyCat && (
        <div className="space-y-2 rounded-xl border border-sky-100 bg-sky-50/40 p-3" data-library-host-read>
          <div className="flex flex-wrap items-baseline gap-2">
            {part !== 'host' && <>   {/* on its own tab the bar above already carries the title and count */}
              <h3 className="text-xs font-bold uppercase tracking-wide text-slate-700">Read by the host agent</h3>
              <span className="text-xs text-slate-400">{byHost.length}</span>
            </>}
            <p className="m-0 basis-full text-[11.5px] text-slate-600">
              No login and no agent of their own: the Windows, Linux or macOS agent already on the machine reads each of these every hour
              (and the credentialed scan reads them the same way). They show under their host in the inventory, and count only once tracked as an asset.
            </p>
          </div>
          {CATEGORIES.filter((c) => byHost.some((a) => a.category === c.key)).map((c) => (
            <div key={c.key} className="flex flex-wrap items-center gap-1.5" data-host-read-category={c.key}>
              <span className="w-44 shrink-0 text-[11px] font-semibold text-slate-500">{c.label}</span>
              {byHost.filter((a) => a.category === c.key).map((a) => (
                <button key={a.key} type="button" onClick={() => setOpen(a)} data-host-read={a.key} title={a.built ? `What the host agent reads for ${a.name}` : `${a.name}: the host agent's recipe for it is not built yet`}
                  className={`rounded-full border px-2 py-0.5 text-[11px] font-medium hover:border-[#005B96] hover:text-[#005B96] ${a.built ? 'border-slate-200 bg-white text-slate-700' : 'border-dashed border-slate-300 bg-slate-50 text-slate-400'}`}>
                  {a.name}{a.built ? '' : ' · not built yet'}</button>
              ))}
            </div>
          ))}
        </div>
      )}
      {open && !embed && (
        <AgentPanel a={open} onClose={() => setOpen(null)} canManage={canManage} toast={toast} installed={installed} />
      )}
    </section>
  );
}

const TABS = [['install', 'Install'], ['dashboard', 'Dashboard'], ['list', 'List']] as const;

/** One agent's own page, like a connector's: Install, Dashboard (how many, online, versions) and List (each one). A
 * product read by the host agent has no install of its own: its page says what the host agent reads for it. */
function AgentPanel({ a: open, onClose, canManage, toast, installed }: { a: LibraryAgent; onClose: () => void } & Pick<Props, 'canManage' | 'toast' | 'installed'>) {
  const [tab, setTab] = useState<(typeof TABS)[number][0]>('install');
  const host = hostRead(open);
  const inst = !host && installed ? installed(open.key) : null;
  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-slate-900/30 backdrop-blur-sm" onClick={onClose} data-agent-panel={open.key}>
      <aside className="flex h-full w-[600px] max-w-full flex-col overflow-y-auto bg-white shadow-2xl" onClick={(e) => e.stopPropagation()} role="dialog" aria-label={host ? open.name : `${open.name} agent`}>
        <div className="flex items-start gap-3 border-b border-slate-200 bg-slate-50 px-5 py-4">
          <Logo a={open} size={44} />
          <div className="min-w-0 flex-1">
            <div className="text-base font-bold text-slate-900">{host ? open.name : `${open.name} agent`}</div>
            <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-[11px] text-slate-600">
              <span className={`rounded-full border px-1.5 py-0.5 font-semibold ${LEVEL_TONE[open.level]}`}>{LEVEL_LABEL[open.level]}</span>
              <span>{CAT_LABEL[open.category]}</span>
              {open.version && !host && <span>· v{open.version}</span>}
            </div>
          </div>
          <button type="button" onClick={onClose} aria-label="Close" className="rounded p-1 text-slate-500 hover:bg-slate-200"><X className="h-4 w-4" /></button>
        </div>
        {inst && (
          <div className="flex gap-5 border-b border-slate-200 px-5" role="tablist">
            {TABS.map(([k, l]) => (
              <button key={k} type="button" role="tab" aria-selected={tab === k} onClick={() => setTab(k)} data-agent-tab={k}
                className={`-mb-px border-b-2 py-2 text-[12.5px] ${tab === k ? 'border-[#005B96] font-semibold text-[#014A81]' : 'border-transparent font-medium text-slate-500 hover:text-slate-900'}`}>
                {l}{k === 'list' ? ` (${inst.n})` : ''}
              </button>
            ))}
          </div>
        )}
        <div className="space-y-4 px-5 py-4">
          {(!inst || tab === 'install') && (
            <>
              <div className="rounded-lg border border-slate-200 p-3">
                <div className="mb-1.5 text-xs font-bold text-slate-900">{host ? 'What the host agent reads for it' : 'What it collects'}</div>
                <ul className="list-disc space-y-1 pl-4 text-xs text-slate-700">{open.collects.map((x) => <li key={x}>{x}</li>)}</ul>
                {open.cis && <div className="mt-2 text-[11px] text-slate-500">CIS: {open.cis}</div>}
              </div>
              <div className="rounded-lg border border-slate-200 p-3">
                <div className="mb-2 text-xs font-bold text-slate-900">Install</div>
                {host && !open.built ? (
                  <p className="text-xs text-slate-600" data-install-host-planned>
                    Nothing to install: {open.name} needs no login, so the {open.os.map((o) => OS_LABEL[o] ?? o).join(' or ')} agent on that machine will read it. Its recipe is not built yet, so for now only its name and version show, from the host&apos;s installed-software list.
                  </p>
                ) : host ? (
                  <p className="text-xs text-slate-600" data-install-host>
                    Nothing to install: {open.name} needs no login, so the {open.os.map((o) => OS_LABEL[o] ?? o).join(' or ')} agent already on that machine reads it every hour,
                    and the credentialed scan reads it on machines without the agent. It shows under its host in the inventory; use Track as asset there to count it.
                  </p>
                ) : !open.built ? (
                  <p className="text-xs text-slate-600" data-install-none>This agent is not built yet, so there is no install command. Track the software agentless (credentials) for now.</p>
                ) : open.category === 'os' ? (
                  <>
                    <InstallAgent os={open.os[0] as 'windows' | 'linux' | 'macos'} canManage={!!canManage} toast={toast!} />
                    {open.key === 'linux' && (
                      <div className="mt-3 rounded-lg bg-slate-50 p-2.5" data-linux-cloud-vms>
                        <div className="mb-1 text-[11.5px] font-bold text-slate-800">On a cloud VM: the same Linux agent</div>
                        <ul className="space-y-0.5 text-[11.5px] text-slate-600">{CLOUD_VMS.map(([n, h]) => <li key={n}><span className="font-semibold text-slate-700">{n}:</span> {h}</li>)}</ul>
                      </div>
                    )}
                  </>
                ) : !canManage || !toast ? (
                  <p className="text-xs text-amber-800">You need the compliance:agents:manage permission to install agents.</p>
                ) : (
                  <SoftwareAgentInstall softwareKey={open.key} />
                )}
              </div>
            </>
          )}
          {inst && tab === 'dashboard' && <AgentDashboard a={open} rows={inst.rows ?? []} />}
          {inst && tab === 'list' && <AgentList rows={inst.rows ?? []} />}
        </div>
      </aside>
    </div>
  );
}

function AgentDashboard({ a, rows }: { a: LibraryAgent; rows: AgentRow[] }) {
  const tile = (l: string, n: number, f: Record<string, string>, tone = 'text-slate-900') => (
    <Drill key={l} as="div" entity="agents" filters={{ library: a.key, installed: '1', ...f }} count={n} label={`${a.name}: ${l}`} variant="cell"
      className="cursor-pointer rounded-lg border border-slate-200 px-3 py-2 hover:border-[#005B96]">
      <div className={`text-lg font-semibold leading-none tabular-nums ${tone}`}>{n}</div>
      <div className="mt-1 text-[10.5px] font-medium text-slate-500">{l}</div>
    </Drill>
  );
  const versions = Array.from(new Set(rows.map((r) => r.agent_version || 'not reported'))).sort().reverse();
  const os = Array.from(new Set(rows.map((r) => r.os_family || 'not reported'))).sort();
  return (
    <div className="space-y-3" data-agent-dashboard={a.key}>
      <div className="grid grid-cols-4 gap-2">
        {tile('Installed', rows.length, {})}
        {tile('Online', rows.filter((r) => r.state === 'active').length, { state: 'active' }, 'text-emerald-700')}
        {tile('Stale', rows.filter((r) => r.state === 'stale').length, { state: 'stale' }, 'text-amber-700')}
        {tile('Never reported', rows.filter((r) => r.never_reported).length, { never_reported: '1' }, 'text-rose-700')}
      </div>
      <div className="grid grid-cols-2 gap-2 text-xs">
        <div className="rounded-lg border border-slate-200 p-3">
          <div className="mb-1.5 font-bold text-slate-900">By version</div>
          {versions.length ? versions.map((v) => <div key={v} className="flex justify-between py-0.5"><span className="text-slate-600">{v === 'not reported' ? v : `v${v}`}{v === a.version ? ' (current)' : ''}</span><span className="font-semibold tabular-nums">{rows.filter((r) => (r.agent_version || 'not reported') === v).length}</span></div>) : <span className="text-slate-400">None installed yet.</span>}
        </div>
        <div className="rounded-lg border border-slate-200 p-3">
          <div className="mb-1.5 font-bold text-slate-900">By operating system</div>
          {os.length ? os.map((o) => <div key={o} className="flex justify-between py-0.5"><span className="text-slate-600">{OS_LABEL[o] ?? o}</span><span className="font-semibold tabular-nums">{rows.filter((r) => (r.os_family || 'not reported') === o).length}</span></div>) : <span className="text-slate-400">None installed yet.</span>}
        </div>
      </div>
    </div>
  );
}

function AgentList({ rows }: { rows: AgentRow[] }) {
  if (!rows.length) return <p className="text-xs text-slate-500" data-agent-list-empty>None installed yet. Use the Install tab.</p>;
  return (
    <table className="w-full text-xs" data-agent-list>
      <thead className="text-left text-[10.5px] uppercase tracking-wide text-slate-500">
        <tr><th className="py-1.5">Host</th><th>Version</th><th>Status</th><th>Last heartbeat</th></tr>
      </thead>
      <tbody className="divide-y divide-slate-100">
        {rows.map((r) => (
          <tr key={r.id}>
            <td className="py-1.5 pr-2">
              {r.asset_id ? <a href={`/assets/${r.asset_id}`} className="font-semibold text-[#005B96] hover:underline">{r.hostname || r.agent_name}</a> : <span className="font-semibold">{r.hostname || r.agent_name}</span>}
              {r.ip_address && <span className="ml-1 text-slate-400">{r.ip_address}</span>}
            </td>
            <td>{r.agent_version ? `v${r.agent_version}` : '—'}</td>
            <td className={r.state === 'active' ? 'text-emerald-700' : r.state === 'stale' ? 'text-amber-700' : 'text-slate-500'}>{r.state}</td>
            <td className="text-slate-500">{ago(r.last_heartbeat_at)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function InstalledCount({ a, installed, big }: { a: LibraryAgent; installed: Props['installed']; big?: boolean }) {
  if (!installed) return null;
  const { n, lastSeen } = installed(a.key);
  return (
    <span className={`inline-flex items-center gap-1 ${big ? 'mt-1 text-xs' : 'text-[11px]'} text-slate-600`} onClick={(e) => e.stopPropagation()}>
      <Drill entity="agents" filters={{ library: a.key, installed: '1' }} count={n} label={`${a.name} agents installed`} variant="text" as="span"
        className="font-semibold text-slate-900">{n}</Drill>
      <span>installed{n ? ` · last seen ${ago(lastSeen)}` : ''}</span>
    </span>
  );
}

function Card({ a, installed, onOpen, on }: { a: LibraryAgent; installed: Props['installed']; onOpen: () => void; on?: boolean }) {
  return (
    <div role="button" tabIndex={0} onClick={onOpen} onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onOpen(); } }}
      data-agent-card={a.key} data-agent-level={a.level} data-agent-on={on || undefined} aria-pressed={on || undefined}
      aria-label={`${a.name}: ${LEVEL_LABEL[a.level]}. Open details${a.built ? ' and install' : ''}.`}
      className={`group flex cursor-pointer flex-col rounded-xl border bg-white p-3 transition hover:border-[#005B96] hover:shadow-sm focus:outline-none focus:ring-2 focus:ring-[#005B96]/40 ${on ? 'border-[#005B96] ring-2 ring-[#005B96]/30' : a.built ? 'border-slate-200' : 'border-dashed border-slate-200 bg-slate-50/50'}`}>
      <div className="flex items-start gap-2.5">
        <Logo a={a} />
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-1.5">
            <h4 className="truncate text-[13px] font-bold text-slate-900" title={a.name}>{a.name}</h4>
          </div>
          <span className={`mt-0.5 inline-block rounded-full border px-1.5 py-px text-[10px] font-semibold ${LEVEL_TONE[a.level]}`}>{LEVEL_LABEL[a.level]}</span>
        </div>
      </div>
      <p className="mt-2 line-clamp-2 text-[11px] leading-snug text-slate-600">{a.collects[0]}</p>
      {a.key === 'linux' && <p className="mt-1 text-[10.5px] text-slate-500" data-linux-cloud-note>Also for cloud VMs: AWS, Azure, Google Cloud, DigitalOcean</p>}
      <div className="mt-auto flex items-center justify-between gap-2 pt-2 text-[10.5px] text-slate-500">
        <span>{a.os.map((o) => OS_LABEL[o] ?? o).join(' · ')}{a.version ? ` · v${a.version}` : ''}</span>
        {a.built && <InstalledCount a={a} installed={installed} />}
      </div>
    </div>
  );
}
