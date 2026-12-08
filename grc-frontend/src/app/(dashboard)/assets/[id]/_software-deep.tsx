'use client';

/**
 * What a host's CAIVA agent (1.3.6+) or its credentialed scan read of ONE program, drawn rich (owner 2026-12-07):
 *   Overview         at-a-glance strip (signed, running, ports, starts automatically, configs read) + install facts + its parts
 *   Files & signature its executables with the signature verdict
 *   Running & ports  its processes, listening ports and services
 *   Files & folders  each of its folders explained, its contents, and its config files opened in a viewer (secrets masked
 *                    on the host before they were sent; user documents are never read)
 */
import { useEffect, useState, type ReactNode } from 'react';
import { CheckCircle2, Copy, ExternalLink, File, FileCode2, FileCog, Folder, Lock, ShieldAlert, ShieldCheck, X } from 'lucide-react';
import { MONO } from './_telemetry-cards';
import { signerName } from './_overview-map';
import type { Deep } from './_software-overview';

/* eslint-disable @typescript-eslint/no-explicit-any */
type DeepFolder = NonNullable<Deep['folders']>[number];
type Cfg = NonNullable<DeepFolder['configs']>[number];

const fmtDate = (s?: string | null) => {
  if (!s) return null;
  const t = new Date(/^\d{4}-\d{2}-\d{2}$/.test(s) ? `${s}T00:00:00` : s);
  return Number.isNaN(t.getTime()) ? s : t.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' });
};
const fmtSize = (kb?: number | null) => (kb == null ? null : kb >= 1024 * 1024 ? `${(kb / 1024 / 1024).toFixed(1)} GB` : kb >= 1024 ? `${(kb / 1024).toFixed(1)} MB` : `${kb} KB`);
const valid = (f: any) => String(f?.signature || '').toLowerCase() === 'valid';
const NEVER_OPENED = /(cred|secret|token|passw|auth|cookie|session|key|cache|history|\.env$|\.pem$|\.pfx$|wallet|vault)/i;
const CONFIG = /\.(json|ini|conf|cfg|config|xml|ya?ml|toml|properties|rc|policy|settings)$/i;
const BOILERPLATE = /(VisualElementsManifest|AppxManifest|FileSystemMetadata|_icd\.json$|languagepacks\.json$)/i;   // skipped on the host as installer noise
const PROGRAM = /\.(exe|dll|sys|msi|so|dylib|bin|app)$/i;

