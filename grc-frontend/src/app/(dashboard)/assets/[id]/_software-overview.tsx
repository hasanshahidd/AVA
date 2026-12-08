'use client';

/**
 * The Overview of a SOFTWARE asset (tracked from a host). A software asset is not hardware: none of the host's
 * hardware / network / security telemetry is shown as its own; a "Runs on" card links to the host, where it stays.
 * Pages follow the kind of software (GET /assets/{id}/software-profile -> kind):
 *   database   engine & instance · databases · users & roles · security settings · backups
 *   web        server · sites & bindings · modules · TLS & headers
 *   browser    version & updates · extensions · managed policies
 *   app        version & publisher · startup & updates · listening ports   (communication, AI, remote access, VPN…)
 *   developer  version & install path
 *   generic    version, publisher, install path
 * Every section shows the data a path collected (its CAIVA agent's report, its login's inventory, the scan without a
 * login, the host's installed-software list); with nothing collected it says how to get it, with the button to do it.
 */
import { useState } from 'react';
import Link from 'next/link';
import { useQueryClient } from '@tanstack/react-query';
import { SoftwareSetupDrawer } from '@/components/assets/SoftwareSetupDrawer';
import { SoftwareAgentPanel } from '@/components/assets/SoftwareAgentPanel';
import { Card, Row, MONO } from './_telemetry-cards';
import { signerName } from './_overview-map';

/* eslint-disable @typescript-eslint/no-explicit-any */
export type SoftwareProfile = {
  is_software: boolean; asset_id: number; name: string; software_key?: string | null; benchmark?: string | null; kind: 'database' | 'web' | 'browser' | 'app' | 'developer' | 'generic';
  label: string; needs_login: boolean; library: { key: string; name: string; category: string; level?: string; built: boolean } | null;
  runs_on: { id: number; name: string; ip?: string | null; os?: string | null };
  version?: string | null; version_from?: string | null; publisher?: string | null; install_path?: string | null;
  agent: { id: number; status: string; reported_at?: string | null; last_heartbeat_at?: string | null } | null;
  login: { connection_id: number; name: string; type: string; via_host?: boolean } | null;
  awaiting_login: boolean; scan: { status?: string; scanned_at?: string } | null; inventory?: Record<string, any>;
  /** once agent-backed: its CIS scan (started with N rules, or why not) and its vulnerability check */
  checks?: { cis?: { at?: string; rules?: number | null; reason?: string | null } | null;
            vuln?: { status: string; findings?: number | null; started_at?: string | null; finished_at?: string | null } | null };
  /** the host's in-depth read of this program (agent 1.3.6+ / credentialed scan: agent/details/*) and AI Discovery's facts */
  deep?: Deep | null;
};
type Folder = { path: string; kind: string; entries?: number | null; items?: { name: string; dir?: boolean; size_kb?: number; modified?: string }[];
  configs?: { file: string; size_kb?: number | null; modified?: string; text?: string }[] };
export type Deep = {
  read_at?: string | null; via?: string | null; install?: Record<string, string>; icon?: string | null;
  files?: any[]; running?: any[]; ports?: number[]; services?: any[]; autostart?: any[]; tasks?: any[]; file_types?: string[]; folders?: Folder[];
  ai?: { row_id?: number; category?: string; running?: boolean | null; listen?: any[]; models?: any[]; mcp_servers?: any[]; users?: string[];
    risk?: number | string | null; approval?: { status?: string } | null } | null;
};

type Section = { title: string; keys?: string[]; rows?: [string, any][]; empty: 'login' | 'agent' | 'none' | 'deep'; note?: string;
  blocks?: [string, any][]; folders?: Folder[] };
type Page = { key: string; label: string; sections: Section[] };

const sec = (pp: any, k: string) => {
  const v = pp?.[k];
  if (v == null) return null;
  return v && typeof v === 'object' && 'status' in v && ('data' in v || 'note' in v) ? v : { status: 'discovered', data: v };
};
const has = (v: any) => v != null && v !== '' && !(Array.isArray(v) && !v.length) && !(typeof v === 'object' && !Array.isArray(v) && !Object.keys(v).length);
const pick = (o: any, keys: string[]) => Object.fromEntries(Object.entries(o || {}).filter(([k]) => keys.some((x) => k.toLowerCase().includes(x))));

