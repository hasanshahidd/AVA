'use client';

/** "Still reading this PC's AI history": the CAIVA agent (or the agentless scan) reads each AI program's history on a
 *  PC in parts, the last 24 hours first. While any part is unread, every tab shows how far it is instead of looking
 *  empty. Private. */
import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { CheckCircle2, Clock, Loader2, XCircle } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import { DEFAULT_STREAM, QK, getSources, getWaitingPcs, type Filters, type Source, type SyncProgress } from './_api';
import { Empty, SourceMark, shortWhen } from './_ui';


export const gb = (n: number) => (n >= 1e9 ? `${(n / 1e9).toFixed(1)} GB` : n >= 1e6 ? `${(n / 1e6).toFixed(0)} MB` : `${Math.max(1, Math.round(n / 1e3))} KB`);
export const pctText = (p: number) => `${p.toFixed(p < 10 ? 1 : 0)}%`;
const READY_BELOW = 1e6;                  // a live session is always a little ahead: under this the last 24 h count as read
/** Agents >= 1.4.4 read the last 24 hours, then only the older days a user picks: reading = either is unfinished.
 *  Older agents read the whole history: reading = under 100%. */
export const syncReading = (y?: SyncProgress | null) => !!y && y.pc?.state !== 'removed' && y.pc?.state !== 'offline' && (y.ahead != null
  ? y.ahead >= READY_BELOW || (!!y.range && (y.range.left == null || y.range.left > 0))
  : y.total > 0 && (y.percent ?? 0) < 100);
export const isReading = (s: Source) => syncReading(s.sync);
export const shortDay = (iso: string) => new Date(iso).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
/** The picked older days: percent read, or null while the PC measures them. */
export const rangePct = (y: SyncProgress) => (y.range?.total ? (100 * (y.range.total - (y.range.left ?? y.range.total))) / y.range.total : null);
export const hostOf = (s: Source) => s.host_asset_name || s.host_name || 'this PC';
/** The last 24 hours (and anything new) are read: only older history is left. False when not known. */
export const recentReady = (s: Source) => s.sync?.ahead != null && s.sync.ahead < READY_BELOW;

/** "Last 24 h: up to date" / "Last 24 h: still copying, 310 MB to go" (nothing for an agent that does not report it). */
export function RecentState({ s }: { s: Source }) {
  if (s.sync?.ahead == null) return null;
  return recentReady(s)
    ? <span className="font-semibold" style={{ color: T.success }}>Last 24 h: up to date</span>
    : <span className="font-semibold" style={{ color: T.base }}>Last 24 h: still copying, {gb(s.sync.ahead)} to go</span>;
}

/** The sources a tab's PC / Source / Stream filters keep. */
export const inScope = (s: Source, f: Filters) =>
  (!f.host_id || s.host_asset_id === f.host_id) && (!f.source_id || s.id === f.source_id) && (!f.stream || (s.stream ?? DEFAULT_STREAM) === f.stream)
  && (!f.app || (s.catalogue_key ?? s.label) === f.app) && (!f.model || s.models.includes(f.model));

/** The /sources list; while a history is being read it refreshes every 10 s, else every minute. */
export function useSources() {
  return useQuery({
    queryKey: QK.sources, queryFn: getSources,
    refetchInterval: (q) => (q.state.data?.sources.some(isReading) ? 10_000 : 60_000),
  });
}

/** What is being read, summed: an older agent's whole history; a newer one's picked days (the last 24 h have no total). */
function overall(rows: Source[]) {
  let done = 0, total = 0;
  for (const s of rows) {
    const y = s.sync;
    if (!y) continue;
    if (y.ahead == null) { done += y.done; total += y.total; } else if (y.range?.total) { total += y.range.total; done += y.range.total - (y.range.left ?? y.range.total); }
  }
  return { done, total, percent: total ? (100 * done) / total : 0 };
}

/** One program's reading: "Last 24 h: 30 MB left" and, for days a user picked, their own bar with their real size. */
function RowParts({ s }: { s: Source }) {
  const y = s.sync;
  if (!y) return null;
  if (y.ahead == null) {                  // an older agent: one bar for the whole history
    const p = y.percent ?? 0;
    return (<>
      <Bar percent={p} label={`${s.label} on ${hostOf(s)}: ${Math.round(p)}% read`} />
      <span className="font-semibold tabular-nums" style={{ color: T.text }}>{pctText(p)}</span>
      <span className="tabular-nums" style={{ color: T.muted }}>{gb(y.done)} of {gb(y.total)}</span>
    </>);
  }
  const rp = rangePct(y);
  return (<>
    <RecentState s={s} />
    {y.range && (y.range.left == null || y.range.left > 0) && (<>
      <span style={{ color: T.muted }}>· older days back to {shortDay(y.range.since)} (asked):</span>
      {rp == null ? <span style={{ color: T.muted }}>waiting for the PC to say how much there is</span> : (<>
        <Bar percent={rp} label={`${s.label} on ${hostOf(s)}, since ${shortDay(y.range.since)}: ${Math.round(rp)}% read`} />
        <span className="font-semibold tabular-nums" style={{ color: T.text }}>{pctText(rp)}</span>
        <span className="tabular-nums" style={{ color: T.muted }}>copied, {gb((y.range.total ?? 0) - (y.range.left ?? 0))} of {gb(y.range.total ?? 0)}</span>
      </>)}
    </>)}
  </>);
}

