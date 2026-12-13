'use client';

/** Older days on a PC are read only when a user confirms. For a range older than the last 24 hours: a bar when some
 *  PC has history it has not copied back that far ("Older days on HP-PC aren't copied yet. Copy back to 6 Dec, 09:00…"),
 *  a confirm dialog that asks the PCs (POST /read-older) and shows what each was asked, then one status line per PC
 *  from its programs' sync.range: asked when and by whom, picked up by the PC or not yet, how much is read. Private. */
import { useEffect, useState } from 'react';
import { isAxiosError } from 'axios';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { CheckCircle2, Clock, History, Loader2, XCircle } from 'lucide-react';
import { T, focusRing, utc } from '@/lib/interactive/tokens';
import { errText, readOlder, stopReadOlder, type Range, type ReadOlderPc, type SyncProgress } from './_api';
import { Modal } from './_dialog';
import { gb } from './_reading';
import { btn, dayTime, shortWhen } from './_ui';

/** One program on one PC whose history may hold the range. */
export type OlderTarget = { app: string; host: string; hostId?: number | null; sync?: SyncProgress | null };
const DAY_MS = 86_400_000;
export const RANGE_MS: Record<Range, number> = { '15m': 9e5, '1h': 36e5, '24h': DAY_MS, '2d': 2 * DAY_MS, '3d': 3 * DAY_MS, '7d': 7 * DAY_MS,
  '14d': 14 * DAY_MS, '30d': 30 * DAY_MS, '60d': 60 * DAY_MS, '90d': 90 * DAY_MS };
/** Where a page range starts (ISO), as the server reads it: now minus the range. */
export const rangeSince = (r: Range) => new Date(Date.now() - RANGE_MS[r]).toISOString();
const SLACK_MS = 60_000;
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

const who = (hosts: string[]) => (hosts.length === 1 ? hosts[0] : hosts.length === 2 ? `${hosts[0]} and ${hosts[1]}` : `${hosts[0]} and ${hosts.length - 1} more PCs`);

function Result({ pcs }: { pcs: ReadOlderPc[] }) {
  if (!pcs.length) return <p className="m-0">No PC needed asking: these days are already read.</p>;
  return (
    <ul className="m-0 flex list-none flex-col gap-2 p-0" data-obs-older-result>
      {pcs.map((p) => (
        <li key={p.host_id} className="rounded-md border px-2.5 py-1.5" style={{ borderColor: T.border }}>
          <b style={{ color: T.text }}>{p.host_name ?? `PC ${p.host_id}`}</b> <span style={{ color: T.muted }}>({p.origin === 'agentless' ? 'agentless' : 'agent'})</span>
          {p.apps.length > 0 && <p className="m-0">Asked to read: {p.apps.join(', ')}</p>}
          {p.all_read.length > 0 && <p className="m-0" style={{ color: T.muted }}>Already fully read: {p.all_read.join(', ')}</p>}
          {p.note && <p className="m-0" style={{ color: T.muted }}>{p.note}</p>}
        </li>
      ))}
    </ul>
  );
}

