'use client';

/** What the chat's side window shows (a background task, another session's message or a sub-agent's step), the hook a
 *  timeline line uses to open it, and what every line of the chat may need: the background tasks by where they began
 *  and ended, a jump to a turn and a turn's prompt number. Its own file so the timeline and the window do not import
 *  each other. */
import { createContext, useContext } from 'react';
import type { BackgroundTask, ChatItem } from '../../_api';
import type { ToolCall } from './_tool_step';

export type ChatDetail = { kind: 'event'; item: ChatItem } | { kind: 'call'; call: ToolCall } | { kind: 'task'; task: BackgroundTask };

export const DetailContext = createContext<(d: ChatDetail) => void>(() => undefined);
export const useOpenDetail = () => useContext(DetailContext);

/** Deletes chat lines by id (the chat removes them at once and puts them back if the server refuses); null: not offered. */
export const DeleteContext = createContext<((ids: number[]) => void) | null>(null);

/** The session's background tasks by the step that started them, the notice that ended them and their agent id. */
export type BgIndex = { bySpan: Map<string, BackgroundTask>; byItem: Map<number, BackgroundTask>; byAgent: Map<string, BackgroundTask> };
export function bgIndex(tasks?: BackgroundTask[]): BgIndex {
  const list = tasks ?? [];
  return {
    bySpan: new Map(list.map((t) => [t.started_span_id ?? t.id, t])),
    byItem: new Map(list.flatMap((t) => (t.finished_item_id != null ? [[t.finished_item_id, t] as const] : []))),
    byAgent: new Map(list.flatMap((t) => (t.agent_id ? [[t.agent_id, t] as const] : []))),
  };
}

/** jump: show a turn (by its number in the session); promptOf: the person's prompt a turn belongs to (machine-begun
 *  turns belong to the prompt before them). */
export type ChatCtx = { bg: BgIndex; jump: (idx: number) => void; promptOf: (idx: number) => number | null };
export const ChatContext = createContext<ChatCtx>({ bg: bgIndex(), jump: () => undefined, promptOf: () => null });
export const useChat = () => useContext(ChatContext);
