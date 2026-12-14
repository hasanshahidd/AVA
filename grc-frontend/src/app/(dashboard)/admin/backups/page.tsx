'use client';

/** Administration > Backups: this organisation's OWN data and uploaded files, as one archive.
 *  Never another organisation's: the server scopes every call to the signed-in tenant. */
import { Fragment, useEffect, useState } from 'react';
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
  databases?: { name: string; size: number; seconds?: number; empty_tables?: number }[]; file_count?: number; files_bytes?: number; linked_files?: number;
  selection?: { data: boolean; files: boolean; data_areas?: string[] | null; file_areas?: string[] | null };
};
type Area<I> = { key: string; label: string; count: number; size: number; rows?: number } & I;
type Options = {
  data: { name: string; size: number; tables: number; rows: number; areas: Area<{ tables: { name: string; rows: number; size: number }[] }>[] };
  files: { count: number; size: number; areas: Area<{ files: { name: string; folder: string; size: number; record: string }[] }>[] };
};
export type Choice = { data: boolean; files: boolean; data_areas: string[] | null; file_areas: string[] | null };
type Settings = { keep: number; daily_hour_utc: number; free_bytes: number };
const contents = (b: Backup) => {
  if (!b.databases) return '—';
  const files = `${(b.file_count ?? 0).toLocaleString()} file${b.file_count === 1 ? '' : 's'}`;
  const parts = b.selection?.data_areas;
  const data = parts ? `Data (${parts.length} part${parts.length === 1 ? '' : 's'})` : 'All data';
  return b.databases.length ? `${data} · ${files}` : `${files} only`;
};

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

const num = (n: number) => n.toLocaleString();

/** One area of the app: tick to include, open to see exactly which tables or files are in it. */
function AreaRow({ label, on, onToggle, stats, children, test }: { label: string; on: boolean; onToggle: () => void; stats: string; children: React.ReactNode; test: string }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="rounded-lg border" style={{ borderColor: on ? T.base : T.border }} data-area={test}>
      <div className="flex items-center gap-2 px-3 py-1.5 text-[12.5px]">
        <input type="checkbox" checked={on} onChange={onToggle} aria-label={label} />
        <button type="button" onClick={() => setOpen(!open)} className="flex min-w-0 flex-1 items-center gap-1.5 text-left" aria-expanded={open}>
          {open ? <ChevronDown size={13} aria-hidden /> : <ChevronRight size={13} aria-hidden />}
          <span className="truncate font-semibold" style={{ color: T.text }}>{label}</span>
          <span className="ml-auto shrink-0 text-[11px]" style={{ color: T.faint }}>{stats}</span>
        </button>
      </div>
      {open && <div className="max-h-52 overflow-y-auto border-t px-3 py-1.5" style={{ borderColor: T.border }}>{children}</div>}
    </div>
  );
}

function Section({ title, sub, all, none, onAll, children }: { title: string; sub: string; all: boolean; none: boolean; onAll: (v: boolean) => void; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex items-center gap-2 pt-1">
        <input type="checkbox" checked={all} ref={(el) => { if (el) el.indeterminate = !all && !none; }} onChange={(e) => onAll(e.target.checked)} aria-label={`All of ${title}`} />
        <span className="text-[13px] font-bold" style={{ color: T.text }}>{title}</span>
        <span className="text-[11.5px]" style={{ color: T.muted }}>{sub}</span>
      </div>
      {children}
    </div>
  );
}

