'use client';

/** "Still reading this PC's AI history": the CAIVA agent (or the agentless scan) reads each AI program's history on a
 *  PC in parts, the last 24 hours first. While any part is unread, every tab shows how far it is instead of looking
 *  empty. Private. */
import { useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { CheckCircle2, Clock, Loader2, X, XCircle } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import { DEFAULT_STREAM, QK, getSources, type Filters, type Source, type SyncProgress } from './_api';
import { Empty, SourceMark, shortWhen } from './_ui';

const MAX_ROWS = 4;                       // more programs reading than this: one summary line
const READING_LINE = "CAIVA copies each AI app's chats from the PC: new chats every minute and the last 24 hours on its own. Older days are copied only after someone asks for them (Date range, Custom dates).";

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

const HIDDEN_KEY = 'ai-obs-reading-hidden';
/** What is being read: each program with work left, and the older days asked of it (a new range = a new part). */
const readingParts = (rows: Source[]) => rows.map((s) => `${s.id}${s.sync?.range ? `@${s.sync.range.since}` : ''}`);

/** The parts the user closed the banner on (this tab only); it stays closed while nothing new starts reading. */
function useHiddenParts(): [string[], (parts: string[]) => void] {
  const [hidden, setHidden] = useState<string[]>([]);
  useEffect(() => {
    try { setHidden(JSON.parse(sessionStorage.getItem(HIDDEN_KEY) ?? '[]') as string[]); } catch { /* storage blocked or bad value: the banner shows */ }
  }, []);
  const hide = (parts: string[]) => {
    try { sessionStorage.setItem(HIDDEN_KEY, JSON.stringify(parts)); } catch { /* storage blocked: hidden until reload */ }
    setHidden(parts);
  };
  return [hidden, hide];
}

/** The banner above every tab: one row per PC and program still being read (one summary line past MAX_ROWS). */
export function ReadingBanner({ rows }: { rows: Source[] }) {
  const [open, setOpen] = useState(false);
  const [hidden, hide] = useHiddenParts();
  const parts = readingParts(rows);
  if (!rows.length || parts.every((x) => hidden.includes(x))) return null;
  const all = overall(rows);
  const pcs = new Set(rows.map(hostOf)).size;
  const many = rows.length > MAX_ROWS;
  return (
    <section role="status" aria-live="polite" className="relative mb-3 rounded-xl border py-2 pl-3 pr-9" style={{ borderColor: T.border, background: T.soft }} data-obs-reading={rows.length}>
      <button type="button" onClick={() => hide(parts)} aria-label="Hide reading progress" title="Hide until something new starts reading"
        className={`absolute right-2 top-1.5 flex h-6 w-6 items-center justify-center rounded-md hover:bg-white ${focusRing}`} style={{ color: T.muted }} data-obs-reading-close>
        <X size={14} aria-hidden />
      </button>
      <p className="m-0 flex flex-wrap items-center gap-x-2 gap-y-1 text-[12px]" style={{ color: T.ink2 }}>
        <Loader2 size={14} className="animate-spin" style={{ color: T.base }} aria-hidden />
        {many ? (
          <>
            <b style={{ color: T.text }}>Reading the AI history of {rows.length} programs on {pcs} PC{pcs === 1 ? '' : 's'}{all.total ? `: ${pctText(all.percent)}` : ''}</b>
            {all.total > 0 && <Bar percent={all.percent} label={`AI history read: ${Math.round(all.percent)}%`} />}
            {all.total > 0 && <span className="tabular-nums" style={{ color: T.muted }}>{gb(all.done)} of {gb(all.total)}</span>}
            {rows.some((s) => s.sync?.ahead != null) && (
              <span className="font-semibold" style={{ color: rows.every(recentReady) ? T.success : T.base }}>
                · last 24 h read on {rows.filter(recentReady).length} of {rows.length}
              </span>)}
            <button type="button" className={`ml-1 font-semibold hover:underline ${focusRing}`} style={{ color: T.base }} onClick={() => setOpen((o) => !o)} aria-expanded={open}>
              {open ? 'Hide each' : 'Show each'}
            </button>
          </>
        ) : <span>{READING_LINE}</span>}
      </p>
      {many && <p className="m-0 mt-0.5 pl-[22px] text-[11.5px]" style={{ color: T.muted }}>{READING_LINE}</p>}
      {(!many || open) && (
        <ul className="m-0 mt-1.5 flex list-none flex-col gap-1 p-0">
          {rows.map((s) => {
            return (
              <li key={s.id} className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[12px]" data-obs-reading-row={s.id}>
                <SourceMark catalogueKey={s.catalogue_key} name={s.label} size={16} />
                <span className="font-semibold" style={{ color: T.text }}>{hostOf(s)}</span>
                <span style={{ color: T.ink2 }}>{s.label}</span>
                <RowParts s={s} />
              </li>
            );
          })}
        </ul>
      )}
    </section>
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