/** the pages for one software asset: its kind's pages, then what the host read of it in depth (and AI facts) */
export function softwarePages(p: SoftwareProfile, pp: any): Page[] {
  const deep = deepPages(p);
  // not tracked and it needs a login: what the host could read without one comes first
  return !p.asset_id && p.needs_login ? [...deep, ...kindPages(p, pp)] : [...kindPages(p, pp), ...deep];
}

const yes = (v: any) => (v == null ? null : v ? 'yes' : 'no');
/** Generic for every program (agent/details/*): install facts, files and signature, what runs, startup, file types, folders */
function deepPages(p: SoftwareProfile): Page[] {
  const d = p.deep;
  if (!d) return [];
  const pages: Page[] = [];
  const ai = d.ai;
  if (ai) {
    pages.push({ key: 'ai', label: 'AI', sections: [
      { title: 'What AI Discovery found', empty: 'deep', rows: [
        ['Category', ai.category], ['Running', yes(ai.running)], ['Users', (ai.users || []).join(', ')],
        ['Approval', ai.approval?.status], ['Risk', ai.risk],
      ], blocks: [['listening', ai.listen], ['local models', ai.models], ['MCP servers', ai.mcp_servers]] },
    ] });
  }
  if (d.install && Object.keys(d.install).length) {
    pages.push({ key: 'install', label: 'Install', sections: [{ title: 'How it is installed', empty: 'deep', rows: Object.entries(d.install) }] });
  }
  if (d.files?.length) pages.push({ key: 'files', label: 'Files & signature', sections: [{ title: 'Its executables', empty: 'deep', blocks: [['files', d.files]] }] });
  pages.push({ key: 'activity', label: 'Running & ports', sections: [
    { title: 'Running now', empty: 'deep', rows: [['Running', d.running?.length ? `yes, ${d.running.length} process${d.running.length > 1 ? 'es' : ''}` : 'no'],
      ['Listening ports', d.ports?.length ? d.ports.join(', ') : 'none']], blocks: [['processes', d.running]] },
    ...(d.services?.length ? [{ title: 'Its services', empty: 'deep' as const, blocks: [['services', d.services]] as [string, any][] }] : []),
  ] });
  if (d.autostart?.length || d.tasks?.length) {
    pages.push({ key: 'autostart', label: 'Startup & tasks', sections: [{ title: 'Starts automatically', empty: 'deep',
      blocks: [['startup entries', d.autostart], ['scheduled tasks', d.tasks]] }] });
  }
  if (d.file_types?.length) pages.push({ key: 'types', label: 'File types', sections: [{ title: 'File types it opens', empty: 'deep', blocks: [['file types', d.file_types]] }] });
  if (d.folders?.length) {
    pages.push({ key: 'folders', label: 'Files & folders', sections: [{ title: 'Its folders and config files', empty: 'deep', folders: d.folders,
      note: 'Config files only (never user documents); every password, token and key in them is replaced by *** on the host before it is sent.' }] });
  }
  return pages;
}

