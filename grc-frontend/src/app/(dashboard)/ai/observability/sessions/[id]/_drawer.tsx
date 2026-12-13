'use client';

/** The chat's side window (right, 560 px; the chat stays visible beside it). A sub-agent or background task, read like
 *  a report: its title, kind, status, when it began, ended and how long it took, the prompts where it started and
 *  finished; then its Task and its Result as Markdown and, for a sub-agent, its own steps folded the chat's way. The
 *  app's own launch notices and ids are left out. Another session's message: who sent it and the message. Esc closes;
 *  focus stays inside. */
import { isAxiosError } from 'axios';
import { useId, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { useQuery } from '@tanstack/react-query';
import { ArrowRight, X } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import { QK, getCall, type BackgroundTask, type ChatItem, type SubAgent } from '../../_api';
import { useTrap } from '../../_dialog';
import { Loading, shortWhen } from '../../_ui';
import { useChat, type ChatDetail } from './_detail_ctx';
import { Markdown, Note, Timeline, eventInfo, isLaunchNotice, stepCount, taskOfNotice } from './_timeline';
import { SUB_TOOLS, argOf, dur, failedCall, kindOf, type ToolCall } from './_tool_step';

const NOT_READ = 'This step is in older days that are not copied from the PC yet. Ask for them on the Sessions list (Date range, Custom dates).';

/** The window: a light backdrop that closes it, the panel with its title, Esc and a focus trap. */
export function Shell({ title, sub, onClose, children }: { title: ReactNode; sub?: ReactNode; onClose: () => void; children: ReactNode }) {
  const { ref, onKeyDown } = useTrap(onClose);
  const titleId = useId();
  return createPortal(
    <div className="fixed inset-0 z-50" data-chat-drawer>
      <div className="absolute inset-0 bg-[#0F172A]/10" onClick={onClose} aria-hidden />
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby={titleId} onKeyDown={onKeyDown}
        className="absolute inset-y-0 right-0 flex w-[560px] max-w-full flex-col border-l bg-white shadow-2xl" style={{ borderColor: T.border }}>
        <div className="flex items-start gap-2 border-b px-4 py-3" style={{ borderColor: T.border }}>
          <div className="min-w-0 flex-1">
            <h2 id={titleId} className="m-0 text-[14.5px] font-semibold leading-snug [overflow-wrap:anywhere]" style={{ color: T.text }}>{title}</h2>
            {sub && <div className="m-0 mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11.5px]" style={{ color: T.muted }}>{sub}</div>}
          </div>
          <button type="button" onClick={onClose} aria-label="Close" data-drawer-close data-autofocus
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
      <h3 className="m-0 mb-1.5 text-[11px] font-bold uppercase tracking-[.05em]" style={{ color: T.muted }}>{title}</h3>
      {children}
    </section>
  );
}
const Faint = ({ children }: { children: ReactNode }) => <p className="m-0 text-[12px]" style={{ color: T.faint }}>{children}</p>;
const prose = 'min-w-0 text-[13px] leading-relaxed [overflow-wrap:anywhere]';

type Status = BackgroundTask['status'];
export const STATUS: Record<Status, { label: string; c: string; bg: string }> = {
  running: { label: 'Running', c: T.base, bg: T.soft }, done: { label: 'Done', c: T.success, bg: '#ECFDF5' },
  failed: { label: 'Failed', c: T.danger, bg: '#FEF2F2' }, stopped: { label: 'Stopped', c: T.ink2, bg: T.track },
  unknown: { label: 'No finish seen', c: T.ink2, bg: T.track },
};
export function StatusChip({ s }: { s: Status }) {
  return <span className="rounded-full px-2 py-[1px] text-[11px] font-semibold" style={{ color: STATUS[s].c, background: STATUS[s].bg }}>{STATUS[s].label}</span>;
}

const errStatus = (e: unknown) => (isAxiosError(e) ? e.response?.status : undefined);
/** A sub-agent's report as the app returns it, without the ids and usage the app adds after it. */
const cleanReport = (s: string) => s.replace(/<usage>[\s\S]*?(<\/usage>|$)/gi, '').replace(/^\s*agentId:[\s\S]*$/m, '').trim();
const lastReply = (items?: ChatItem[]) => [...(items ?? [])].reverse().find((i) => i.role === 'reply');
const statusOf = (s?: string) => (!s ? undefined : /complet|done|success/i.test(s) ? 'done' : /fail|error/i.test(s) ? 'failed' : /kill|stop|cancel/i.test(s) ? 'stopped' : undefined);

/** A sub-agent or background task: from the step that started it, its finish notice or the session's task list. */
function TaskPanel({ sid, canRead, agents, onGoTo, onClose, task, call, notice }: {
  sid: string; canRead: boolean; agents: Record<string, SubAgent>; onGoTo: (idx: number) => void; onClose: () => void;
  task?: BackgroundTask; call?: ToolCall; notice?: ChatItem;
}) {
  const { bg, promptOf } = useChat();
  const e = notice ? eventInfo(notice.text) : null;
  const t = task ?? (call ? bg.bySpan.get(call.id) : undefined) ?? (notice && e ? taskOfNotice(bg, notice, e) : undefined);
  const callId = call?.id ?? t?.started_span_id ?? t?.id ?? e?.callId;
  const q = useQuery({ queryKey: QK.call(sid, callId ?? ''), queryFn: () => getCall(sid, callId ?? ''), enabled: !call && !!callId && canRead,
    retry: (n, err) => n < 2 && (errStatus(err) ?? 500) >= 500 });
  const fetched = q.data;
  const c: ToolCall | undefined = call ?? (fetched ? {
    id: fetched.call_id, tool: fetched.tool ?? 'tool',
    input: fetched.items.find((i) => i.role === 'tool_input'), output: fetched.items.find((i) => i.role === 'tool_output'),
  } : undefined);
  const agentId = c?.output?.agent ?? t?.agent_id ?? undefined;
  const agent: SubAgent | null = (agentId ? agents[agentId] : undefined) ?? fetched?.agent ?? null;
  const isAgent = (c && SUB_TOOLS.includes(c.tool)) || t?.kind === 'agent' || !!agent;
  const launched = !!t || isLaunchNotice(c?.output?.text);
  const title = t?.title ?? (c && argOf(c, 'description')) ?? e?.title ?? (canRead ? (isAgent ? 'Sub-agent' : 'Background task') : 'Title hidden');
  const type = c ? argOf(c, 'subagent_type') : undefined;
  const command = c && kindOf(c.tool) === 'cmd' ? argOf(c, 'command') ?? argOf(c, 'cmd') : undefined;
  const leading = agent ? agent.items.findIndex((i) => i.role !== 'prompt') : -1;
  const taskText = (c && argOf(c, 'prompt')) ?? agent?.items.find((i) => i.role === 'prompt')?.text;
  const report = lastReply(agent?.items);
  const output = c?.output && !isLaunchNotice(c.output.text) ? cleanReport(c.output.text) : undefined;
  const result = e?.result || report?.text || output || t?.summary || (e?.kind === 'Background task' ? e.summary : undefined);
  const status: Status = t?.status ?? statusOf(e?.status) ?? (c && failedCall(c) ? 'failed' : c?.output && !launched ? 'done' : 'unknown');
  const began = t?.started_at ?? c?.input?.at;
  const ended = t?.ended_at ?? (launched ? notice?.at : c?.output?.at);
  const took = t?.duration_ms ?? (!launched ? c?.input?.tool_ms ?? c?.output?.tool_ms : null);
  const startedIdx = t?.started_turn_idx ?? fetched?.turn_idx ?? null;
  const finishedIdx = t?.finished_turn_idx ?? null;
  const steps = agent ? agent.items.slice(Math.max(0, leading)).filter((i) => i !== report) : [];
  const go = (idx: number | null, what: string) => (idx == null ? null : (
    <button type="button" onClick={() => onGoTo(idx)} className={`inline-flex items-center gap-1 border-0 bg-transparent p-0 font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>
      {what} prompt {promptOf(idx) ?? `(turn ${idx})`}<ArrowRight size={12} aria-hidden />
    </button>
  ));
  const sub = (
    <>
      <StatusChip s={status} />
      <span>{isAgent ? `Sub-agent${type ? ` · ${type}` : ''}` : command != null || t?.kind === 'command' ? 'Command' : 'Step'}</span>
      {launched && <span>· started in the background</span>}
    </>
  );
  return (
    <Shell title={title} sub={sub} onClose={onClose}>
      <dl className="m-0 grid grid-cols-[auto_1fr] gap-x-4 gap-y-0.5 text-[12.5px]" data-task-facts>
        {began && <><dt style={{ color: T.muted }}>Began</dt><dd className="m-0 tabular-nums" style={{ color: T.text }}>{shortWhen(began)}</dd></>}
        {ended && <><dt style={{ color: T.muted }}>Ended</dt><dd className="m-0 tabular-nums" style={{ color: T.text }}>{shortWhen(ended)}</dd></>}
        {took != null && <><dt style={{ color: T.muted }}>Took</dt><dd className="m-0 tabular-nums" style={{ color: T.text }}>{dur(took)}</dd></>}
      </dl>
      {(startedIdx != null || finishedIdx != null) && (
        <p className="m-0 flex flex-wrap gap-x-4 text-[12.5px]">{go(startedIdx, 'Started in')}{finishedIdx != null && finishedIdx !== startedIdx && go(finishedIdx, 'Finished in')}</p>
      )}
      {!canRead && <Faint>Only administrators read what it was asked and what it returned.</Faint>}
      {canRead && !call && q.isLoading && <Loading what="its task and steps" />}
      {canRead && !call && q.isError && <Faint>{errStatus(q.error) === 404 ? NOT_READ : 'Could not load the step that started it.'}</Faint>}
      {canRead && command != null && (
        <Part title="Command">
          <pre className="m-0 max-h-[240px] overflow-auto whitespace-pre-wrap rounded-md bg-[#F6F7F9] p-2.5 font-mono text-[12px] [overflow-wrap:anywhere]" style={{ color: T.text }}>{command}</pre>
        </Part>
      )}
      {canRead && (
        <Part title="Result">
          {result ? <div className={prose} style={{ color: T.text }}><Markdown text={result} />{report && <Note it={report} />}</div>
            : <Faint>{status === 'running' ? 'Still running: no result yet.' : 'No result was kept.'}</Faint>}
        </Part>
      )}
      {canRead && command == null && taskText && <Part title="Task"><div className={prose} style={{ color: T.text }}><Markdown text={taskText} /></div></Part>}
      {canRead && agent && (
        <Part title={`Its steps (${stepCount(agent.items)})`}>
          {steps.length ? <Timeline items={steps} agents={agents} showAll={false} nested worked />
            : <Faint>None of its steps were kept.</Faint>}
        </Part>
      )}
    </Shell>
  );
}

/** Another session's or a sub-agent's message, or a notice from the app. */
function MessagePanel({ it, onClose }: { it: ChatItem; onClose: () => void }) {
  const e = eventInfo(it.text);
  const title = e.kind === 'Message from another session' ? `Message from ${e.from ?? 'another session'}`
    : e.kind === 'Message from a sub-agent' ? `Message from sub-agent ${e.from ?? ''}`.trim() : 'Notice from the app';
  return (
    <Shell title={title} onClose={onClose} sub={it.at ? <span className="tabular-nums">{shortWhen(it.at)}</span> : undefined}>
      {e.body ? <div className={prose} style={{ color: T.text }}><Markdown text={e.body} /></div> : <Faint>No text.</Faint>}
      <Note it={it} />
    </Shell>
  );
}

/** The side window for what `detail` names. */
export function ChatDrawer({ detail, sid, agents, canRead, onClose, onGoTo }: {
  detail: ChatDetail; sid: string; agents: Record<string, SubAgent>; canRead: boolean; onClose: () => void; onGoTo: (idx: number) => void;
}) {
  const common = { sid, canRead, agents, onGoTo, onClose };
  if (detail.kind === 'call') return <TaskPanel key={detail.call.id} {...common} call={detail.call} />;
  if (detail.kind === 'task') return <TaskPanel key={detail.task.id} {...common} task={detail.task} />;
  return eventInfo(detail.item.text).kind === 'Background task'
    ? <TaskPanel key={detail.item.id} {...common} notice={detail.item} />
    : <MessagePanel key={detail.item.id} it={detail.item} onClose={onClose} />;
}
