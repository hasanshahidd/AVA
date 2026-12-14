'use client';

/** Older days on a PC are read only when a user confirms. For a range older than the last 24 hours: a bar when some
 *  PC has history it has not copied back that far, picking it in the date picker asks the PCs (POST /read-older), then
 *  one status line per PC
 *  from its programs' sync.range: asked when and by whom, picked up by the PC or not yet, how much is read. Private. */
import { useEffect, useState } from 'react';
import { isAxiosError } from 'axios';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { CheckCircle2, Clock, Loader2, XCircle } from 'lucide-react';
import { T, focusRing, utc } from '@/lib/interactive/tokens';
import { errText, readOlder, stopReadOlder, type Range, type SyncProgress } from './_api';
import { gb } from './_reading';
import { dayTime, shortWhen } from './_ui';

/** One program on one PC whose history may hold the range. */
export type OlderTarget = { app: string; host: string; hostId?: number | null; sync?: SyncProgress | null };
const DAY_MS = 86_400_000;
export const RANGE_MS: Record<Range, number> = { '15m': 9e5, '1h': 36e5, '24h': DAY_MS, '2d': 2 * DAY_MS, '3d': 3 * DAY_MS, '7d': 7 * DAY_MS,
  '14d': 14 * DAY_MS, '30d': 30 * DAY_MS, '60d': 60 * DAY_MS, '90d': 90 * DAY_MS };
/** Where a page range starts (ISO), as the server reads it: now minus the range. */
export const rangeSince = (r: Range) => new Date(Date.now() - RANGE_MS[r]).toISOString();
const SLACK_MS = 60_000;
const OLDER_SLACK_MS = 5 * 60_000;
const ms = (iso?: string | null) => utc(iso)?.getTime() ?? NaN;

/** It has history it has not read, and no request already reaches back to `since`. */
const needsAsk = (t: OlderTarget, since: string) => {
  const y = t.sync;
  if (!y || y.total <= y.done) return false;
  return !y.range || ms(y.range.since) > ms(since) + SLACK_MS;
};

type Status = { host: string; hostId?: number | null; pc?: SyncProgress['pc']; since: string; askedAt?: string | null; by?: string | null; sentAt: string | null; total: number | null; left: number | null; done: boolean };

/** Per PC, its programs' requests summed: picked up only when all were; sizes only when all are measured. */
function statusOf(targets: OlderTarget[]): Status[] {
  const by = new Map<string, NonNullable<SyncProgress['range']>[]>();
  targets.forEach((t) => { if (t.sync?.range) by.set(t.host, [...(by.get(t.host) ?? []), t.sync.range]); });
  return Array.from(by, ([host, rs]) => {
    const first = targets.find((t) => t.host === host);
    const latest = [...rs].sort((a, b) => ms(b.asked_at) - ms(a.asked_at))[0];
    const sum = (k: 'total' | 'left') => (rs.every((r) => r[k] != null) ? rs.reduce((n, r) => n + (r[k] ?? 0), 0) : null);
    return {
      host, hostId: first?.hostId, pc: targets.find((t) => t.host === host && t.sync?.pc)?.sync?.pc, since: [...rs].sort((a, b) => ms(a.since) - ms(b.since))[0].since, askedAt: latest.asked_at, by: latest.asked_by,
      sentAt: rs.every((r) => r.sent_at) ? [...rs].sort((a, b) => ms(b.sent_at) - ms(a.sent_at))[0].sent_at ?? null : null,
      total: sum('total'), left: sum('left'), done: rs.every((r) => r.left === 0),
    };
  });
}

/** One request's journey on one PC: Asked -> picked up at the PC's next check-in (about a minute when it is on) ->
 *  copying (sized by the PC) -> Done. It ends early, with no spinner, when the PC's agent was removed; it pauses
 *  while the PC is off (no check-in for 15 min). Until Done it can be stopped (what was copied stays). */