function kindPages(p: SoftwareProfile, pp: any): Page[] {
  const summ = pp?.summary?.data || {};
  const swa = pp?.software_agent || {};
  const inv = p.inventory || {};
  const verRows: [string, any][] = [
    ['Version', p.version ? `${p.version}${p.version_from ? ` (from ${p.version_from})` : ''}` : null],
    ['Publisher', p.publisher], ['Install path', p.install_path],
  ];
  const settings = sec(pp, 'settings')?.data || sec(pp, 'variables')?.data || sec(pp, 'configuration')?.data || {};
  if (p.kind === 'database') {
    return [
      { key: 'engine', label: 'Engine & instance', sections: [
        { title: 'Engine & instance', empty: 'login', rows: [
          ['Engine', pp?.engine?.data ?? pp?.engine ?? p.library?.name ?? p.name], ...verRows.slice(0, 1),
          ['Edition', swa.edition || sec(pp, 'edition')?.data], ['Connected database', pp?.connected_database],
          ['Port', pp?.port ?? swa.ports?.[0] ?? inv.listen_port], ['Service', [inv.service_name, inv.service_state, inv.service_account].filter(Boolean).join(' · ') || null],
          ['Listens on every address', pp?.publicly_listening == null ? null : pp.publicly_listening ? 'yes' : 'no'],
          ['CIS benchmark', p.benchmark ? `${p.benchmark} (results on the Compliance tab)` : 'none in the library for this product'],
        ] },
        { title: 'Instance', keys: ['instance', 'connection', 'replication'], empty: 'login' },
      ] },
      { key: 'databases', label: 'Databases', sections: [{ title: 'Databases', keys: ['databases', 'schemas', 'objects'], empty: 'login' }] },
      { key: 'access', label: 'Users & roles', sections: [{ title: 'Users and roles', keys: ['roles', 'users', 'logins'], empty: 'login' }] },
      { key: 'dbsecurity', label: 'Security settings', sections: [
        { title: 'TLS, authentication and logging', empty: 'login', rows: [
          ['TLS', pp?.ssl_enabled == null ? (settings.ssl ?? settings.have_ssl ?? null) : pp.ssl_enabled ? 'on' : 'off'],
          ...Object.entries(pick(settings, ['password', 'auth', 'log_', 'audit', 'ssl_', 'require_secure'])).slice(0, 14) as [string, any][],
        ] },
        { title: 'Access rules', keys: ['hba_rules', 'audits'], empty: 'login' },
        { title: 'Extensions and plugins', keys: ['extensions', 'plugins', 'foreign_data_wrappers'], empty: 'login' },
      ] },
      { key: 'backups', label: 'Backups', sections: [{ title: 'Backups', keys: ['backups'], empty: 'none',
        note: 'CAIVA does not collect backup status yet. Record it in Attachments or Notes.' }] },
    ];
  }
  if (p.kind === 'web') {
    return [
      { key: 'server', label: 'Server', sections: [
        { title: 'Server', empty: 'agent', rows: [...verRows, ['Ports', (swa.ports || []).join(', ') || inv.listen_port || null],
          ['Service', [inv.service_name, inv.service_state].filter(Boolean).join(' · ') || null],
          ['CIS benchmark', p.benchmark ? `${p.benchmark} (results on the Compliance tab)` : 'none in the library for this product']] },
        { title: 'Instance', keys: ['instance', 'limits'], empty: 'agent' },
      ] },
      { key: 'sites', label: 'Sites & bindings', sections: [{ title: 'Sites, virtual hosts and bindings', keys: ['sites', 'listen', 'app_pools', 'vhosts'], empty: 'agent' }] },
      { key: 'modules', label: 'Modules', sections: [{ title: 'Modules', keys: ['modules'], empty: 'agent' }] },
      { key: 'tls', label: 'TLS & headers', sections: [
        { title: 'TLS', keys: ['tls'], empty: 'agent' },
        { title: 'Headers and settings', keys: ['headers', 'settings', 'logging', 'directory_listing'], empty: 'agent' },
      ] },
    ];
  }
  const appRows: [string, any][] = [...verRows,
    ['Signature', [summ.signature, signerName(summ.signed_by)].filter(Boolean).join(' · ') || null]];
  const updates: [string, any][] = [['Auto-update', summ.auto_update], ['Running now', summ.running == null ? null : summ.running ? 'yes' : 'no'],
    ['Starts at boot', summ.starts_at_boot == null ? null : summ.starts_at_boot ? 'yes' : 'no']];
  if (p.kind === 'browser') {
    return [
      { key: 'updates', label: 'Version & updates', sections: [{ title: 'Version and updates', empty: 'agent', rows: [...appRows, ...updates] }] },
      { key: 'extensions', label: 'Extensions', sections: [{ title: 'Installed extensions', keys: ['extensions'], empty: 'agent' }] },
      { key: 'policies', label: 'Managed policies', sections: [{ title: 'Managed policies', keys: ['policies'], empty: 'agent' }] },
    ];
  }
  if (p.kind === 'app') {
    return [
      { key: 'app', label: 'Version & publisher', sections: [{ title: 'Version and publisher', empty: 'agent', rows: appRows }] },
      { key: 'startup', label: 'Startup & updates', sections: [
        { title: 'Startup and updates', empty: 'agent', rows: updates },
        { title: 'Starts with', keys: ['autostart', 'update_tasks', 'services'], empty: 'agent' },
      ] },
      { key: 'ports', label: 'Listening ports', sections: [{ title: 'Listening ports', empty: 'agent', rows: [
        ['Listening ports', Array.isArray(summ.listening_ports) ? (summ.listening_ports.join(', ') || 'none (it is not listening)') : (swa.ports || []).join(', ') || null]] }] },
    ];
  }
  return [{ key: 'app', label: p.kind === 'developer' ? 'Version & install path' : 'Version & publisher',
    sections: [{ title: p.kind === 'developer' ? 'Version and install path' : 'Version, publisher and install path', empty: 'agent', rows: appRows }] }];
}

