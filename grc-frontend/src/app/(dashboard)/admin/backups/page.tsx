'use client';

/** Administration > Backups: back up the whole platform (every bank's database and every uploaded file)
 *  as one archive. Only the platform operator's Administrators see this page's data (server-enforced). */
import { Fragment, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertTriangle, CalendarClock, ChevronDown, ChevronRight, DatabaseBackup, Download, HardDrive, ShieldCheck } from 'lucide-react';
import { AnimatedModal } from '@/components/ui/AnimatedModal';
import { OneWindow } from '@/components/interactive/OneWindow';
import { T } from '@/lib/interactive/tokens';
import { apiClient, getTenantSlug } from '@/lib/api';

type Backup = {
  id: string; status: 'queued' | 'running' | 'done' | 'failed'; trigger: 'manual' | 'daily'; by?: string | null;
  started_at: string; finished_at?: string; step?: string; error?: string; size_bytes?: number; progress?: number;
  scope?: 'full' | 'partial'; files_seconds?: number;
  databases?: { name: string; size: number; seconds?: number }[]; file_count?: number; files_bytes?: number; linked_files?: number;
};
type Options = { databases: { name: string; label: string; size: number }[]; files: { count: number; size: number } };
const dbName = (n: string) => (n === 'cyber_master' ? 'Platform catalogue' : n.replace(/^cyber_/, ''));
type Settings = { keep: number; daily_hour_utc: number; folder: string; free_bytes: number; upload_folders: string[] };

const size = (b?: number) => (b == null ? '—' : b >= 1024 ** 3 ? `${(b / 1024 ** 3).toFixed(1)} GB` : b >= 1024 ** 2 ? `${Math.round(b / 1024 ** 2)} MB` : `${Math.max(1, Math.round(b / 1024))} KB`);
const when = (s?: string) => (s ? new Date(s).toLocaleString(undefined, { day: 'numeric', month: 'short', year: 'numeric', hour: 'numeric', minute: '2-digit' }) : '—');
const took = (a: string, b?: string) => {
  if (!b) return '';
  const s = Math.round((new Date(b).getTime() - new Date(a).getTime()) / 1000);
  return s < 60 ? `${s} s` : `${Math.round(s / 60)} min`;
};
const localHour = (utcHour: number) => {
  const d = new Date(); d.setUTCHours(utcHour, 0, 0, 0);
  return d.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
};
const STATUS: Record<Backup['status'], { label: string; c: string; bg: string }> = {
  queued: { label: 'Waiting', c: T.warning, bg: '#FEF4E4' }, running: { label: 'Running', c: T.base, bg: T.soft },
  done: { label: 'Ready', c: T.success, bg: '#E7F6EF' }, failed: { label: 'Failed', c: T.danger, bg: '#FDECEC' },
};

function Tile({ icon: Icon, label, value, sub }: { icon: typeof HardDrive; label: string; value: string; sub: string }) {
  return (
    <div className="flex items-start gap-3 rounded-xl border bg-white px-4 py-3" style={{ borderColor: T.border }}>
      <Icon size={18} className="mt-0.5 shrink-0" style={{ color: T.base }} aria-hidden />
      <div className="min-w-0">
        <div className="text-[11px] font-semibold uppercase tracking-wide" style={{ color: T.faint }}>{label}</div>
        <div className="truncate text-[15px] font-bold" style={{ color: T.text }}>{value}</div>
        <div className="truncate text-[11.5px]" style={{ color: T.muted }}>{sub}</div>
      </div>
    </div>
  );
}