function Pill({ tone, icon, children }: { tone: 'ok' | 'warn' | 'muted' | 'info'; icon?: ReactNode; children: ReactNode }) {
  const c = { ok: 'bg-[#E8F6EF] text-[#0B6B43] border-[#CDEBDC]', warn: 'bg-[#FFF4E5] text-[#8A5300] border-[#F5DDB8]',
    muted: 'bg-[#F2F4F6] text-[#5F6B78] border-[#E3E7EB]', info: 'bg-[#EAF3FB] text-[#005B96] border-[#D3E5F4]' }[tone];
  return <span className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[12px] font-semibold ${c}`}>{icon}{children}</span>;
}
function Tile({ label, value }: { label: string; value: ReactNode }) {
  return (
    <div className="min-w-0 rounded-lg border border-[#eef1f3] bg-[#FAFBFC] px-3 py-2">
      <p className="m-0 text-[10.5px] font-bold uppercase tracking-[.05em] text-[#8a95a1]">{label}</p>
      <p className="m-0 mt-0.5 truncate text-[14px] font-semibold text-[#0f1f2b]" title={typeof value === 'string' ? value : undefined}>{value ?? '—'}</p>
    </div>
  );
}
function Line({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[150px_1fr] items-start gap-3 border-t border-[#f0f3f5] py-2 text-[12.5px] first:border-t-0">
      <span className="text-[#6b7787]">{label}</span><span className="min-w-0 break-words text-[#0f1f2b]">{children}</span>
    </div>
  );
}
function CopyBtn({ text }: { text: string }) {
  const [done, setDone] = useState(false);
  return (
    <button type="button" aria-label="Copy" title="Copy" onClick={() => { void navigator.clipboard?.writeText(text); setDone(true); setTimeout(() => setDone(false), 1200); }}
      className="ml-1.5 inline-grid h-6 w-6 place-items-center rounded text-[#8a95a1] align-middle hover:bg-[#F2F4F6] hover:text-[#005B96]">
      {done ? <CheckCircle2 size={13} /> : <Copy size={13} />}
    </button>
  );
}
const Ext = ({ href }: { href: string }) => (
  /^https?:\/\//i.test(href)
    ? <a href={href} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 font-semibold text-[#005B96] hover:underline">{href.replace(/^https?:\/\//, '').replace(/\/$/, '')}<ExternalLink size={12} /></a>
    : <span>{href}</span>
);

/** One line of verdicts a reader takes in first. */
export function DeepStrip({ d }: { d: Deep }) {
  const files = d.files || [];
  const signed = files.find(valid);
  const unsigned = files.filter((f: any) => 'signature' in (f || {}) && !valid(f));
  const configs = (d.folders || []).reduce((n, f) => n + (f.configs?.length || 0), 0);
  return (
    <div className="flex flex-wrap gap-1.5" data-deep-strip>
      {files.length > 0 && (unsigned.length
        ? <Pill tone="warn" icon={<ShieldAlert size={13} />}>{unsigned.length} of {files.length} files not validly signed</Pill>
        : signed ? <Pill tone="ok" icon={<ShieldCheck size={13} />}>Signed by {signerName(signed.signer) || 'a valid publisher'}</Pill> : null)}
      {d.running?.length ? <Pill tone="ok">Running · {d.running.length} process{d.running.length > 1 ? 'es' : ''}</Pill> : <Pill tone="muted">Not running when read</Pill>}
      {d.ports?.length ? <Pill tone="warn">Listening on {d.ports.slice(0, 4).join(', ')}{d.ports.length > 4 ? '…' : ''}</Pill> : <Pill tone="muted">No listening ports</Pill>}
      {(d.autostart?.length || d.tasks?.length || d.services?.some((s: any) => /auto/i.test(s.start_mode || ''))) ? <Pill tone="info">Starts automatically</Pill> : null}
      {configs > 0 && <Pill tone="info">{configs} config file{configs > 1 ? 's' : ''} read</Pill>}
    </div>
  );
}

export function DeepOverview({ d, version, publisher }: { d: Deep; version?: string | null; publisher?: string | null }) {
  const i = d.install || {};
  const parts = d.components || [];
  return (
    <div className="space-y-3" data-deep-view="overview">
      <DeepStrip d={d} />
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 xl:grid-cols-6">
        {([['Version', d.version || version], ['Installed', fmtDate(i['Installed on'])], ['Size', i.Size],
          ['Scope', i.Scope === 'per-user' ? 'This user only' : i.Scope === 'machine' ? 'All users' : i.Scope],
          ['Architecture', i.Architecture], ['Installer', i.Installer]] as [string, string | null | undefined][])
          .filter(([, v]) => v).map(([l, v]) => <Tile key={l} label={l} value={v} />)}
      </div>
      <div>
        {(d.publisher || publisher) && <Line label="Publisher">{d.publisher || publisher}</Line>}
        {i['Install folder'] && <Line label="Install folder"><span className={`${MONO} text-[12px]`}>{i['Install folder']}</span><CopyBtn text={i['Install folder']} /></Line>}
        {i['Bundle id'] && <Line label="Bundle id"><span className={MONO}>{i['Bundle id']}</span></Line>}
        {i['Support link'] && <Line label="Support"><Ext href={i['Support link']} /></Line>}
        {i['Update link'] && i['Update link'] !== i['Support link'] && <Line label="Updates"><Ext href={i['Update link']} /></Line>}
        {d.uninstall && <Line label="Uninstall command"><span className={`${MONO} text-[11.5px] text-[#5F6B78]`}>{d.uninstall}</span></Line>}
      </div>
      {parts.length > 0 && (
        <div data-deep-components={parts.length}>
          <p className="m-0 mb-1.5 text-[11px] font-bold uppercase tracking-[.05em] text-[#6b7787]">Installed with it · {parts.length} part{parts.length > 1 ? 's' : ''}</p>
          <p className="m-0 mb-1.5 text-[11.5px] text-[#8a95a1]">Windows lists these separately; they are pieces of this program&apos;s installer, not programs of their own.</p>
          <div className="flex flex-wrap gap-1.5">{parts.map((c) => <span key={c} className="rounded-md border border-[#e3e8ec] bg-white px-2 py-0.5 text-[12px] text-[#0f1f2b]">{c}</span>)}</div>
        </div>
      )}
    </div>
  );
}