function StatusLine({ s }: { s: Status }) {
  const qc = useQueryClient();
  const stop = useMutation({ mutationFn: () => stopReadOlder({ host_id: s.hostId ?? undefined }), onSuccess: () => qc.invalidateQueries({ queryKey: ['ai-obs'] }) });
  const state = s.done ? 'done' : s.pc?.state === 'removed' ? 'removed' : s.pc?.state === 'offline' ? 'offline' : s.sentAt ? 'copying' : 'waiting';
  const icon = state === 'done' ? <CheckCircle2 size={13} aria-hidden style={{ color: T.success }} />
    : state === 'removed' ? <XCircle size={13} aria-hidden style={{ color: T.danger }} />
    : state === 'offline' ? <Clock size={13} aria-hidden style={{ color: T.muted }} />
    : <Loader2 size={13} className="animate-spin" aria-hidden style={{ color: T.base }} />;
  const where = state === 'done' ? <b style={{ color: T.success }}>Done: every older day asked for is copied</b>
    : state === 'removed' ? <b style={{ color: T.danger }}>Stopped: the CAIVA agent on {s.host} was removed{s.pc?.at ? ` ${shortWhen(s.pc.at)}` : ''}, so these days can&apos;t be copied</b>
    : state === 'offline' ? <span>Paused: {s.host} has not checked in{s.pc?.at ? ` since ${shortWhen(s.pc.at)}` : ''}. Copying goes on when it is back on</span>
    : state === 'waiting' ? <span>Waiting for {s.host} to pick it up (at its next check-in, about a minute when it is on)</span>
    : s.total == null ? <span>{s.host} picked it up {shortWhen(s.sentAt)} · working out how much there is</span>
    : <span className="tabular-nums">{s.host} picked it up {shortWhen(s.sentAt)} · copying {gb(s.total - (s.left ?? 0))} of {gb(s.total)}</span>;
  return (
    <p className="m-0 flex flex-wrap items-center gap-x-1.5" data-obs-older-status={state}>
      {icon}
      <span><b style={{ color: T.text }}>{s.host}</b>, older days back to {dayTime(s.since)}:</span>
      {s.askedAt && <span>asked {shortWhen(s.askedAt)}{s.by ? ` by ${s.by}` : ''} ·</span>}
      {where}
      {state !== 'done' && s.hostId != null && (
        <button type="button" onClick={() => stop.mutate()} disabled={stop.isPending}
          className={`ml-1 rounded-md border bg-white px-1.5 py-[1px] text-[11.5px] font-semibold hover:bg-[#F1F4F6] ${focusRing}`} style={{ borderColor: T.border, color: T.ink2 }} data-obs-older-stop>
          {stop.isPending ? 'Stopping…' : state === 'removed' ? 'Clear' : 'Stop'}
        </button>
      )}
      {stop.isError && <span role="alert" style={{ color: T.danger }}>{errText(stop.error)}</span>}
    </p>
  );
}

/** The status lines for a range starting at `since` (nothing for the last 24 hours, which are always read).
 *  `autoAsk`: the user picked this range in the date picker: when it reaches past what is copied, the PCs are asked
 *  at once (no extra bar or dialog), and only the real progress of that copy shows here. */
export function OlderDays({ since, targets, hostId, sourceId, autoAsk = false }: { since?: string; targets: OlderTarget[]; hostId?: number; sourceId?: number; autoAsk?: boolean }) {
  const qc = useQueryClient();
  const ask = useMutation({ mutationFn: (from: string) => readOlder({ since: from, host_id: hostId, source_id: sourceId }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['ai-obs'] }) });
  const [askedFor, setAskedFor] = useState<string | null>(null);
  // a range counts as older only when it starts well before the last 24 hours (the 24 h range itself never does)
  const older = !!since && ms(since) < Date.now() - DAY_MS - OLDER_SLACK_MS;
  const unread = older && since ? targets.filter((t) => needsAsk(t, since)) : [];
  const want = autoAsk && unread.length > 0 && since !== askedFor ? since : null;
  useEffect(() => {
    if (!want) return;
    setAskedFor(want);
    ask.mutate(want);
  }, [want]); // eslint-disable-line react-hooks/exhaustive-deps -- once per picked range
  if (!older || !since) return null;
  const status = statusOf(targets);
  const denied = isAxiosError(ask.error) && ask.error.response?.status === 403;
  if (!status.length && !ask.isPending && !ask.isError) return null;
  return (
    <div className="flex flex-col gap-1 rounded-lg border px-3 py-2 text-[12px]" style={{ borderColor: T.border, background: T.soft, color: T.ink2 }} data-obs-older>
      {ask.isPending && <p className="m-0 flex items-center gap-1.5"><Loader2 size={13} className="animate-spin" aria-hidden style={{ color: T.base }} />Asking the PCs to copy back to {dayTime(since)}…</p>}
      {ask.isError && <p role="alert" className="m-0 font-semibold" style={{ color: T.danger }}>
        {denied ? 'Only administrators can ask PCs for older days, so this range shows what is already copied.' : errText(ask.error)}</p>}
      <div role="status" aria-live="polite" className="flex flex-col gap-0.5">{status.map((s) => <StatusLine key={s.host} s={s} />)}</div>
    </div>
  );
}