/** a program's folders: what sits in each, and its config files (secrets masked on the host) to open */
function Folders({ v, note }: { v: Folder[]; note?: string }) {
  return (
    <div className="space-y-2.5" data-software-folders={v.length}>
      {note && <p className="m-0 text-[11.5px] text-[#6b7787]">{note}</p>}
      {v.map((f) => (
        <div key={f.path} className="rounded-lg border border-[#eef1f3] px-3 py-2">
          <p className={`m-0 text-[12px] font-semibold text-[#0f1f2b] ${MONO} break-all`}>{f.path}</p>
          <p className="m-0 text-[11px] text-[#8a95a1]">{f.kind === 'install' ? 'install folder' : f.kind === 'config' ? 'configuration' : 'data folder'}{f.entries != null ? ` · ${f.entries} item${f.entries === 1 ? '' : 's'}` : ''}</p>
          {!!f.items?.length && (
            <div className="mt-1.5 flex flex-wrap gap-1">{f.items.slice(0, 25).map((i) => (
              <span key={i.name} className={`rounded border border-[#e3e8ec] bg-white px-1.5 py-0.5 text-[11px] ${MONO}`} title={[i.size_kb != null && !i.dir ? `${i.size_kb} KB` : null, i.modified].filter(Boolean).join(' · ')}>{i.dir ? `${i.name}/` : i.name}</span>
            ))}</div>
          )}
          {(f.configs || []).map((c) => (
            <details key={c.file} className="mt-1.5">
              <summary className="cursor-pointer text-[12px] font-semibold text-[#005B96]">{c.file}<span className="font-normal text-[#8a95a1]">{[c.size_kb != null ? ` · ${c.size_kb} KB` : null, c.modified ? ` · ${c.modified}` : null].join('')}{c.text ? '' : ' · listed, not read'}</span></summary>
              {c.text && <pre className={`m-0 mt-1 max-h-[320px] overflow-auto whitespace-pre-wrap rounded bg-[#F7F9FA] p-2 text-[11px] text-[#0f1f2b] ${MONO}`}>{c.text}</pre>}
            </details>
          ))}
        </div>
      ))}
    </div>
  );
}

