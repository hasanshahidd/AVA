'use client';

/** The chat's filters and how its turns load: like a chat, the latest page first (?tail=true), older pages after it
 *  as you scroll; a jump to a turn that is not loaded starts from its page (and can load later ones). Private. */
import { keepPreviousData, useInfiniteQuery, type InfiniteData } from '@tanstack/react-query';
import { CHAT_PAGE, getChat, QK, type ChatItem, type ChatPage, type ChatTurn, type SubAgent } from '../../_api';

/** The chat's filters: only: some turns; q: text search (administrators); start: the first turn to load (0-based,
 *  unfiltered), none = the latest. A session always shows its whole chat; the time range is on the Sessions list. */
export type ChatFilter = { only?: 'errors' | 'rule_hits'; q?: string; start?: number };

type PageParam = { offset: number; limit: number } | 'tail';

export function useChatFeed(sid: string, f: ChatFilter, canSearch: boolean) {
  const base = { only: f.only, q: canSearch && f.q ? f.q : undefined };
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
