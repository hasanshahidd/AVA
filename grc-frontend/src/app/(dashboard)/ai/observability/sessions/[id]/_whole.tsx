'use client';

/** A chat that began before the last 24 hours: the agent first copies only its last 24 hours, so opening it asks the
 *  PC (once) for the rest, back to the chat's start, and shows the real progress until the whole chat is here.
 *  Agents that read whole histories (no `ahead`) and the gateway / OpenTelemetry need none of it. */
import { useEffect, useRef } from 'react';
import { isAxiosError } from 'axios';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { CheckCircle2, Loader2 } from 'lucide-react';
import { T, utc } from '@/lib/interactive/tokens';
import { errText, readOlder, type SessionDetail, type SyncProgress } from '../../_api';
import { gb, hostOf } from '../../_reading';
import { dayTime } from '../../_ui';

const DAY_MS = 86_400_000;
const SLACK_MS = 60_000;
const ms = (iso?: string | null) => utc(iso)?.getTime() ?? NaN;
/** While the earlier messages are copied, the session page refreshes this often. */
export const WHOLE_CHAT_REFRESH_MS = 15_000;

/** Whether this chat's earlier part is still on the PC only (not asked for, or asked and not all copied). */
export function wholeChatPending(d: SessionDetail): boolean {
  return partlyCopied(d.session.started_at, d.source?.sync);
}

/** The same test for a chat's start and its program's sync (the Sessions list marks such chats). */
export function partlyCopied(startedAt: string | null, y?: SyncProgress | null): boolean {
  const start = ms(startedAt);
  if (!y || y.ahead == null || !(start < Date.now() - DAY_MS)) return false;
  return !y.range || ms(y.range.since) > start + SLACK_MS || y.range.left == null || y.range.left > 0;
}

export function WholeChat({ d }: { d: SessionDetail }) {
  const qc = useQueryClient();
  const asked = useRef(false);
  const s = d.session, src = d.source, y = src?.sync;
  const start = ms(s.started_at);
  const needAsk = !!y && y.ahead != null && start < Date.now() - DAY_MS && (!y.range || ms(y.range.since) > start + SLACK_MS);
  const ask = useMutation({ mutationFn: () => readOlder({ since: s.started_at ?? '', source_id: src?.id }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['ai-obs'] }) });
  useEffect(() => {
    if (!needAsk || asked.current || !src?.id || !s.started_at) return;
    asked.current = true;
    ask.mutate();
  }, [needAsk, src?.id, s.started_at]); // eslint-disable-line react-hooks/exhaustive-deps -- once per opened chat
  // each time the PC reports more of it copied, the conversation (paged separately) reloads to show the new messages
  const left = y?.range?.left;
  useEffect(() => {
    if (left != null) qc.invalidateQueries({ queryKey: ['ai-obs'], predicate: (x) => x.queryKey[1] !== 'session' });
  }, [left, qc]);
  if (!src || !y || y.ahead == null || !(start < Date.now() - DAY_MS)) return null;
  const host = hostOf(src);
  const r = y.range;
  const done = !!r && !needAsk && r.left === 0;
  if (done) {
    return (
      <p className="m-0 flex items-center gap-1.5 text-[12px]" style={{ color: T.success }} data-obs-whole-chat="done">
        <CheckCircle2 size={13} aria-hidden /> Whole chat copied from {host}, back to its start {dayTime(s.started_at)}.
      </p>
    );
  }
  const denied = isAxiosError(ask.error) && ask.error.response?.status === 403;
  const line = ask.isError
    ? (denied ? `This chat began ${dayTime(s.started_at)}; only its last 24 hours are copied. An administrator can open it to copy the rest.` : errText(ask.error))
    : !r || ask.isPending ? `Asking ${host} for this chat's earlier messages, back to ${dayTime(s.started_at)}…`
    : !r.sent_at ? `Waiting for ${host} to pick it up (at its next check-in, about a minute when it is on). Until then only the last 24 hours show.`
    : r.total == null ? `${host} is working out how much of this chat is left to copy…`
    : `Copying this chat's earlier messages from ${host}: ${gb(r.total - (r.left ?? 0))} of ${gb(r.total)}. They appear here as they arrive.`;
  return (
    <p role="status" aria-live="polite" className="m-0 flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-[12px]"
      style={{ borderColor: T.border, background: T.soft, color: ask.isError ? T.danger : T.ink2 }} data-obs-whole-chat={ask.isError ? 'error' : 'copying'}>
      {!ask.isError && <Loader2 size={13} className="animate-spin" aria-hidden style={{ color: T.base }} />}
      {line}
    </p>
  );
}