export function Bar({ percent, label, width = 120 }: { percent: number; label: string; width?: number }) {
  return (
    <span className="inline-block h-1.5 shrink-0 overflow-hidden rounded-full" style={{ width, background: T.track }} role="progressbar"
      aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(percent)} aria-label={label}>
      <span className="block h-full rounded-full transition-[width] duration-700" style={{ width: `${Math.max(3, percent)}%`, background: T.base }} />
    </span>
  );
}

/** PCs whose new agent checks in but has sent no AI history yet: "waiting", never a blank page. */
export function WaitingBanner() {
  const q = useQuery({ queryKey: QK.waitingPcs, queryFn: getWaitingPcs, refetchInterval: 15_000 });
  const pcs = q.data?.pcs ?? [];
  if (!pcs.length) return null;
  return (
    <section role="status" aria-live="polite" className="mb-3 rounded-xl border px-3 py-2" style={{ borderColor: T.border, background: T.soft }} data-obs-waiting={pcs.length}>
      <p className="m-0 flex flex-wrap items-center gap-x-2 gap-y-1 text-[12px]" style={{ color: T.ink2 }}>
        <Loader2 size={14} className="animate-spin" style={{ color: T.base }} aria-hidden />
        <b style={{ color: T.text }}>Waiting for the first AI read from {pcs.length === 1 ? pcs[0].name : `${pcs.length} PCs`}</b>
        <span style={{ color: T.muted }}>
          {pcs.length === 1 && pcs[0].installed_at ? `Agent installed ${shortWhen(pcs[0].installed_at)}. ` : ''}
          The last 24 hours of chats come first, then older history. This page updates by itself.
        </span>
      </p>
      {pcs.length > 1 && (
        <p className="m-0 mt-1 text-[11.5px]" style={{ color: T.muted }}>
          {pcs.map((p) => `${p.name}${p.installed_at ? ` (installed ${shortWhen(p.installed_at)})` : ''}`).join(' · ')}
        </p>
      )}
    </section>
  );
}

/** The last 24 hours, small, at the end of the tab row: a green tick when every app's last 24 h is copied, else a
 *  spinner with the real bytes still to copy (no made-up bar: the PC reports what is left, not a total). It opens a
 *  short list with each app. Nothing for a tenant with no agent-read apps. */
