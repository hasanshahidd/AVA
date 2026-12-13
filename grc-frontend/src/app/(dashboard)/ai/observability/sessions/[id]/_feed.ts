'use client';

/** The chat's filters and how its turns load: like a chat, the latest page first (?tail=true), older pages put on top
 *  ("Load 20 earlier"); a jump to a turn that is not loaded starts from its page (and can load later ones). Private. */
import { keepPreviousData, useInfiniteQuery, type InfiniteData } from '@tanstack/react-query';
import { CHAT_PAGE, getChat, QK, type ChatItem, type ChatPage, type ChatTurn, type SubAgent } from '../../_api';
import { rangeWords } from '../../_ui';

/** The range chips: back from now; 'all' = the whole chat. */
export type ChatRange = '24h' | '48h' | '72h' | '7d' | 'all';
/** range: the chip picked (none: a custom since / until); start: the first turn to load (0-based, unfiltered), none = the latest. */
export type ChatFilter = { range?: ChatRange; since?: string; until?: string; only?: 'errors' | 'rule_hits'; q?: string; start?: number };

export const RANGE_CHIPS: { v: ChatRange; label: string; long: string; hours: number }[] = [
  { v: '24h', label: 'Last 24 h', long: 'the last 24 h', hours: 24 }, { v: '48h', label: '48 h', long: 'the last 48 h', hours: 48 },
  { v: '72h', label: '72 h', long: 'the last 72 h', hours: 72 }, { v: '7d', label: '7 days', long: 'the last 7 days', hours: 168 },
  { v: 'all', label: 'Whole chat', long: 'the whole chat', hours: 0 },
];
const HOUR = 3_600_000;

/** A chip's filter: since = now minus its hours (fixed when picked). */
export function chatRange(r: ChatRange): ChatFilter {
  const h = RANGE_CHIPS.find((c) => c.v === r)?.hours ?? 0;
  return { range: r, since: h ? new Date(Date.now() - h * HOUR).toISOString() : undefined, until: undefined };
}

// the AI Observability list's ranges to the chips: the same or the next longer one; past 7 days, the whole chat
const LIST_RANGE: Record<string, ChatRange> = { '15m': '24h', '1h': '24h', '24h': '24h', '2d': '48h', '3d': '72h', '7d': '7d' };

/** The chat's first filter from the link that opened the page: ?range= (the sessions list) or ?from=&to= (an app's
 *  session list on the asset); a `from` a chip's length back from now becomes that chip. Nothing: the whole chat. */
export function chatFilterFromUrl(range: string | null, from: string | null, to: string | null): ChatFilter {
  if (range) return chatRange(LIST_RANGE[range] ?? 'all');
  if (!from) return chatRange('all');
  const hours = (Date.now() - new Date(from).getTime()) / HOUR;
  const chip = to ? undefined : RANGE_CHIPS.find((c) => c.hours && Math.abs(c.hours - hours) <= Math.max(0.5, c.hours * 0.02));
  return chip ? chatRange(chip.v) : { since: from, until: to ?? undefined };
}

type PageParam = { offset: number; limit: number } | 'tail';

export function useChatFeed(sid: string, f: ChatFilter, canSearch: boolean) {
  const base = { since: f.since, until: f.until, only: f.only, q: canSearch && f.q ? f.q : undefined };
  return useInfiniteQuery({
    queryKey: QK.chatFeed(sid, { ...base, start: f.start ?? null }),
    initialPageParam: (f.start != null ? { offset: f.start, limit: CHAT_PAGE } : 'tail') as PageParam,
    queryFn: ({ pageParam }) => getChat(sid, pageParam === 'tail' ? { ...base, offset: 0, tail: true } : { ...base, ...pageParam }),
    getPreviousPageParam: (first): PageParam | undefined =>
      (first.offset > 0 ? { offset: Math.max(0, first.offset - CHAT_PAGE), limit: Math.min(CHAT_PAGE, first.offset) } : undefined),
    getNextPageParam: (last): PageParam | undefined => {
      const end = last.offset + last.turns.length;
      return last.turns.length && end < last.total ? { offset: end, limit: CHAT_PAGE } : undefined;
    },
    placeholderData: keepPreviousData,
  });
}

/** The loaded pages as one window: its turns (each once, oldest first), the sub-agents they started, and where it sits. */
export type ChatWindow = { turns: ChatTurn[]; agents: Record<string, SubAgent>; from: number; to: number; total: number; inSession: number;
  canRead: boolean; deleted: boolean };
export function windowOf(pages: ChatPage[]): ChatWindow | null {
  if (!pages.length) return null;
  const [first, last] = [pages[0], pages[pages.length - 1]];
  return {
    turns: Array.from(new Map(pages.flatMap((p) => p.turns).map((t) => [t.id, t])).values()),
    agents: Object.assign({}, ...pages.map((p) => p.agents ?? {})) as Record<string, SubAgent>,
    from: first.offset + 1, to: last.offset + last.turns.length, total: last.total, inSession: last.turns_in_session,
    canRead: last.can_read_content, deleted: last.content_deleted,
  };
}

/** "274 turns in this chat · showing the latest 40 · oldest first, newest at the bottom". */
export function countLine(f: ChatFilter, w: ChatWindow): string {
  const n = (x: number) => x.toLocaleString();
  if (!w.total) return f.since || f.until || f.only || f.q ? `No turns match (${n(w.inSession)} in this chat)` : 'No turns in this chat';
  const chip = RANGE_CHIPS.find((c) => c.v === f.range && c.hours);
  const custom = !f.range && (f.since || f.until) ? rangeWords(f.since, f.until) : null;
  const head = chip ? `Showing turns from ${chip.long} (${n(w.total)} of ${n(w.inSession)})`
    : custom ? `Showing turns from ${custom} (${n(w.total)} of ${n(w.inSession)})`
    : w.total !== w.inSession ? `${n(w.total)} of ${n(w.inSession)} turns match` : `${n(w.inSession)} turns in this chat`;
  const loaded = w.turns.length >= w.total ? '' : w.to >= w.total ? ` · showing the latest ${n(w.turns.length)}` : ` · showing turns ${n(w.from)}–${n(w.to)}`;
  return `${head}${loaded} · oldest first, newest at the bottom`;
}

/** The loaded chat without the lines `ids` (a delete shown before the server answers). */
export function withoutItems(data: InfiniteData<ChatPage>, ids: number[]): InfiniteData<ChatPage> {
  const drop = (items: ChatItem[]) => items.filter((i) => !ids.includes(i.id));
  return {
    ...data,
    pages: data.pages.map((p) => ({
      ...p,
      turns: p.turns.map((t) => ({ ...t, items: drop(t.items) })),
      agents: p.agents && Object.fromEntries(Object.entries(p.agents).map(([k, a]) => [k, { ...a, items: drop(a.items) }])),
    })),
  };
}