function Value({ v }: { v: any }) {
  if (!Array.isArray(v)) {
    if (v && typeof v === 'object') return <div>{Object.entries(v).filter(([, x]) => has(x)).slice(0, 40).map(([k, x]) => <Row key={k} label={k.replace(/_/g, ' ')} value={typeof x === 'object' ? JSON.stringify(x) : String(x)} />)}</div>;
    return <Row label="value" value={String(v)} />;
  }
  if (!v.length) return null;
  if (typeof v[0] !== 'object') return <div className="flex flex-wrap gap-1">{v.slice(0, 80).map((x, i) => <span key={i} className={`rounded border border-[#e3e8ec] bg-white px-1.5 py-0.5 text-[11px] ${MONO}`}>{String(x)}</span>)}</div>;
  const cols = Array.from(new Set(v.slice(0, 20).flatMap((r: any) => Object.keys(r || {})))).filter((c) => !String(c).startsWith('_')).slice(0, 6);
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-[11.5px]">
        <thead><tr className="text-left text-[10.5px] uppercase tracking-[.04em] text-[#8a95a1]">{cols.map((c) => <th key={c} className="py-1 pr-3 font-semibold">{String(c).replace(/_/g, ' ')}</th>)}</tr></thead>
        <tbody>{v.slice(0, 60).map((r: any, i: number) => (
          <tr key={i} className="border-t border-[#f0f3f5]">{cols.map((c) => <td key={c} className="max-w-[260px] truncate py-1 pr-3 text-[#0f1f2b]" title={String(r?.[c] ?? '')}>{r?.[c] == null ? '' : typeof r[c] === 'object' ? JSON.stringify(r[c]) : String(r[c])}</td>)}</tr>
        ))}</tbody>
      </table>
      {v.length > 60 && <p className="m-0 mt-1 text-[11px] text-[#8a95a1]">{v.length - 60} more not shown.</p>}
    </div>
  );
}

/** What the database login must be allowed to do, per engine: why a connected agent's login still cannot read a part. */
const engineOf = (p: SoftwareProfile) => `${p.software_key ?? ''} ${p.name}`.toLowerCase();
function rightsNeeded(p: SoftwareProfile): string {
  const e = engineOf(p);
  if (/postgres/.test(e)) return 'a role with pg_read_all_settings (or pg_monitor) for settings, and superuser for the access rules (pg_hba.conf)';
  if (/mysql|mariadb/.test(e)) return 'a user with PROCESS and SELECT on the mysql system schema';
  if (/mssql|sql server/.test(e)) return 'a login with VIEW SERVER STATE and VIEW ANY DEFINITION';
  if (/oracle/.test(e)) return 'a user with SELECT_CATALOG_ROLE';
  return 'more rights than the login it has';
}
/** A collector error ("ERROR: permission denied for view pg_hba_file_rules") in plain words; other errors in full. */
export function plainNote(note: string, p: SoftwareProfile): string {
  if (/permission denied|must be superuser|insufficient privilege|access denied|not authori[sz]ed/i.test(note)) {
    return `the agent's login is not allowed to read this. It needs ${rightsNeeded(p)} (set it in the agent's local.json on the server).`;
  }
  return note.replace(/^(ERROR|FATAL):\s*/i, '');
}

function HowToGet({ how, p, onLogin, onAgent }: { how: Section['empty']; p: SoftwareProfile; onLogin: () => void; onAgent: () => void }) {
  const btn = 'ml-1 font-semibold text-[#005B96] hover:underline';
  if (!p.asset_id) {   // not tracked yet (its page before it is an asset): nothing to set up from here
    return <span data-software-why="untracked">{p.needs_login ? 'Needs its own login: track it as an asset to add one.' : `Not read yet. ${p.runs_on.name} needs CAIVA agent 1.3.6 or later (it reads every program every 6 hours) or a credentialed scan.`}</span>;
  }
  if (how === 'login') {
    // its CAIVA agent is connected and reads the database with its own local login: that login is what lacks the rights
    if (p.agent && (p.agent.status === 'active' || p.agent.reported_at)) {
      return <span data-software-why="agent-login">Its CAIVA agent is connected, but the login it reads the database with cannot read this: it needs {rightsNeeded(p)}. Grant those rights to the login in the agent&apos;s local.json on the server; the next report fills it in.</span>;
    }
    if (p.login) return <span>Collected by its login ({p.login.name}) on the next scan; <Link href="?tab=compliance" className={btn}>run it on Compliance</Link>.</span>;
    return <span>Collected with its own login. <button type="button" className={btn} onClick={onLogin} data-software-get="login">Add its login</button> or <button type="button" className={btn} onClick={onAgent} data-software-get="agent">install its agent</button>.</span>;
  }
  if (how === 'agent') {
    if (p.agent) return <span>Its CAIVA agent reports this; it has not yet{p.agent.reported_at ? ' sent this part' : ' reported'}.</span>;
    // no-login software has no agent of its own (owner rule 2026-12-07): the host's agent, or its credentialed scan, reads it
    return <span data-software-why="host-reads">{p.runs_on?.name ?? 'The host'}’s CAIVA agent reads this hourly, without a login; a host without the agent gets it from its credentialed scan.</span>;
  }
  return null;
}