export function DeepFiles({ d }: { d: Deep }) {
  const files = d.files || [];
  const signers = Array.from(new Set(files.filter(valid).map((f: any) => signerName(f.signer)).filter(Boolean)));
  const bad = files.filter((f: any) => 'signature' in (f || {}) && !valid(f)).length;
  return (
    <div data-deep-view="files">
      <p className="m-0 mb-2 text-[12.5px] text-[#0f1f2b]">
        {files.length} executable{files.length === 1 ? '' : 's'} · {bad ? <b className="text-[#8A5300]">{bad} not validly signed</b> : signers.length ? <>all signed by <b>{signers.join(', ')}</b></> : 'no signature data on this platform'}
      </p>
      <div className="overflow-x-auto rounded-lg border border-[#eef1f3]">
        <table className="w-full text-[12px]">
          <thead><tr className="bg-[#FAFBFC] text-left text-[10.5px] uppercase tracking-[.05em] text-[#8a95a1]">
            {['File', 'Version', 'Signature', 'Size', 'Modified'].map((h) => <th key={h} className="px-3 py-2 font-bold">{h}</th>)}
          </tr></thead>
          <tbody>{files.map((f: any) => (
            <tr key={f.file || f.path} className="border-t border-[#f0f3f5] align-top">
              <td className="px-3 py-2">
                <span className="flex items-start gap-2"><FileCode2 size={15} className="mt-0.5 flex-none text-[#5F6B78]" />
                  <span className="min-w-0"><span className={`${MONO} block break-all font-semibold text-[#0f1f2b]`}>{f.file || f.path}</span>
                    {(f.description || f.product) && <span className="block text-[11.5px] text-[#6b7787]">{String(f.description || f.product).trim()}</span>}</span></span>
              </td>
              <td className={`px-3 py-2 ${MONO}`}>{f.version || '—'}</td>
              <td className="px-3 py-2">{'signature' in f
                ? valid(f) ? <span className="inline-flex items-center gap-1 font-semibold text-[#0B6B43]"><ShieldCheck size={13} />Valid<span className="font-normal text-[#6b7787]">· {signerName(f.signer)}</span></span>
                  : <span className="inline-flex items-center gap-1 font-semibold text-[#8A5300]"><ShieldAlert size={13} />{f.signature || 'Not signed'}</span>
                : '—'}</td>
              <td className="whitespace-nowrap px-3 py-2">{fmtSize(f.size_kb) || '—'}</td>
              <td className="whitespace-nowrap px-3 py-2">{fmtDate(f.modified) || '—'}</td>
            </tr>
          ))}</tbody>
        </table>
      </div>
    </div>
  );
}

export function DeepActivity({ d, readAt }: { d: Deep; readAt?: string | null }) {
  const procs = d.running || [];
  const svcs = d.services || [];
  return (
    <div className="space-y-3" data-deep-view="activity">
      {procs.length ? (
        <div className="rounded-lg border border-[#eef1f3]">{procs.map((r: any, i: number) => (
          <div key={`${r.pid}-${i}`} className="flex items-center gap-3 border-t border-[#f0f3f5] px-3 py-2 text-[12.5px] first:border-t-0">
            <span className="h-2 w-2 flex-none rounded-full bg-[#1BA672]" aria-hidden />
            <b className="text-[#0f1f2b]">{r.name}</b><span className="text-[#8a95a1]">PID {r.pid}</span>
            <span className={`${MONO} min-w-0 truncate text-[11.5px] text-[#6b7787]`} title={r.path}>{r.path}</span>
          </div>
        ))}</div>
      ) : (
        <p className="m-0 rounded-lg border border-dashed border-[#dfe5ea] px-3 py-3 text-[12.5px] text-[#6b7787]">
          Not running when it was read{readAt ? ` (${String(readAt).slice(0, 16).replace('T', ' ')} UTC)` : ''}. Its agent reads it again every 6 hours.
        </p>
      )}
      <div>
        <p className="m-0 mb-1.5 text-[11px] font-bold uppercase tracking-[.05em] text-[#6b7787]">Listening ports</p>
        {d.ports?.length
          ? <div className="flex flex-wrap gap-1.5">{d.ports.map((p) => <span key={p} className={`rounded-md border border-[#F5DDB8] bg-[#FFF8EE] px-2 py-0.5 text-[12px] font-semibold text-[#8A5300] ${MONO}`}>TCP {p}</span>)}</div>
          : <p className="m-0 text-[12.5px] text-[#6b7787]">None: nothing of it accepts network connections.</p>}
      </div>
      {svcs.length > 0 && (
        <div>
          <p className="m-0 mb-1.5 text-[11px] font-bold uppercase tracking-[.05em] text-[#6b7787]">Its services</p>
          <div className="rounded-lg border border-[#eef1f3]">{svcs.map((s: any) => (
            <div key={s.name} className="grid grid-cols-[1fr_auto_auto] items-center gap-3 border-t border-[#f0f3f5] px-3 py-2 text-[12.5px] first:border-t-0">
              <span className="min-w-0"><b className="text-[#0f1f2b]">{s.display || s.name}</b><span className={`${MONO} ml-2 text-[11px] text-[#8a95a1]`}>{s.name}</span>
                {s.account && <span className="block text-[11.5px] text-[#6b7787]">runs as {s.account}</span>}</span>
              <span className="text-[11.5px] text-[#6b7787]">{s.start_mode ? `starts ${String(s.start_mode).toLowerCase()}` : ''}</span>
              <Pill tone={/running|active/i.test(s.state || '') ? 'ok' : 'muted'}>{s.state || 'unknown'}</Pill>
            </div>
          ))}</div>
        </div>
      )}
    </div>
  );
}