function AskDialog({ since, unread, hostId, sourceId, onClose }: { since: string; unread: OlderTarget[]; hostId?: number; sourceId?: number; onClose: () => void }) {
  const qc = useQueryClient();
  const ask = useMutation({ mutationFn: () => readOlder({ since, host_id: hostId, source_id: sourceId }), onSuccess: () => qc.invalidateQueries({ queryKey: ['ai-obs'] }) });
  const hosts = Array.from(new Set(unread.map((t) => t.host)));
  const agentless = hosts.length === 1 && unread.every((t) => t.sync?.origin === 'agentless');
  const subject = hosts.length > 1 ? 'their CAIVA agents and agentless scans' : agentless ? `CAIVA's agentless scan of ${hosts[0]}` : 'the CAIVA agent';
  const denied = isAxiosError(ask.error) && ask.error.response?.status === 403;
  const primary = `${btn} !py-1.5`;
  return (
    <Modal title={ask.isSuccess ? 'Asked to copy older days' : 'Copy older days?'} onClose={onClose}
      footer={ask.isSuccess ? <button type="button" className={primary} style={{ borderColor: T.border }} onClick={onClose} data-autofocus>Close</button> : (
        <>
          <button type="button" className={primary} style={{ borderColor: T.border }} onClick={onClose}>Cancel</button>
          <button type="button" className={primary} style={{ borderColor: T.base, background: T.base, color: '#fff' }} disabled={ask.isPending} onClick={() => ask.mutate()} data-autofocus>
            {ask.isPending ? 'Asking…' : 'Copy'}
          </button>
        </>
      )}>
      {ask.isSuccess ? <Result pcs={ask.data.pcs} /> : (
        <>
          <p className="m-0">Older days on <b style={{ color: T.text }}>{who(hosts)}</b> aren&apos;t copied yet. Ask <b style={{ color: T.text }}>{subject}</b> to copy back to <b style={{ color: T.text }}>{dayTime(since)}</b>?</p>
          <p className="m-0 mt-2">{hosts.length > 1 ? 'Agent PCs pick it up at their next check-in (about a minute when the PC is on); agentless PCs are read now with their saved login.' : agentless ? 'The agentless scan reads the PC now with its saved login.' : 'The agent picks it up at its next check-in (about a minute when the PC is on).'} The progress shows above the sessions as it copies, and it can be stopped.</p>
          {ask.isError && <p role="alert" className="m-0 mt-2 font-semibold" style={{ color: T.danger }}>
            {denied ? 'Only administrators can ask PCs to read older days.' : errText(ask.error)}</p>}
        </>
      )}
    </Modal>
  );
}

/** The bar and status lines for a range starting at `since` (nothing for the last 24 hours, which are always read).
 *  `autoAsk`: a range the user just picked: when it reaches past what is copied, the ask pops up at once. */
export function OlderDays({ since, targets, hostId, sourceId, autoAsk = false }: { since?: string; targets: OlderTarget[]; hostId?: number; sourceId?: number; autoAsk?: boolean }) {
  const [asking, setAsking] = useState(false);
  const older = !!since && ms(since) < Date.now() - DAY_MS;
  const unread = older && since ? targets.filter((t) => needsAsk(t, since)) : [];
  const ask = autoAsk && unread.length > 0;
  useEffect(() => { if (ask) setAsking(true); }, [ask, since]);
  if (!older || !since) return null;
  const status = statusOf(targets);
  if (!unread.length && !status.length && !asking) return null;
  return (
    <div className="flex flex-col gap-1 rounded-lg border px-3 py-2 text-[12px]" style={{ borderColor: T.border, background: T.soft, color: T.ink2 }} data-obs-older>
      {unread.length > 0 && (
        <p className="m-0 flex flex-wrap items-center gap-x-2 gap-y-1">
          <History size={14} aria-hidden style={{ color: T.base }} />
          <span>Older days on <b style={{ color: T.text }}>{who(Array.from(new Set(unread.map((t) => t.host))))}</b> aren&apos;t copied yet, so this range may be missing sessions.</span>
          <button type="button" onClick={() => setAsking(true)} aria-haspopup="dialog"
            className={`rounded-md border bg-white px-2 py-[2px] font-semibold hover:bg-[#F1F4F6] ${focusRing}`} style={{ borderColor: T.base, color: T.base }} data-obs-older-ask>
            Copy back to {dayTime(since)}…
          </button>
        </p>
      )}
      <div role="status" aria-live="polite" className="flex flex-col gap-0.5">{status.map((s) => <StatusLine key={s.host} s={s} />)}</div>
      {asking && <AskDialog since={since} unread={unread} hostId={hostId} sourceId={sourceId} onClose={() => setAsking(false)} />}
    </div>
  );
}
