'use client';

/** The chat's side window (right, 560 px; the chat stays visible beside it). A background task: what it says, the
 *  step that started it (GET /sessions/{id}/calls/{tool-use-id}, administrators) with a link to that step in the chat,
 *  its result and, for a sub-agent, everything the sub-agent did. Another session's message: who sent it and all of
 *  it. A sub-agent's step clicked in the chat: its task, its own timeline and its report. Esc closes; focus stays inside. */
import { isAxiosError } from 'axios';
import { useEffect, useId, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { useQuery } from '@tanstack/react-query';
import { ArrowRight, X } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import { QK, getCall, type ChatItem, type SubAgent } from '../../_api';
import { Loading, shortWhen } from '../../_ui';
import type { ChatDetail } from './_detail_ctx';
import { FoldText, Note, Timeline, eventInfo, stepCount } from './_timeline';
import { CallDetail, StepSummary, type ToolCall } from './_tool_step';

const FOCUSABLE = 'a[href],button:not([disabled]),input,select,textarea,[tabindex]:not([tabindex="-1"])';
const NOT_READ = 'This step was not read yet: it may be older than the days read so far. Pick a longer range on the AI Observability page to read older days.';

/** The window: a light backdrop that closes it, the panel with its title, Esc and a focus trap. */
function Shell({ title, sub, onClose, children }: { title: ReactNode; sub?: ReactNode; onClose: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  const titleId = useId();
  useEffect(() => {
    const back = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    ref.current?.querySelector<HTMLElement>('[data-drawer-close]')?.focus();
    return () => back?.focus();
  }, []);
  const onKey = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key === 'Escape') { e.stopPropagation(); onClose(); return; }
    if (e.key !== 'Tab' || !ref.current) return;
    const all = Array.from(ref.current.querySelectorAll<HTMLElement>(FOCUSABLE));
    if (!all.length) return;
    const [first, last] = [all[0], all[all.length - 1]];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  };
  return createPortal(
    <div className="fixed inset-0 z-50" data-chat-drawer>
      <div className="absolute inset-0 bg-[#0F172A]/10" onClick={onClose} aria-hidden />
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby={titleId} onKeyDown={onKey}
        className="absolute inset-y-0 right-0 flex w-[560px] max-w-full flex-col border-l bg-white shadow-2xl" style={{ borderColor: T.border }}>
        <div className="flex items-start gap-2 border-b px-4 py-3" style={{ borderColor: T.border }}>
          <div className="min-w-0 flex-1">
            <h2 id={titleId} className="m-0 text-[14px] font-semibold" style={{ color: T.text }}>{title}</h2>
            {sub && <p className="m-0 mt-0.5 flex flex-wrap items-center gap-x-2 text-[11.5px]" style={{ color: T.muted }}>{sub}</p>}
          </div>
          <button type="button" onClick={onClose} aria-label="Close" data-drawer-close
            className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-md hover:bg-[#F1F4F6] ${focusRing}`} style={{ color: T.muted }}>
            <X size={16} aria-hidden />
          </button>
        </div>
        <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto px-4 py-3">{children}</div>
      </div>
    </div>,
    document.body,
  );
}

function Part({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="min-w-0">
      <h3 className="m-0 mb-1.5 text-[10.5px] font-bold uppercase tracking-[.05em]" style={{ color: T.muted }}>{title}</h3>
      {children}
    </section>
  );
}

const plainBox = (shown: string) => (
  <div className="whitespace-pre-wrap rounded-md border bg-[#F8FAFC] p-2.5 text-[12.5px] leading-relaxed [overflow-wrap:anywhere]" style={{ borderColor: T.border, color: T.text }}>{shown}</div>
);

/** A step: its line, a link to it in the chat, what it was asked and its result, then the sub-agent it started. */
function CallBody({ call, agent, agents, turnIdx, onGoTo }: {
  call: ToolCall; agent?: SubAgent | null; agents: Record<string, SubAgent>; turnIdx?: number | null; onGoTo: (idx: number) => void;
}) {
  return (
    <>
      <div className="flex min-w-0 items-center gap-1.5 rounded-md border px-2 py-1.5 text-[12px]" style={{ borderColor: T.border }}>
        <StepSummary c={call} />
      </div>
      {turnIdx != null && (
        <button type="button" onClick={() => onGoTo(turnIdx)}
          className={`inline-flex w-fit items-center gap-1 border-0 bg-transparent p-0 text-[12px] font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>
          Go to that step in the chat (turn {turnIdx}) <ArrowRight size={13} aria-hidden />
        </button>
      )}
      <CallDetail c={call} />
      {agent && (
        <Part title={`What the sub-agent did (${stepCount(agent.items)} steps)`}>
          {agent.items.length ? (
            <div className="min-w-0 border-l-2 pl-2.5" style={{ borderColor: T.soft }}>
              <Timeline items={agent.items} agents={agents} showAll={false} nested />
            </div>
          ) : <p className="m-0 text-[12px]" style={{ color: T.faint }}>None of its steps were kept.</p>}
        </Part>
      )}
    </>
  );
}

const errStatus = (e: unknown) => (isAxiosError(e) ? e.response?.status : undefined);

/** The step a background task's notice names, looked up by its id. */
function StartedBy({ sid, callId, canRead, agents, onGoTo }: { sid: string; callId: string; canRead: boolean; agents: Record<string, SubAgent>; onGoTo: (idx: number) => void }) {
  const q = useQuery({ queryKey: QK.call(sid, callId), queryFn: () => getCall(sid, callId), enabled: canRead, retry: (n, e) => n < 2 && (errStatus(e) ?? 500) >= 500 });
  if (!canRead) return <p className="m-0 text-[12px]" style={{ color: T.muted }}>Only administrators see the step that started it.</p>;
  if (q.isLoading) return <Loading what="the step that started it" />;
  if (q.isError || !q.data) {
    const st = errStatus(q.error);
    const msg = st === 404 ? NOT_READ : st === 403 ? 'Only administrators see the step that started it.' : 'Could not load the step that started it.';
    return (
      <p className="m-0 text-[12px]" style={{ color: T.muted }}>{msg}{st !== 404 && st !== 403 && (
        <button type="button" onClick={() => q.refetch()} className={`ml-1 border-0 bg-transparent p-0 font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>Try again</button>
      )}</p>
    );
  }
  const d = q.data;
  const input = d.items.find((i) => i.role === 'tool_input');
  const output = d.items.find((i) => i.role === 'tool_output');
  const call: ToolCall = { id: d.call_id, tool: d.tool ?? input?.tool ?? output?.tool ?? 'tool', input, output };
  return <CallBody call={call} agent={d.agent} agents={agents} turnIdx={d.turn_idx} onGoTo={onGoTo} />;
}

function EventBody({ it, sid, canRead, agents, onGoTo }: { it: ChatItem; sid: string; canRead: boolean; agents: Record<string, SubAgent>; onGoTo: (idx: number) => void }) {
  const e = eventInfo(it.text);
  const [raw, setRaw] = useState(false);
  const rawId = useId();
  const peer = e.kind === 'Message from another session';
  return (
    <>
      {peer && e.from && <p className="m-0 text-[12.5px]" style={{ color: T.ink2 }}>From <b style={{ color: T.text }}>{e.from}</b></p>}
      <Part title={peer ? 'The message' : 'What it says'}>
        {e.body ? <FoldText text={e.body} render={plainBox} /> : <p className="m-0 text-[12px]" style={{ color: T.faint }}>No text.</p>}
        <Note it={it} />
        <button type="button" onClick={() => setRaw((v) => !v)} aria-expanded={raw} aria-controls={rawId}
          className={`mt-1.5 border-0 bg-transparent p-0 text-[11.5px] font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>
          {raw ? 'Hide the raw text' : 'Show the raw text'}
        </button>
        {raw && <pre id={rawId} className="m-0 mt-1 max-h-[360px] overflow-auto whitespace-pre-wrap rounded-md border bg-[#F8FAFC] p-2.5 font-mono text-[11px] [overflow-wrap:anywhere]"
          style={{ borderColor: T.border, color: T.text }}>{it.text}</pre>}
      </Part>
      {e.callId && (
        <Part title="Started by, and its output">
          <StartedBy sid={sid} callId={e.callId} canRead={canRead} agents={agents} onGoTo={onGoTo} />
        </Part>
      )}
    </>
  );
}

/** The side window for what `detail` names. */
export function ChatDrawer({ detail, sid, agents, canRead, onClose, onGoTo }: {
  detail: ChatDetail; sid: string; agents: Record<string, SubAgent>; canRead: boolean; onClose: () => void; onGoTo: (idx: number) => void;
}) {
  if (detail.kind === 'call') {
    const c = detail.call;
    const aid = c.output?.agent;
    const when = c.input?.at ?? c.output?.at;
    return (
      <Shell title="Sub-agent" onClose={onClose} sub={<>{c.output?.tool_status === 'error' && <b style={{ color: T.danger }}>failed</b>}{when && <span>{shortWhen(when)}</span>}</>}>
        <CallBody call={c} agent={aid ? agents[aid] ?? { id: aid, items: [] } : null} agents={agents} onGoTo={onGoTo} />
      </Shell>
    );
  }
  const e = eventInfo(detail.item.text);
  return (
    <Shell title={e.kind} onClose={onClose}
      sub={<>{e.status && <span>Status: <b style={{ color: T.ink2 }}>{e.status}</b></span>}{detail.item.at && <span>{shortWhen(detail.item.at)}</span>}</>}>
      <EventBody key={detail.item.text} it={detail.item} sid={sid} canRead={canRead} agents={agents} onGoTo={onGoTo} />
    </Shell>
  );
}