const what = (f: DeepFolder) => f.kind === 'install'
  ? 'Install folder: the program’s own files (its executables and libraries), as installed.'
  : f.kind === 'config' ? 'Configuration folder: settings the program reads at start.'
    : 'Data folder: the settings and state it keeps for this computer or user (cache and history are listed, never opened).';

function Viewer({ c, folder, onClose }: { c: Cfg; folder: string; onClose: () => void }) {
  useEffect(() => {
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose(); };
    document.addEventListener('keydown', esc);
    return () => document.removeEventListener('keydown', esc);
  }, [onClose]);
  const lines = String(c.text || '').split(/\r?\n/);   // Windows files end lines with \r\n
  return (
    <div className="fixed inset-0 z-[80] grid place-items-center bg-[rgba(15,23,42,.45)] p-6" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div role="dialog" aria-modal aria-label={c.file} className="flex max-h-[86vh] w-[min(920px,100%)] flex-col overflow-hidden rounded-xl bg-white shadow-2xl">
        <div className="flex items-start gap-3 border-b border-[#eef1f3] px-4 py-3">
          <FileCog size={18} className="mt-0.5 text-[#005B96]" />
          <div className="min-w-0 flex-1">
            <p className={`m-0 text-[14px] font-semibold text-[#0f1f2b] ${MONO}`}>{c.file}</p>
            <p className={`m-0 truncate text-[11.5px] text-[#6b7787] ${MONO}`}>{folder}</p>
          </div>
          <CopyBtn text={String(c.text || '')} />
          <button type="button" onClick={onClose} aria-label="Close" className="grid h-7 w-7 place-items-center rounded text-[#6b7787] hover:bg-[#F2F4F6]"><X size={16} /></button>
        </div>
        <p className="m-0 flex items-center gap-1.5 bg-[#F4F8FC] px-4 py-1.5 text-[11.5px] text-[#35506b]">
          <Lock size={12} />Read-only copy{c.modified ? ` (file changed ${fmtDate(c.modified)})` : ''}. Every password, token and key was replaced by *** on the host before it was sent.
        </p>
        <div className="overflow-auto">
          <table className={`w-full text-[12px] ${MONO}`}><tbody>{lines.map((l, i) => (
            <tr key={i}><td className="select-none border-r border-[#eef1f3] bg-[#FAFBFC] px-2 py-0 text-right align-top leading-[19px] text-[#aeb8c2]">{i + 1}</td>
              <td className="whitespace-pre-wrap break-all px-3 py-0 leading-[19px] text-[#0f1f2b]">{l.split('***').flatMap((seg, j) => (j ? [<mark key={j} className="rounded bg-[#FFF1C2] px-0.5 text-[#8A5300]">***</mark>, seg] : [seg]))}</td></tr>
          ))}</tbody></table>
        </div>
      </div>
    </div>
  );
}