function Picker({ open, onClose, onStart, busy }: { open: boolean; onClose: () => void; busy: boolean; onStart: (dbs: string[], files: boolean, all: boolean) => void }) {
  const q = useQuery({ queryKey: ['platform-backup-options'], enabled: open, staleTime: 60_000,
    queryFn: async () => (await apiClient.get('/platform-backups/options')).data as Options });
  const [picked, setPicked] = useState<Set<string> | null>(null);
  const [files, setFiles] = useState(true);
  const all = q.data?.databases.map((d) => d.name) ?? [];
  const sel = picked ?? new Set(all);
  const toggle = (n: string) => { const s2 = new Set(sel); if (s2.has(n)) s2.delete(n); else s2.add(n); setPicked(s2); };
  const est = (q.data?.databases.filter((d) => sel.has(d.name)).reduce((a, d) => a + d.size, 0) ?? 0) + (files ? q.data?.files.size ?? 0 : 0);
  const everything = sel.size === all.length && files;
  const row = 'flex items-center gap-3 rounded-lg border px-3 py-2 text-[12.5px] cursor-pointer hover:bg-slate-50';
  return (
    <AnimatedModal isOpen={open} onClose={onClose} size="lg" title="What to back up"
      subtitle={everything ? 'Everything is selected. Untick anything you don\'t need this time.' : 'Only what is ticked goes into this backup. The nightly backup still takes everything.'}
      footer={
        <div className="flex w-full items-center justify-between gap-3">
          <span className="text-[12px]" style={{ color: T.muted }}>{q.data ? `About ${size(est)} of data${everything ? ' · full backup' : ' · partial backup'}` : ''}</span>
          <div className="flex gap-2">
            <button type="button" onClick={onClose} className="rounded-md border px-3 py-1.5 text-[12.5px] font-semibold" style={{ borderColor: T.border, color: T.ink2 }}>Cancel</button>
            <button type="button" disabled={busy || !q.data || (sel.size === 0 && !files)} onClick={() => onStart(Array.from(sel), files, sel.size === all.length)} data-action="start-backup"
              className="rounded-md px-4 py-1.5 text-[12.5px] font-semibold text-white disabled:opacity-50" style={{ background: T.base }}>
              {busy ? 'Starting…' : 'Start backup'}
            </button>
          </div>
        </div>
      }>
      {!q.data ? <p className="px-5 py-4 text-[12.5px]" style={{ color: T.muted }}>{q.isError ? 'Could not load what can be backed up.' : 'Reading the databases and folders…'}</p> : (
        <div className="flex flex-col gap-4 px-5 py-4">
          <div>
            <div className="mb-1.5 flex items-center justify-between">
              <span className="text-[11px] font-bold uppercase tracking-wide" style={{ color: T.faint }}>Databases ({q.data.databases.length})</span>
              <button type="button" className="text-[11.5px] font-semibold" style={{ color: T.base }}
                onClick={() => setPicked(sel.size === all.length ? new Set() : new Set(all))}>{sel.size === all.length ? 'Clear all' : 'Select all'}</button>
            </div>
            <div className="grid gap-1.5 sm:grid-cols-2">
              {q.data.databases.map((d) => (
                <label key={d.name} className={row} style={{ borderColor: sel.has(d.name) ? T.base : T.border }} data-db={d.name}>
                  <input type="checkbox" checked={sel.has(d.name)} onChange={() => toggle(d.name)} />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate font-semibold" style={{ color: T.text }}>{d.label}</span>
                    <span className="block text-[11px]" style={{ color: T.faint }}>{d.name} · {size(d.size)}</span>
                  </span>
                </label>
              ))}
            </div>
          </div>
          <div>
            <span className="mb-1.5 block text-[11px] font-bold uppercase tracking-wide" style={{ color: T.faint }}>Uploaded files</span>
            <label className={row} style={{ borderColor: files ? T.base : T.border }} data-files>
              <input type="checkbox" checked={files} onChange={(e) => setFiles(e.target.checked)} />
              <span className="flex-1">
                <span className="block font-semibold" style={{ color: T.text }}>Evidence, attachments, advisory PDFs and documents</span>
                <span className="block text-[11px]" style={{ color: T.faint }}>{q.data.files.count.toLocaleString()} files · {size(q.data.files.size)}</span>
              </span>
            </label>
          </div>
        </div>
      )}
    </AnimatedModal>
  );
}