function Picker({ open, onClose, onStart, busy }: { open: boolean; onClose: () => void; busy: boolean; onStart: (c: Choice) => void }) {
  const q = useQuery({ queryKey: ['platform-backup-options'], enabled: open, staleTime: 60_000,
    queryFn: async () => (await apiClient.get('/platform-backups/options')).data as Options });
  const o = q.data;
  const [full, setFull] = useState(true);
  const [dataSel, setDataSel] = useState<Set<string>>(new Set());
  const [fileSel, setFileSel] = useState<Set<string>>(new Set());
  const dataKeys = o?.data.areas.map((a) => a.key) ?? [];
  const fileKeys = o?.files.areas.map((a) => a.key) ?? [];
  useEffect(() => { if (o && open) { setFull(true); setDataSel(new Set(dataKeys)); setFileSel(new Set(fileKeys)); } },
    [o, open]); // eslint-disable-line react-hooks/exhaustive-deps
  const flip = (set: Set<string>, k: string) => { const n = new Set(set); if (n.has(k)) n.delete(k); else n.add(k); return n; };
  const dSel = full ? new Set(dataKeys) : dataSel;
  const fSel = full ? new Set(fileKeys) : fileSel;
  const est = (o?.data.areas ?? []).filter((a) => dSel.has(a.key)).reduce((n, a) => n + a.size, 0)
    + (o?.files.areas ?? []).filter((a) => fSel.has(a.key)).reduce((n, a) => n + a.size, 0);
  const allData = dataKeys.every((k) => dSel.has(k));
  const allFiles = fileKeys.every((k) => fSel.has(k));
  const choice: Choice = {
    data: dSel.size > 0, files: fSel.size > 0,
    data_areas: allData ? null : [...dSel], file_areas: allFiles ? null : [...fSel],
  };
  const nothing = !choice.data && !choice.files;
  const custom = (setter: () => void) => { setFull(false); setter(); };
  const radio = 'flex items-start gap-2 rounded-lg border px-3 py-2 text-[12.5px] cursor-pointer';
  return (
    <AnimatedModal isOpen={open} onClose={onClose} size="2xl" title="What to back up"
      subtitle="Everything you see here belongs to your organisation only. Open any part to see exactly what is in it."
      footer={
        <div className="flex w-full items-center justify-between gap-3">
          <span className="text-[12px]" style={{ color: T.muted }}>{o ? `About ${size(est)} · ${full || (allData && allFiles) ? 'full backup' : 'partial backup'} · schema always complete` : ''}</span>
          <div className="flex gap-2">
            <button type="button" onClick={onClose} className="rounded-md border px-3 py-1.5 text-[12.5px] font-semibold" style={{ borderColor: T.border, color: T.ink2 }}>Cancel</button>
            <button type="button" disabled={busy || !o || nothing} onClick={() => onStart(choice)} data-action="start-backup"
              className="rounded-md px-4 py-1.5 text-[12.5px] font-semibold text-white disabled:opacity-50" style={{ background: T.base }}>
              {busy ? 'Starting…' : 'Start backup'}
            </button>
          </div>
        </div>
      }>
      {!o ? <p className="px-5 py-4 text-[12.5px]" style={{ color: T.muted }}>{q.isError ? 'Could not load what can be backed up.' : 'Reading your data and files…'}</p> : (
        <div className="flex flex-col gap-3 px-5 py-4">
          <div className="grid gap-2 sm:grid-cols-2">
            <label className={radio} style={{ borderColor: full ? T.base : T.border, background: full ? T.soft : undefined }} data-mode="full">
              <input type="radio" name="bk-mode" checked={full} onChange={() => { setFull(true); setDataSel(new Set(dataKeys)); setFileSel(new Set(fileKeys)); }} className="mt-0.5" />
              <span>
                <span className="block font-semibold" style={{ color: T.text }}>Full backup: the whole app</span>
                <span className="block text-[11px]" style={{ color: T.faint }}>
                  Every part of the app, all {num(o.data.tables)} tables with their complete schema (about {num(o.data.rows)} rows), and all {num(o.files.count)} uploaded files · {size(o.data.size + o.files.size)}
                </span>
              </span>
            </label>
            <label className={radio} style={{ borderColor: !full ? T.base : T.border, background: !full ? T.soft : undefined }} data-mode="custom">
              <input type="radio" name="bk-mode" checked={!full} onChange={() => setFull(false)} className="mt-0.5" />
              <span>
                <span className="block font-semibold" style={{ color: T.text }}>Choose what to include</span>
                <span className="block text-[11px]" style={{ color: T.faint }}>Pick parts of the app and which uploaded files. The schema is still saved in full, so a restore rebuilds the whole app; parts you leave out are saved empty.</span>
              </span>
            </label>
          </div>

          <Section title="Data" sub={`${num(o.data.tables)} tables · about ${num(o.data.rows)} rows · ${size(o.data.size)}`}
            all={allData} none={dSel.size === 0} onAll={(v) => custom(() => setDataSel(v ? new Set(dataKeys) : new Set()))}>
            <div className="grid gap-1.5 lg:grid-cols-2">
              {o.data.areas.map((a) => (
                <AreaRow key={a.key} test={`data-${a.key}`} label={a.label} on={dSel.has(a.key)} onToggle={() => custom(() => setDataSel(flip(dSel, a.key)))}
                  stats={`${a.count} tables · ${num(a.rows ?? 0)} rows · ${size(a.size)}`}>
                  <table className="w-full text-[11.5px]">
                    <tbody>
                      {a.tables.map((t) => (
                        <tr key={t.name} style={{ color: T.ink2 }}>
                          <td className="truncate py-0.5 pr-2 font-mono text-[11px]">{t.name}</td>
                          <td className="whitespace-nowrap py-0.5 pr-2 text-right">{num(t.rows)} rows</td>
                          <td className="whitespace-nowrap py-0.5 text-right" style={{ color: T.faint }}>{size(t.size)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </AreaRow>
              ))}
            </div>
          </Section>

          <Section title="Uploaded files" sub={`${num(o.files.count)} files · ${size(o.files.size)}`}
            all={allFiles} none={fSel.size === 0} onAll={(v) => custom(() => setFileSel(v ? new Set(fileKeys) : new Set()))}>
            {o.files.areas.length === 0 ? <p className="text-[12px]" style={{ color: T.muted }}>No uploaded files yet.</p> : (
              <div className="grid gap-1.5 lg:grid-cols-2">
                {o.files.areas.map((a) => (
                  <AreaRow key={a.key} test={`files-${a.key}`} label={a.label} on={fSel.has(a.key)} onToggle={() => custom(() => setFileSel(flip(fSel, a.key)))}
                    stats={`${a.count} file${a.count === 1 ? '' : 's'} · ${size(a.size)}`}>
                    {a.files.map((f) => (
                      <div key={f.folder + f.name} className="flex items-center gap-2 py-0.5 text-[11.5px]" style={{ color: T.ink2 }}>
                        <span className="min-w-0 flex-1 truncate font-mono text-[11px]" title={`${f.folder}/${f.name}`}>{f.name}</span>
                        <span className="shrink-0 truncate" style={{ color: T.faint }} title={f.record}>{f.record}</span>
                        <span className="shrink-0" style={{ color: T.faint }}>{size(f.size)}</span>
                      </div>
                    ))}
                  </AreaRow>
                ))}
              </div>
            )}
          </Section>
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
  if (status === 403) return <p className="p-4 text-[13px]" style={{ color: T.muted }}>Backups are run by this organisation&apos;s Administrators.</p>;
  if (q.isError) return <p className="p-4 text-[13px]" style={{ color: T.danger }}>Could not load the backups.</p>;
  if (!q.data) return <p className="p-4 text-[13px]" style={{ color: T.muted }}>Loading backups…</p>;
  const { backups, settings } = q.data;
  const active = backups.find((b) => b.status === 'queued' || b.status === 'running');
  const last = backups.find((b) => b.status === 'done' && b.scope !== 'partial') ?? backups.find((b) => b.status === 'done');

  const start = async (choice: Choice) => {
    setBusy(true); setMsg(null);
    try {
      await apiClient.post('/platform-backups', choice);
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
          <p className="mt-0.5 text-[12.5px]" style={{ color: T.muted }}>Your organisation&apos;s data and uploaded files, in one archive. Nothing from any other organisation.</p>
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
              sub={last ? `${size(last.size_bytes)} · ${contents(last)}` : 'Press “Back up now”'} />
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
                    <td className="px-4 py-3" style={{ color: T.ink2 }}>{contents(b)}</td>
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
                            <div className="mb-1 text-[11px] font-bold uppercase tracking-wide" style={{ color: T.faint }}>Data</div>
                            {(b.databases ?? []).length === 0 ? <span style={{ color: T.muted }}>Not in this backup</span>
                              : (b.databases ?? []).map((d) => <div key={d.name}>{size(d.size)}{d.seconds != null ? ` · ${d.seconds} s` : ''} · complete schema
                                {b.selection?.data_areas ? <div style={{ color: T.muted }}>Parts with their rows: {b.selection.data_areas.join(', ')}{d.empty_tables ? ` (${d.empty_tables} other tables saved empty)` : ''}</div> : <div style={{ color: T.muted }}>Every part of the app, every row</div>}</div>)}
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
              <li>Only this organisation: its own data and the uploaded files its own records point to.</li>
              <li>The database schema (every table, index, link and sequence) is always saved in full, so a restore rebuilds the whole app. Parts you leave out are saved empty.</li>
              <li>Each file has a checksum and the record it belongs to.</li>
              <li>The server&apos;s secrets file (.env, with the encryption key) is not included; keep it safe separately.</li>
              <li>Restore is done on the server with <code>backend/scripts/restore_platform_backup.py</code>, never from this page.</li>
            </ul>
          </details>
        </div>
      </OneWindow>
    </div>
  );
}