export function ReadingChip({ rows }: { rows: Source[] }) {
  const [open, setOpen] = useState(false);
  const tracked = rows.filter((s) => s.sync?.ahead != null && s.sync.pc?.state !== 'removed');
  if (!tracked.length) return null;
  const busy = tracked.filter((s) => !recentReady(s) && s.sync?.pc?.state !== 'offline');
  const left = busy.reduce((n, s) => n + (s.sync?.ahead ?? 0), 0);
  return (
    <div className="relative" data-obs-reading-chip={busy.length ? 'copying' : 'ready'}>
      <button type="button" onClick={() => setOpen((o) => !o)} aria-expanded={open} aria-haspopup="true"
        title={busy.length ? 'Copying the last 24 hours from the PCs' : 'Every app\'s last 24 hours are copied'}
        className={`inline-flex items-center gap-1.5 rounded-md border bg-white px-2.5 py-1.5 text-[12px] font-semibold ${focusRing}`} style={{ borderColor: T.border, color: busy.length ? T.base : T.success }}>
        {busy.length ? <Loader2 size={13} className="animate-spin" aria-hidden /> : <CheckCircle2 size={13} aria-hidden />}
        Last 24 h{busy.length ? <span className="font-normal tabular-nums" style={{ color: T.ink2 }}>· {gb(left)} to go</span> : <span className="font-normal" style={{ color: T.ink2 }}>· up to date</span>}
      </button>
      {open && (
        <div role="status" className="absolute right-0 top-full z-30 mt-1 w-[360px] rounded-lg border bg-white p-2.5 text-[12px] shadow-lg" style={{ borderColor: T.border, color: T.ink2 }} data-obs-reading-list>
          <p className="m-0 mb-1.5" style={{ color: T.muted }}>New chats are copied every minute; the last 24 hours come first after an agent is installed.</p>
          <ul className="m-0 flex list-none flex-col gap-1 p-0">
            {tracked.map((s) => (
              <li key={s.id} className="flex flex-wrap items-center gap-x-1.5">
                <SourceMark catalogueKey={s.catalogue_key} name={s.label} size={14} />
                <b style={{ color: T.text }}>{s.label}</b><span style={{ color: T.muted }}>on {hostOf(s)}</span><RowParts s={s} />
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}


export type ReadingNote = { title: string; body: string; percent: number };

/** What an empty tab says while a source in its filters is still being read (null when none is). */
export function useReadingNote(f: Filters): ReadingNote | null {
  const { data } = useQuery({ queryKey: QK.sources, queryFn: getSources });
  const rows = (data?.sources ?? []).filter((s) => isReading(s) && inScope(s, f));
  if (!rows.length) return null;
  const hosts = Array.from(new Set(rows.map(hostOf)));
  const { percent } = overall(rows);
  const who = hosts.length === 1 ? `${hosts[0]}'s` : `${hosts.length} PCs'`;
  if (rows.every(recentReady))            // nothing recent is waiting: an empty recent range really had no AI use
    return { title: `${who[0].toUpperCase()}${who.slice(1)} last 24 hours are read; the older days you picked: ${pctText(percent)}`, percent,
      body: 'Nothing in this range yet. The older days appear as the PC reads them (after someone asked for them).' };
  return { title: `Still reading ${who} AI history (${pctText(percent)})`, percent,
    body: 'Sessions appear as they are read: the last 24 hours first, then older days.' };
}

/** The empty state of a tab while the history is being read. */
export function StillReading({ note }: { note: ReadingNote }) {
  return (
    <div data-obs-still-reading>
      <Empty title={note.title} action={<span className="flex items-center gap-2"><Loader2 size={14} className="animate-spin" style={{ color: T.base }} aria-hidden />
        <Bar percent={note.percent} label={`AI history read: ${Math.round(note.percent)}%`} width={180} /></span>}>
        {note.body}
      </Empty>
    </div>
  );
}

/** What of this app CAIVA has copied from the PC, in one line: who copies it and how often, the last 24 hours, and the
 *  older days (copied only when someone asks for them, with "Read back to…" in the line below this one). */
export function Coverage({ source }: { source: Source }) {
  const y = source.sync;
  if (!y) return null;
  const host = hostOf(source);
  const by = y.origin === 'agentless' ? 'the agentless scan, at each scan' : 'the CAIVA agent, every minute';
  const pc = y.pc?.state;
  const r = y.range;
  const olderDone = !!r && r.total != null && (r.left ?? 0) <= 0;
  const recent = y.ahead == null
    ? <span>whole history {y.percent != null ? `${Math.round(y.percent)}% copied` : 'being measured'}</span>
    : recentReady(source)
      ? <span className="inline-flex items-center gap-1" style={{ color: T.success }}><CheckCircle2 size={12} aria-hidden />last 24 h copied</span>
      : pc === 'removed' || pc === 'offline' ? <span>last 24 h: {gb(y.ahead)} not copied yet</span>
        : <span className="inline-flex items-center gap-1" style={{ color: T.base }}><Loader2 size={12} className="animate-spin" aria-hidden />last 24 h: {gb(y.ahead)} still to copy</span>;
  const older = y.ahead == null ? null : olderDone ? `older days copied back to ${shortWhen(r?.since)}`
    : r ? `older days back to ${shortWhen(r.since)} asked for (see below)` : 'older days: not copied unless asked for (pick Custom dates)';
  return (
    <p className="m-0 flex flex-wrap items-center gap-x-1.5 gap-y-0.5 text-[12px]" style={{ color: T.ink2 }} data-session-coverage>
      {pc === 'removed' ? <XCircle size={13} aria-hidden style={{ color: T.danger }} /> : pc === 'offline' ? <Clock size={13} aria-hidden style={{ color: T.muted }} /> : null}
      <span><b style={{ color: T.text }}>{host}</b>: copied by {by}</span>
      {y.at && <span style={{ color: T.muted }}>(last {shortWhen(y.at)})</span>}
      {pc === 'removed' && <b style={{ color: T.danger }}>· its agent was removed: nothing new is copied</b>}
      {pc === 'offline' && <span>· the PC is off or offline{y.pc?.at ? ` since ${shortWhen(y.pc.at)}` : ''}</span>}
      <span>·</span>{recent}{older && <span>· {older}</span>}
    </p>
  );
}