export function SoftwarePage({ page, p, pp }: { page: Page; p: SoftwareProfile; pp: any }) {
  const qc = useQueryClient();
  const [login, setLogin] = useState(false);
  const [agent, setAgent] = useState(false);
  const refresh = () => qc.invalidateQueries({ predicate: (q) => q.queryKey[0] === 'asset-detail' || q.queryKey[0] === 'software-profile' });
  return (
    <div className="grid grid-cols-1 gap-2.5" data-software-page={page.key}>
      {page.sections.map((s) => {
        const found = [...(s.keys || []).map((k) => [k, sec(pp, k)] as const),
          ...(s.blocks || []).filter(([, v]) => has(v)).map(([k, v]) => [k, { status: 'discovered', data: v }] as const)].filter(([, x]) => x);
        const rows = (s.rows || []).filter(([, v]) => has(v));
        const errOf = (d: any): string | null => {
          const v = Array.isArray(d) && d.length ? Object.values(d[0] ?? {}).map(String).find((t) => /^(ERROR|FATAL):/i.test(t)) : null;
          return v ?? null;
        };
        const withData = found.filter(([, x]) => has(x!.data) && !errOf(x!.data));
        const notes = found.filter(([, x]) => (!has(x!.data) && x!.note) || errOf(x!.data))
          .map(([k, x]) => `${k.replace(/_/g, ' ')}: ${plainNote(String(x!.note || errOf(x!.data)), p)}`);
        const empty = !rows.length && !withData.length && !s.folders?.length;
        // reported, and there is nothing (no managed policies, no extensions): say so, not "not collected yet"
        const none = empty && found.some(([, x]) => x!.status === 'discovered' && !x!.note);
        // a card with some rows still says where the missing ones come from
        const missing = empty ? [] : (s.rows || []).filter(([, v]) => !has(v)).map(([k]) => k.toLowerCase());
        return (
          <Card key={s.title} title={s.title} meta={none ? 'none found' : empty ? 'not collected yet' : s.empty === 'deep' && p.deep?.read_at ? `read ${String(p.deep.read_at).slice(0, 16).replace('T', ' ')} UTC by ${p.deep.via === 'credentialed_scan' ? 'the credentialed scan' : 'its host’s CAIVA agent'}` : undefined}>
            <div data-software-section={s.title}>
              {rows.map(([k, v]) => <Row key={k} label={k} value={String(v)} />)}
              {withData.map(([k, x]) => (
                <div key={k} className="mt-1.5">
                  {(withData.length > 1 || rows.length > 0) && <p className="m-0 mb-1 text-[11px] font-bold uppercase tracking-[.05em] text-[#6b7787]">{k.replace(/_/g, ' ')}</p>}
                  <Value v={x!.data} />
                </div>
              ))}
              {s.folders?.length ? <Folders v={s.folders} note={s.note} /> : null}
              {notes.map((n) => <p key={n} className="m-0 mt-1 text-[11.5px] text-[#7a6427]">{n}</p>)}
              {missing.length > 0 && s.empty !== 'none' && (
                <p className="m-0 mt-1.5 text-[11.5px] text-[#6b7787]" data-software-missing>
                  Not collected yet: {missing.join(', ')}. <HowToGet how={s.empty} p={p} onLogin={() => setLogin(true)} onAgent={() => setAgent(true)} />
                </p>
              )}
              {none && (
                <p className="m-0 text-[12px] text-[#6b7787]" data-software-none>
                  None. {p.agent?.reported_at ? `Its CAIVA agent's last report (${String(p.agent.reported_at).slice(0, 16).replace('T', ' ')}) found none.` : 'The last report found none.'}
                </p>
              )}
              {empty && !none && !notes.length && s.empty !== 'deep' && (   // a specific reason above (e.g. access rules denied) is not repeated generically
                <p className="m-0 text-[12px] text-[#6b7787]" data-software-empty>
                  {s.note || <HowToGet how={s.empty} p={p} onLogin={() => setLogin(true)} onAgent={() => setAgent(true)} />}
                </p>
              )}
            </div>
          </Card>
        );
      })}
      {login && (
        <SoftwareSetupDrawer open onClose={() => setLogin(false)} hostAssetId={p.runs_on.id} resumeChild={p.asset_id}
          entry={{ software_key: p.software_key ?? null, name: p.name }} onComplete={refresh} />
      )}
      {agent && (
        <SoftwareAgentPanel open onClose={() => setAgent(false)} assetId={p.asset_id} hostAssetId={p.runs_on.id}
          softwareKey={p.library?.key || p.name} softwareName={p.name} />
      )}
    </div>
  );
}