export default function BackupsPage() {
  const qc = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [picking, setPicking] = useState(false);
  const [openRow, setOpenRow] = useState<string | null>(null);
  const q = useQuery({
    queryKey: ['platform-backups'],
    queryFn: async () => (await apiClient.get('/platform-backups')).data as { backups: Backup[]; settings: Settings },
    refetchInterval: (query) => ((query.state.data?.backups ?? []).some((b) => b.status === 'queued' || b.status === 'running') ? 3000 : false),
    retry: false,
  });

  const status = (q.error as { response?: { status?: number } } | null)?.response?.status;
  if (status === 403) return <p className="p-4 text-[13px]" style={{ color: T.muted }}>Platform backups are run by the platform operator&apos;s Administrators.</p>;
  if (q.isError) return <p className="p-4 text-[13px]" style={{ color: T.danger }}>Could not load the backups.</p>;
  if (!q.data) return <p className="p-4 text-[13px]" style={{ color: T.muted }}>Loading backups…</p>;
  const { backups, settings } = q.data;
  const active = backups.find((b) => b.status === 'queued' || b.status === 'running');
  const last = backups.find((b) => b.status === 'done' && b.scope !== 'partial') ?? backups.find((b) => b.status === 'done');

  const start = async (dbs: string[], files: boolean, allDbs: boolean) => {
    setBusy(true); setMsg(null);
    try {
      await apiClient.post('/platform-backups', { databases: allDbs ? null : dbs, files });
      setMsg({ ok: true, text: 'Backup started. You can leave this page.' });
      await qc.invalidateQueries({ queryKey: ['platform-backups'] });
    } catch (e) {
      setMsg({ ok: false, text: (e as { response?: { data?: { detail?: string } } })?.response?.data?.detail ?? 'Could not start the backup.' });
    } finally { setBusy(false); setPicking(false); }
  };
  const slug = getTenantSlug();
  const downloadHref = (id: string) => `/api/platform-backups/${encodeURIComponent(id)}/download${slug ? `?tenant_slug=${encodeURIComponent(slug)}` : ''}`;

  return (
    <div className="flex min-h-0 flex-col" data-platform-backups>
      <div className="flex flex-wrap items-center justify-between gap-3 pb-4">
        <div className="min-w-0">
          <h1 className="flex items-center gap-2 text-[20px] font-bold leading-tight" style={{ color: T.text }}>
            <DatabaseBackup size={20} style={{ color: T.base }} aria-hidden /> Backups
          </h1>
          <p className="mt-0.5 text-[12.5px]" style={{ color: T.muted }}>Every bank&apos;s data and every uploaded file, in one archive.</p>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          {msg && (!msg.ok || active) && <span role="status" className="text-[12px] font-semibold" style={{ color: msg.ok ? T.success : T.danger }}>{msg.text}</span>}
          <button type="button" disabled={busy || !!active} onClick={() => setPicking(true)} data-action="backup-now"
            className="rounded-md px-4 py-2 text-[13px] font-semibold text-white disabled:opacity-50" style={{ background: T.base }}>
            {active ? 'Backup running…' : busy ? 'Starting…' : 'Back up now'}
          </button>
        </div>
      </div>
      <OneWindow className="pr-1">
        <div className="flex flex-col gap-4 pb-4">
          <div className="grid gap-3 sm:grid-cols-3">
            <Tile icon={ShieldCheck} label={last?.scope === 'partial' ? 'Last backup' : 'Last full backup'} value={last ? when(last.started_at) : 'None yet'}
              sub={last ? `${size(last.size_bytes)} · ${last.databases?.length ?? 0} databases · ${(last.file_count ?? 0).toLocaleString()} files` : 'Press “Back up now”'} />
            <Tile icon={CalendarClock} label="Automatic" value={`Daily at ${localHour(settings.daily_hour_utc)}`} sub={`Newest ${settings.keep} kept, older ones removed`} />
            <Tile icon={HardDrive} label="Server space" value={`${size(settings.free_bytes)} free`} sub="Each backup is stored on this server" />
          </div>

          <div className="flex items-start gap-2 rounded-xl border px-4 py-2.5 text-[12.5px]" style={{ borderColor: '#F5D9A8', background: '#FFFAF0', color: '#7C4A03' }}>
            <AlertTriangle size={15} className="mt-0.5 shrink-0" aria-hidden />
            <span>Download a backup regularly and keep it somewhere else: a copy kept only on this server is lost with the server.</span>
          </div>

          {active && (
            <div className="rounded-xl border bg-white px-4 py-3" style={{ borderColor: T.base }} data-backup-progress>
              <div className="flex items-center justify-between text-[12.5px]">
                <span className="font-semibold" style={{ color: T.text }}>Backing up… {active.step}</span>
                <span className="font-bold" style={{ color: T.base }}>{active.progress ?? 0}%</span>
              </div>
              <div className="mt-2 h-2 overflow-hidden rounded-full" style={{ background: T.track }}>
                <div className="h-full rounded-full transition-all duration-700" style={{ width: `${active.progress ?? 0}%`, background: T.base }} />
              </div>
              <div className="mt-1 text-[11px]" style={{ color: T.muted }}>Started {when(active.started_at)}. It runs in the background; you can leave this page.</div>
            </div>
          )}

          <div className="overflow-x-auto rounded-xl border bg-white" style={{ borderColor: T.border }}>
            <table className="w-full min-w-[640px] text-[12.5px]">
              <thead>
                <tr className="text-left text-[11px] uppercase tracking-wide">
                  {['Date', 'Contents', 'Size', 'Status', ''].map((h, i) => (
                    <th key={i} className="whitespace-nowrap px-4 py-2.5 font-bold !bg-primary-700 !text-white">{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {backups.length === 0 && (
                  <tr><td colSpan={5} className="px-4 py-8 text-center" style={{ color: T.muted }}>No backups yet.</td></tr>
                )}
                {backups.map((b) => (
                  <Fragment key={b.id}>
                  <tr className="cursor-pointer border-t hover:bg-slate-50" style={{ borderColor: T.border }} data-backup={b.id} data-status={b.status}
                    onClick={() => setOpenRow(openRow === b.id ? null : b.id)} aria-expanded={openRow === b.id}>
                    <td className="whitespace-nowrap px-4 py-3">
                      <div className="flex items-center gap-1.5 font-semibold" style={{ color: T.text }}>
                        {openRow === b.id ? <ChevronDown size={14} aria-hidden /> : <ChevronRight size={14} aria-hidden />}{when(b.started_at)}
                      </div>
                      <div className="text-[11px]" style={{ color: T.faint }}>
                        <span className="pl-5">{b.trigger === 'daily' ? 'Automatic' : 'Manual'}{b.scope === 'partial' ? ' · partial' : ''}{b.finished_at ? ` · ${took(b.started_at, b.finished_at)}` : ''}</span>
                      </div>
                    </td>
                    <td className="px-4 py-3" style={{ color: T.ink2 }}
                      title={(b.databases ?? []).map((d) => `${d.name.replace(/^cyber_/, '')}: ${size(d.size)}`).join('\n')}>
                      {b.databases ? `${b.databases.length} database${b.databases.length === 1 ? '' : 's'} · ${(b.file_count ?? 0).toLocaleString()} files` : '—'}
                    </td>
                    <td className="whitespace-nowrap px-4 py-3" style={{ color: T.ink2 }}>{size(b.size_bytes)}</td>
                    <td className="px-4 py-3">
                      <span className="inline-block whitespace-nowrap rounded-full px-2 py-0.5 text-[11.5px] font-semibold" style={{ color: STATUS[b.status].c, background: STATUS[b.status].bg }}>
                        {STATUS[b.status].label}
                      </span>
                      {(b.status === 'running' || b.status === 'queued') && <div className="mt-0.5 text-[11px]" style={{ color: T.muted }}>{b.progress ?? 0}% · {b.step}</div>}
                      {b.status === 'failed' && <div className="mt-0.5 max-w-[320px] text-[11px]" style={{ color: T.danger }}>{b.error}</div>}
                    </td>
                    <td className="whitespace-nowrap px-4 py-3 text-right">
                      {b.status === 'done' && (
                        <a href={downloadHref(b.id)} onClick={(e) => e.stopPropagation()} className="inline-flex items-center gap-1 rounded-md border px-2.5 py-1 font-semibold" style={{ color: T.base, borderColor: T.border }} data-action="download">
                          <Download size={13} aria-hidden /> Download
                        </a>
                      )}
                    </td>
                  </tr>
                  {openRow === b.id && (
                    <tr style={{ background: T.subtle }} data-backup-details={b.id}>
                      <td colSpan={5} className="px-4 py-3">
                        <div className="grid gap-4 text-[12px] sm:grid-cols-2" style={{ color: T.ink2 }}>
                          <div>
                            <div className="mb-1 text-[11px] font-bold uppercase tracking-wide" style={{ color: T.faint }}>Databases</div>
                            {(b.databases ?? []).length === 0 ? <span style={{ color: T.muted }}>None in this backup</span> : (
                              <table className="w-full"><tbody>
                                {(b.databases ?? []).map((d) => (
                                  <tr key={d.name}><td className="py-0.5 pr-3 font-semibold">{dbName(d.name)}</td>
                                    <td className="py-0.5 pr-3">{size(d.size)}</td><td className="py-0.5" style={{ color: T.muted }}>{d.seconds != null ? `${d.seconds} s` : ''}</td></tr>
                                ))}
                              </tbody></table>
                            )}
                          </div>
                          <div>
                            <div className="mb-1 text-[11px] font-bold uppercase tracking-wide" style={{ color: T.faint }}>Uploaded files</div>
                            {b.file_count ? <div>{b.file_count.toLocaleString()} files · {size(b.files_bytes)}{b.files_seconds != null ? ` · ${b.files_seconds} s` : ''}<br />
                              <span style={{ color: T.muted }}>{b.linked_files ?? 0} linked to the database record they belong to</span></div>
                              : <span style={{ color: T.muted }}>Not in this backup</span>}
                            <div className="mt-2" style={{ color: T.muted }}>
                              {b.by ? `Started by ${b.by}. ` : ''}{b.finished_at ? `Took ${took(b.started_at, b.finished_at)} in total.` : ''}
                            </div>
                          </div>
                        </div>
                      </td>
                    </tr>
                  )}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>

          <Picker open={picking} onClose={() => setPicking(false)} busy={busy} onStart={start} />

          <details className="rounded-xl border bg-white px-4 py-2.5 text-[12px]" style={{ borderColor: T.border, color: T.muted }}>
            <summary className="cursor-pointer font-semibold" style={{ color: T.ink2 }}>Technical details</summary>
            <ul className="mt-2 list-disc space-y-1 pl-5">
              <li>Stored in <code>{settings.folder}</code>.</li>
              <li>Upload folders included: {settings.upload_folders.join(', ') || 'none found'}.</li>
              <li>Each file has a checksum and the database record it belongs to.</li>
              <li>The server&apos;s secrets file (.env, with the encryption key) is not included; keep it safe separately.</li>
              <li>Restore is done on the server with <code>backend/scripts/restore_platform_backup.py</code>, never from this page.</li>
            </ul>
          </details>
        </div>
      </OneWindow>
    </div>
  );
}