export function DeepFolders({ d }: { d: Deep }) {
  const [open, setOpen] = useState<{ c: Cfg; folder: string } | null>(null);
  return (
    <div className="space-y-3" data-deep-view="folders">
      <p className="m-0 text-[12px] text-[#6b7787]">Names, sizes and dates of what sits in each folder. Only small config files are opened (click one to read it); user documents, keys, caches and history are never read.</p>
      {(d.folders || []).map((f) => {
        const cfgs = f.configs || [];
        const byName = new Map(cfgs.map((c) => [c.file, c]));
        return (
          <div key={f.path} className="overflow-hidden rounded-lg border border-[#eef1f3]" data-deep-folder={f.kind}>
            <div className="flex items-start gap-2.5 bg-[#FAFBFC] px-3 py-2.5">
              <Folder size={17} className="mt-0.5 flex-none text-[#C08A1E]" />
              <div className="min-w-0 flex-1">
                <p className={`m-0 break-all text-[12.5px] font-semibold text-[#0f1f2b] ${MONO}`}>{f.path}<CopyBtn text={f.path} /></p>
                <p className="m-0 text-[11.5px] text-[#6b7787]">{what(f)}{f.entries != null ? ` · ${f.entries} item${f.entries === 1 ? '' : 's'}` : ''}{(f as any).size_kb ? ` · ${fmtSize((f as any).size_kb)}` : ''}</p>
              </div>
            </div>
            {cfgs.length > 0 && (
              <div className="border-t border-[#eef1f3] px-3 py-2">
                <p className="m-0 mb-1.5 text-[11px] font-bold uppercase tracking-[.05em] text-[#6b7787]">Config files read · {cfgs.length}</p>
                <div className="flex flex-wrap gap-1.5">{cfgs.map((c) => (
                  <button key={c.file} type="button" onClick={() => setOpen({ c, folder: f.path })} data-deep-config={c.file}
                    className="inline-flex items-center gap-1.5 rounded-md border border-[#D3E5F4] bg-[#F4F8FC] px-2 py-1 text-[12px] font-semibold text-[#005B96] hover:bg-[#EAF3FB]">
                    <FileCog size={13} /><span className={MONO}>{c.file}</span><span className="font-normal text-[#6b7787]">{fmtSize(c.size_kb)}</span>
                  </button>
                ))}</div>
              </div>
            )}
            {!!f.items?.length && (
              <table className="w-full border-t border-[#eef1f3] text-[12px]"><tbody>{f.items.map((it) => {
                const c = byName.get(it.name);
                const type = it.dir ? 'Folder' : c || CONFIG.test(it.name) ? 'Config' : PROGRAM.test(it.name) ? 'Program file' : 'File';
                const why = c ? 'open' : it.dir ? 'folder' : NEVER_OPENED.test(it.name) ? 'never opened: may hold secrets' : BOILERPLATE.test(it.name) ? 'installer boilerplate, not opened' : type === 'Config' ? 'not opened (over 64 KB or empty)' : 'listed only';
                return (
                  <tr key={it.name} className="border-t border-[#f5f7f8] first:border-t-0">
                    <td className="px-3 py-1.5">
                      {c ? <button type="button" onClick={() => setOpen({ c, folder: f.path })} className={`inline-flex items-center gap-2 font-semibold text-[#005B96] hover:underline ${MONO}`}><FileCog size={14} />{it.name}</button>
                        : <span className={`inline-flex items-center gap-2 text-[#0f1f2b] ${MONO}`}>{it.dir ? <Folder size={14} className="text-[#C08A1E]" /> : type === 'Program file' ? <FileCode2 size={14} className="text-[#5F6B78]" /> : <File size={14} className="text-[#8a95a1]" />}{it.dir ? `${it.name}/` : it.name}</span>}
                    </td>
                    <td className="px-3 py-1.5 text-[#6b7787]">{type}</td>
                    <td className="whitespace-nowrap px-3 py-1.5 text-[#6b7787]">{it.dir ? '' : fmtSize(it.size_kb)}</td>
                    <td className="whitespace-nowrap px-3 py-1.5 text-[#6b7787]">{fmtDate(it.modified)}</td>
                    <td className="px-3 py-1.5 text-right text-[11px] text-[#8a95a1]">{why === 'open' ? <span className="font-semibold text-[#005B96]">open</span> : why === 'folder' ? '' : why}</td>
                  </tr>
                );
              })}</tbody></table>
            )}
            {f.entries != null && f.items && f.entries > f.items.length && <p className="m-0 border-t border-[#f5f7f8] px-3 py-1.5 text-[11px] text-[#8a95a1]">{f.entries - f.items.length} more item{f.entries - f.items.length > 1 ? 's' : ''} not listed.</p>}
          </div>
        );
      })}
      {open && <Viewer c={open.c} folder={open.folder} onClose={() => setOpen(null)} />}
    </div>
  );
}