/** "How CAIVA checks it": its agent, its login, what the agent's first scans did, the host's inventory */
export function HowChecked({ p }: { p: SoftwareProfile }) {
  const when = (s?: string | null) => (s ? String(s).slice(0, 16).replace('T', ' ') + ' UTC' : null);
  return (
    <Card title="How CAIVA checks it" meta={p.label}>
      <div data-software-how>
        <Row label="Runs on" value={<Link href={`/assets/${p.runs_on.id}`} className="font-semibold text-[#005B96] hover:underline">{p.runs_on.name}{p.runs_on.ip ? ` · ${p.runs_on.ip}` : ''}</Link>} />
        <Row label="Its CAIVA agent" value={p.agent ? `${p.agent.status}${p.agent.reported_at ? ` · reported ${when(p.agent.reported_at)}` : ' · waiting for its first report'}` : 'not installed'} tone={p.agent?.reported_at ? 'ok' : undefined} />
        <Row label="Its login" value={p.login ? `${p.login.name}${p.login.via_host ? ` (${p.runs_on.name}’s login)` : ''}` : p.awaiting_login ? 'waiting: the wizard was not finished' : p.needs_login ? 'none yet' : 'not needed for this kind'} tone={p.awaiting_login ? 'warn' : p.login ? 'ok' : undefined} />
        {p.agent && (() => {
          const cis = p.checks?.cis, v = p.checks?.vuln;
          const cisText = !cis ? 'starts on its first report' : cis.rules ? `CIS scan started · ${cis.rules} rules · ${when(cis.at)}` : cis.reason || 'not started';
          const vText = !v ? 'starts on its first report' : v.status === 'done' ? `vulnerability check done · ${v.findings ?? 0} finding(s) · ${when(v.finished_at)}`
            : v.status === 'failed' ? 'vulnerability check failed' : 'vulnerability check started';
          return <Row label="Agent scans" value={<span data-agent-scans={`${cis?.rules ? 'cis-started' : cis ? 'cis-not-started' : 'cis-waiting'} ${v?.status ?? 'vuln-waiting'}`}>{cisText} · {vText}</span>}
            tone={cis && !cis.rules ? 'warn' : cis?.rules ? 'ok' : undefined} />;
        })()}
        <Row label="Host inventory" value={p.version_from ? `version from ${p.version_from}` : `listed on ${p.runs_on.name}`} />
        <p className="m-0 mt-1.5 text-[11px] text-[#8a95a1]">The host’s hardware, network and security telemetry stay on <Link href={`/assets/${p.runs_on.id}`} className="font-semibold text-[#005B96] hover:underline">{p.runs_on.name}</Link>; this record is the software.</p>
      </div>
    </Card>
  );
}
