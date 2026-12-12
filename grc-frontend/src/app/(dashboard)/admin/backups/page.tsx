'use client';

/** Administration > Backups: back up the whole platform (every bank's database and every uploaded file)
 *  as one archive. Only the platform operator's Administrators see this page's data (server-enforced). */
import { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { DatabaseBackup, Download } from 'lucide-react';
import { OneWindow } from '@/components/interactive/OneWindow';
import { T } from '@/lib/interactive/tokens';
import { apiClient, getTenantSlug } from '@/lib/api';

type Backup = {
  id: string; status: 'queued' | 'running' | 'done' | 'failed'; trigger: 'manual' | 'daily'; by?: string | null;
  started_at: string; finished_at?: string; step?: string; error?: string; size_bytes?: number;
  databases?: { name: string; size: number }[]; file_count?: number; files_bytes?: number; linked_files?: number;
};
type Settings = { keep: number; daily_hour_utc: number; folder: string; free_bytes: number; upload_folders: string[] };

const size = (b?: number) => (b == null ? '—' : b >= 1024 ** 3 ? `${(b / 1024 ** 3).toFixed(2)} GB` : b >= 1024 ** 2 ? `${(b / 1024 ** 2).toFixed(1)} MB` : `${Math.max(1, Math.round(b / 1024))} KB`);
const when = (s?: string) => (s ? new Date(s).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }) : '—');
const took = (a: string, b?: string) => {
  if (!b) return '';
  const s = Math.round((new Date(b).getTime() - new Date(a).getTime()) / 1000);
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${s % 60}s`;
};
const localHour = (utcHour: number) => {
  const d = new Date(); d.setUTCHours(utcHour, 0, 0, 0);
  return d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
};
const STATUS: Record<Backup['status'], { label: string; c: string }> = {
  queued: { label: 'Waiting', c: T.warning }, running: { label: 'Running', c: T.base },
  done: { label: 'Ready', c: T.success }, failed: { label: 'Failed', c: T.danger },
};

export default function BackupsPage() {
  const qc = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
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

  const start = async () => {
    setBusy(true); setMsg(null);
    try {
      await apiClient.post('/platform-backups');
      setMsg({ ok: true, text: 'Backup started. It runs in the background; you can leave this page.' });
      await qc.invalidateQueries({ queryKey: ['platform-backups'] });
    } catch (e) {
      setMsg({ ok: false, text: (e as { response?: { data?: { detail?: string } } })?.response?.data?.detail ?? 'Could not start the backup.' });
    } finally { setBusy(false); }
  };
  const slug = getTenantSlug();
  const downloadHref = (id: string) => `/api/platform-backups/${encodeURIComponent(id)}/download${slug ? `?tenant_slug=${encodeURIComponent(slug)}` : ''}`;

  return (
    <div className="flex min-h-0 flex-col" data-platform-backups>
      <div className="flex flex-wrap items-end justify-between gap-3 pb-3">
        <div className="min-w-0">
          <h1 className="flex items-center gap-2 text-[20px] font-bold leading-tight" style={{ color: T.text }}>
            <DatabaseBackup size={20} style={{ color: T.base }} aria-hidden /> Backups
          </h1>
          <p className="mt-0.5 text-[12.5px]" style={{ color: T.muted }}>
            One archive with every bank&apos;s database and every uploaded file (evidence, attachments, advisory PDFs, documents),
            with a checksum for each and the database record each file belongs to.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {msg && <span role="status" className="text-[12px] font-semibold" style={{ color: msg.ok ? T.success : T.danger }}>{msg.text}</span>}
          <button type="button" disabled={busy || !!active} onClick={start} data-action="backup-now"
            className="rounded-md px-3.5 py-1.5 text-[12.5px] font-semibold text-white disabled:opacity-50" style={{ background: T.base }}>
            {active ? 'Backup running…' : busy ? 'Starting…' : 'Back up now'}
          </button>
        </div>
      </div>
      <OneWindow className="pr-1">
        <div className="flex flex-col gap-3 pb-4">
          <div className="grid gap-x-6 gap-y-1.5 rounded-xl border bg-white px-4 py-3 text-[12.5px] sm:grid-cols-2" style={{ borderColor: T.border, color: T.ink2 }}>
            <span><b style={{ color: T.text }}>Automatic:</b> every day at {localHour(settings.daily_hour_utc)} (your time); a missed day runs at the next chance.</span>
            <span><b style={{ color: T.text }}>Kept:</b> the newest {settings.keep} backups; older ones are removed automatically.</span>
            <span><b style={{ color: T.text }}>Stored on the server in:</b> <code className="text-[11.5px]">{settings.folder}</code> ({size(settings.free_bytes)} free)</span>
            <span><b style={{ color: T.text }}>Upload folders included:</b> {settings.upload_folders.join(', ') || 'none found'}</span>
            <span className="sm:col-span-2" style={{ color: T.muted }}>
              Download each backup and keep a copy off this server: a backup stored only here is lost with the server.
              The server&apos;s secrets file (.env, which holds the encryption key) is not included; keep it safe separately.
              Restoring is done on the server by an administrator with <code className="text-[11.5px]">backend/scripts/restore_platform_backup.py</code>, never from this page.
            </span>
          </div>
          <div className="overflow-hidden rounded-xl border bg-white" style={{ borderColor: T.border }}>
            <table className="w-full text-[12.5px]">
              <thead>
                <tr className="text-left text-[11px] uppercase tracking-wide">
                  {['Started', 'Type', 'Status', 'Databases', 'Files', 'Archive size', ''].map((h, i) => (
                    <th key={i} className="px-3 py-2 font-bold !bg-primary-700 !text-white">{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {backups.length === 0 && (
                  <tr><td colSpan={7} className="px-3 py-6 text-center" style={{ color: T.muted }}>No backups yet. Press “Back up now” to make the first one.</td></tr>
                )}
                {backups.map((b) => (
                  <tr key={b.id} className="border-t align-top" style={{ borderColor: T.border }} data-backup={b.id} data-status={b.status}>
                    <td className="px-3 py-1.5">
                      <div className="font-semibold" style={{ color: T.text }}>{when(b.started_at)}</div>
                      <div className="text-[11px]" style={{ color: T.faint }}>{b.by ?? ''}{b.finished_at ? ` · took ${took(b.started_at, b.finished_at)}` : ''}</div>
                    </td>
                    <td className="px-3 py-1.5" style={{ color: T.muted }}>{b.trigger === 'daily' ? 'Daily' : 'Manual'}</td>
                    <td className="px-3 py-1.5">
                      <span className="font-semibold" style={{ color: STATUS[b.status].c }}>{STATUS[b.status].label}</span>
                      {(b.status === 'running' || b.status === 'queued') && <div className="text-[11px]" style={{ color: T.muted }}>{b.step}</div>}
                      {b.status === 'failed' && <div className="max-w-[360px] text-[11px]" style={{ color: T.danger }}>{b.error}</div>}
                    </td>
                    <td className="px-3 py-1.5" style={{ color: T.muted }} title={(b.databases ?? []).map((d) => `${d.name}: ${size(d.size)}`).join('\n')}>
                      {b.databases ? `${b.databases.length} (${b.databases.map((d) => d.name.replace(/^cyber_/, '')).join(', ')})` : '—'}
                    </td>
                    <td className="px-3 py-1.5" style={{ color: T.muted }}>
                      {b.file_count != null ? `${b.file_count.toLocaleString()} · ${size(b.files_bytes)}` : '—'}
                      {b.file_count ? <div className="text-[11px]" style={{ color: T.faint }}>{b.linked_files ?? 0} linked to a record</div> : null}
                    </td>
                    <td className="px-3 py-1.5" style={{ color: T.muted }}>{size(b.size_bytes)}</td>
                    <td className="px-3 py-1.5 text-right">
                      {b.status === 'done' && (
                        <a href={downloadHref(b.id)} className="inline-flex items-center gap-1 font-semibold" style={{ color: T.base }} data-action="download">
                          <Download size={13} aria-hidden /> Download
                        </a>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </OneWindow>
    </div>
  );
}
