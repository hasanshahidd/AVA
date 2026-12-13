'use client';

/** What the chat's side window shows (a background task's or another session's message, or a sub-agent's step),
 *  and the hook a timeline line uses to open it. Its own file so the timeline and the window do not import each other. */
import { createContext, useContext } from 'react';
import type { ChatItem } from '../../_api';
import type { ToolCall } from './_tool_step';

export type ChatDetail = { kind: 'event'; item: ChatItem } | { kind: 'call'; call: ToolCall };

export const DetailContext = createContext<(d: ChatDetail) => void>(() => undefined);
export const useOpenDetail = () => useContext(DetailContext);

/** Deletes chat lines by id (the chat removes them at once and puts them back if the server refuses); null: not offered. */
export const DeleteContext = createContext<((ids: number[]) => void) | null>(null);
