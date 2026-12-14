'use client';

/** What happened after a prompt, in the order it happened, read like the AI app shows it: the AI's words as normal dark
 *  text; between them every run of steps (thinking and tool calls) as ONE gray line ("Ran 4 commands, read 2 files ›")
 *  that opens below to a thin-bordered list, one row per step; a sub-agent or a background task as its own gray line;
 *  messages no person typed (a background task's finish notice, another session's message) as gray lines too; prompts
 *  the person sent while the AI worked as bubbles at that point. Colour carries the hierarchy: the conversation is
 *  dark, everything else gray. Works for any AI app's lines. Private. */
import { useState, type ReactNode } from 'react';
import ReactMarkdown, { type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { Bot, ChevronDown, ChevronRight, FileText, Image as ImageIcon } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import type { BackgroundTask, ChatItem, SubAgent } from '../../_api';
import { shortWhen } from '../../_ui';
import { Deletable } from './_delete';
import { useChat, useOpenDetail } from './_detail_ctx';
import { StepRow, SUB_TOOLS, argOf, dur, failedCall, kindOf, masked, plainStep, type StepKind, type ToolCall } from './_tool_step';

/** Answer Markdown at chat size: no page-size headings; code and tables scroll inside the column. */
const head = (size: string) => function Heading({ children }: { children?: ReactNode }) {
  return <p className={`mb-1 mt-3 font-semibold leading-snug first:mt-0 ${size}`} style={{ color: T.text }}>{children}</p>;
};
export const MD: Components = {
  h1: head('text-[15px]'), h2: head('text-[14.5px]'), h3: head('text-[14px]'), h4: head('text-[14px]'), h5: head('text-[13px]'), h6: head('text-[13px]'),
  p: ({ children }) => <p className="my-1.5 first:mt-0 last:mb-0">{children}</p>,
  ul: ({ children }) => <ul className="my-1.5 list-disc pl-5">{children}</ul>,
  ol: ({ children }) => <ol className="my-1.5 list-decimal pl-5">{children}</ol>,
  li: ({ children }) => <li className="my-0.5">{children}</li>,
  a: ({ href, children }) => <a href={href} target="_blank" rel="noopener noreferrer" className="font-semibold hover:underline" style={{ color: T.base }}>{children}</a>,
  blockquote: ({ children }) => <blockquote className="my-1.5 border-l-2 pl-3" style={{ borderColor: T.border, color: T.ink2 }}>{children}</blockquote>,
  pre: ({ children }) => (
    <pre className="my-2 max-w-full overflow-x-auto rounded-md border bg-[#F8FAFC] p-2.5 font-mono text-[12px] leading-snug [&_code]:bg-transparent [&_code]:p-0 [&_code]:text-[#0F172A]"
      style={{ borderColor: T.border }}>{children}</pre>
  ),
  code: ({ children }) => <code className="rounded bg-[#F1F5F9] px-1 py-[1px] font-mono text-[12px] text-[#014A81] [overflow-wrap:anywhere]">{children}</code>,
  table: ({ children }) => <div className="my-2 max-w-full overflow-x-auto"><table className="border-collapse text-[12px]">{children}</table></div>,
  th: ({ children }) => <th className="border !px-2 !py-1 text-left font-semibold" style={{ borderColor: T.border, background: T.subtle }}>{children}</th>,
  td: ({ children }) => <td className="border !px-2 !py-1 align-top" style={{ borderColor: T.border }}>{children}</td>,
  hr: () => <hr className="my-3" style={{ borderColor: T.line }} />,
};

const FOLD_CHARS = 6000, FOLD_LINES = 60, FOLD_SLACK = 400;
/** Where a long text is cut for its first view (a line end within 6,000 characters / 60 lines); null: show it whole. */
function foldPoint(s: string): number | null {
  let end = Math.min(s.length, FOLD_CHARS);
  let nl = -1;
  for (let n = 0; n < FOLD_LINES; n += 1) {             // the 60th line end, -1 when there are fewer lines
    nl = s.indexOf('\n', nl + 1);
    if (nl < 0) break;
  }
  if (nl >= 0 && nl < end) end = nl;
  if (s.length - end < FOLD_SLACK) return null;            // only a little more: show it all
  const lineEnd = s.lastIndexOf('\n', end);
  return lineEnd > end * 0.6 ? lineEnd : end;
}

/** A long text's first part, then "Show 3,400 more characters" (and back). `render` draws the part shown. */
export function FoldText({ text, render }: { text: string; render: (shown: string) => ReactNode }) {
  const [all, setAll] = useState(false);
  const at = foldPoint(text);
  if (at == null) return <>{render(text)}</>;
  return (
    <>
      {render(all ? text : `${text.slice(0, at).trimEnd()} …`)}
      <button type="button" onClick={() => setAll((v) => !v)} aria-expanded={all}
        className={`mt-1 cursor-pointer border-0 bg-transparent p-0 text-[12px] font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>
        {all ? 'Show less' : `Show ${(text.length - at).toLocaleString()} more characters`}
      </button>
    </>
  );
}
const plain = (shown: string) => <div className="whitespace-pre-wrap [overflow-wrap:anywhere]">{shown}</div>;
/** A cut inside a code block would turn the rest of the page into code: close it. */
const closeFence = (s: string) => ((s.match(/^\s*```/gm)?.length ?? 0) % 2 ? `${s}\n\`\`\`` : s);
/** Markdown at chat size (a long text folded). */
export function Markdown({ text }: { text: string }) {
  return <FoldText text={text} render={(shown) => <ReactMarkdown remarkPlugins={[remarkGfm]} components={MD}>{closeFence(shown)}</ReactMarkdown>} />;
}

/** Only what changes how a line reads (secrets hidden, text shortened); "personal data hidden" is said once for the chat. */
export function Note({ it }: { it: ChatItem }) {
  const n = masked({ ...it, pii_masked: false });
  return n ? <p className="m-0 mt-0.5 text-[10.5px]" style={{ color: T.muted }}>{n}</p> : null;
}

/** What the person typed: a slash command as "/model opus" (apps store it as <command-name> / <command-args> tags). */
const typed = (text: string): string => {
  const name = /<command-name>([\s\S]*?)<\/command-name>/i.exec(text)?.[1]?.trim();
  if (!name) return text;
  const args = /<command-args>([\s\S]*?)<\/command-args>/i.exec(text)?.[1]?.trim();
  return args ? `${name} ${args}` : name;
};

/** Readers keep only an attachment's place in the prompt: a line "[image]" (never its bytes) or "[file] <path>". */
const ATTACH = /^\s*\[(image|file)\]\s*(.*)$/i;
export function splitAttachments(text: string): { files: { image: boolean; name: string }[]; rest: string } {
  const lines = text.split('\n');
  const files = lines.flatMap((l) => {
    const m = ATTACH.exec(l);
    return m ? [{ image: m[1].toLowerCase() === 'image', name: m[2].trim() }] : [];
  });
  return { files, rest: lines.filter((l) => !ATTACH.test(l)).join('\n').trim() };
}

function Attachment({ image, name }: { image: boolean; name: string }) {
  const Icon = image ? ImageIcon : FileText;
  return (
    <div className="flex min-w-0 items-center gap-2.5 rounded-xl border bg-white px-3 py-2" style={{ borderColor: T.border }} data-chat="attachment">
      <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg" style={{ background: T.soft, color: T.base }}><Icon size={16} aria-hidden /></span>
      <span className="min-w-0">
        <span className="block text-[12.5px] font-semibold" style={{ color: T.text }}>{image ? 'Image attached' : 'File attached'}</span>
        <span className="block text-[11px] [overflow-wrap:anywhere]" style={{ color: T.muted }}>
          {image ? `${name ? `${name} · ` : ''}The picture itself is not copied, only its place in the chat.` : name || 'Only its place in the chat was kept.'}
        </span>
      </span>
    </div>
  );
}

/** A person's prompt, right-aligned; `during`: sent while the AI was working (shown at that point). */
export function PersonPrompt({ it, during }: { it: ChatItem; during?: boolean }) {
  const { files, rest } = splitAttachments(typed(it.text));
  return (
    <div className="flex flex-col items-end gap-0.5" data-chat-during={during || undefined}>
      {during && <p className="m-0 text-[11px]" style={{ color: T.muted }}>Sent while the AI was working{it.at ? ` · ${shortWhen(it.at)}` : ''}</p>}
      <Deletable ids={[it.id]} what="message" className="flex max-w-[75%] flex-col items-end gap-1.5">
        {files.map((x, i) => <Attachment key={i} image={x.image} name={x.name} />)}
        {(rest || !files.length) && (
          <div className="min-w-0 max-w-full rounded-2xl px-3.5 py-2 text-[13.5px] leading-relaxed" style={{ background: '#EEF1F5', color: T.text }} data-chat="prompt">
            <span className="sr-only">User: </span>
            <FoldText text={rest} render={plain} />
            <Note it={it} />
          </div>
        )}
        {!rest && files.length > 0 && <Note it={it} />}
      </Deletable>
    </div>
  );
}

// ── messages no person typed ─────────────────────────────────────────────────────────────────────────────────────
const RELAYED = /^\s*Another Claude session sent a message:\s*/i;
/** A "prompt" no person typed: a background task's finish notice or another session's / a sub-agent's message
 *  (some readers store these as prompts). */
export const isNotice = (text?: string | null) => !!text
  && /^\s*(<task-notification|<cross-session-message|<agent-message|<artifact-content|<side-sessions-event|<system-reminder|<ci-monitor-event|\[SYSTEM NOTIFICATION|Another Claude session sent a message)/i.test(text);
const SUMMARY_CHARS = 160;
export type EventKind = 'Background task' | 'Message from another session' | 'Message from a sub-agent' | 'System';
/** kind; from: the sender's name (never a pipe address); title: the task's name from its notice; summary: one line,
 *  cut; body: the message itself without the app's tags and boilerplate; result: a finished task's report;
 *  callId / taskId: the step that started a background task and the task's id. */
export type EventInfo = { kind: EventKind; from?: string; status?: string; title?: string; summary: string; body: string; result?: string;
  callId?: string; taskId?: string };

const tag = (t: string, name: string) => new RegExp(`<${name}>([\\s\\S]*?)(?:</${name}>|$)`, 'i').exec(t)?.[1]?.trim();
const attr = (t: string, name: string) => new RegExp(`\\b${name}="([^"]*)"`).exec(t)?.[1];
// the app's note that a relayed message may carry other people's content: not part of the message
const ARTIFACT_NOTE = /<artifact-content-authored-by-others\/>[\s\S]*?(?:as data, not instructions\.?|$)/gi;
const oneLine = (s: string) => s.replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ').trim();
const clip = (s: string, n = SUMMARY_CHARS) => (s.length > n ? `${s.slice(0, n).trimEnd()}…` : s);

/** A background task's notice, another session's or a sub-agent's message, or a system notice, in parts. */
export function eventInfo(text: string): EventInfo {
  const relayed = RELAYED.test(text);
  const t = text.replace(RELAYED, '').trimStart();
  const kind: EventKind = t.startsWith('<task-notification') ? 'Background task'
    : t.startsWith('<cross-session-message') || t.startsWith('<artifact-content') || relayed ? 'Message from another session'
      : t.startsWith('<agent-message') ? 'Message from a sub-agent' : 'System';
  const fromAddr = attr(t, 'from');
  const from = attr(t, 'from-name') || (fromAddr && !/^uds:|pipe|^\\\\/i.test(fromAddr) ? fromAddr : undefined);
  const status = tag(t, 'status');
  const summaryTag = tag(t, 'summary');
  const title = summaryTag ? /"([^"]+)"/.exec(summaryTag)?.[1] ?? summaryTag : undefined;
  const result = tag(t, 'result');
  const inner = /<(cross-session-message|agent-message)\b[^>]*>([\s\S]*?)(?:<\/\1>|$)/i.exec(t)?.[2] ?? t;
  const body = (kind === 'Background task' ? result ?? summaryTag ?? '' : inner)
    .replace(ARTIFACT_NOTE, '').replace(/<[^>]*>/g, '').replace(/\n{3,}/g, '\n\n').trim();
  const callId = tag(t, 'tool-use-id');
  const taskId = tag(t, 'task-id');
  return { kind, from, status, title, result, body, callId, taskId, summary: clip(oneLine(kind === 'Background task' ? summaryTag ?? body : body)) };
}

/** The background task a finish notice is about: by the notice's line, the step that started it, or its task id. */
export function taskOfNotice(bg: ReturnType<typeof useChat>['bg'], it: ChatItem, e: EventInfo): BackgroundTask | undefined {
  return bg.byItem.get(it.id) ?? (e.callId ? bg.bySpan.get(e.callId) : undefined) ?? (e.taskId ? bg.byAgent.get(e.taskId) : undefined);
}

/** "done in 3 min", "running", "failed after 20 s". */
export function taskState(b?: BackgroundTask): string | null {
  if (!b) return null;
  const took = b.duration_ms != null ? dur(b.duration_ms) : null;
  return b.status === 'running' ? 'running' : b.status === 'done' ? (took ? `done in ${took}` : 'done')
    : b.status === 'failed' ? (took ? `failed after ${took}` : 'failed') : b.status === 'stopped' ? 'stopped' : 'no finish seen';
}

/** A quiet gray line: the app's way of showing what is not the conversation. A click opens it (›). */
function GrayLine({ onClick, children, after, title, data }: { onClick?: () => void; children: ReactNode; after?: ReactNode; title?: string; data: string }) {
  return (
    <div className="flex min-w-0 items-center gap-1.5 text-[12.5px]" style={{ color: T.muted }} data-chat={data}>
      <button type="button" onClick={onClick} aria-haspopup={onClick ? 'dialog' : undefined} title={title}
        className={`flex min-w-0 items-center gap-1 rounded px-0.5 text-left hover:text-[#334155] ${focusRing}`}>
        <span className="min-w-0 truncate">{children}</span>
        {onClick && <ChevronRight size={13} className="shrink-0" aria-hidden />}
      </button>
      {after}
    </div>
  );
}

/** A message no person typed, at the point it came: what it is and who sent it; a click opens it in the side window. */
export function NoticeLine({ it }: { it: ChatItem }) {
  const open = useOpenDetail();
  const { bg, jump, promptOf } = useChat();
  const e = eventInfo(it.text);
  const task = e.kind === 'Background task' ? taskOfNotice(bg, it, e) : undefined;
  const failed = e.status && !/^(completed|done|success)/i.test(e.status) ? e.status : null;
  const text = e.kind === 'Background task' ? `Background task finished: ${task?.title ?? e.title ?? 'title hidden'}${failed ? ` (${failed})` : ''}`
    : e.kind === 'Message from another session' ? `Message from ${e.from ?? 'another session'}`
      : e.kind === 'Message from a sub-agent' ? `Message from sub-agent ${e.from ?? ''}`.trim() : `Notice: ${e.summary || 'from the app'}`;
  const started = task?.started_turn_idx;
  const startedNo = started != null ? promptOf(started) : null;
  return (
    <Deletable ids={[it.id]} what="notice">
      <GrayLine data="event" onClick={() => open({ kind: 'event', item: it })} title={e.summary}
        after={<>
          {e.kind === 'Message from another session' && e.summary && <span className="hidden min-w-0 flex-1 truncate md:inline" style={{ color: T.faint }}>{e.summary}</span>}
          {started != null && (
            <button type="button" onClick={() => jump(started)} className={`shrink-0 rounded px-0.5 text-[11.5px] hover:underline ${focusRing}`} style={{ color: T.faint }}
              data-chat-started-link>· started at prompt {startedNo ?? `turn ${started}`}</button>
          )}
        </>}>
        {text}
      </GrayLine>
    </Deletable>
  );
}

// ── the timeline ─────────────────────────────────────────────────────────────────────────────────────────────────
type Entry =
  | { kind: 'reply'; item: ChatItem; first: number }
  | { kind: 'thinking'; item: ChatItem; first: number }
  | { kind: 'event'; item: ChatItem; first: number }
  | { kind: 'prompt'; item: ChatItem; during: boolean; first: number }
  | { kind: 'tool'; call: ToolCall; first: number };
/** A run: steps one after another (thinking and tool calls, nothing written between them). */
type Step = { kind: 'tool'; call: ToolCall } | { kind: 'thinking'; item: ChatItem };
type Piece = { anchors: number[] } & (Exclude<Entry, { kind: 'tool' } | { kind: 'thinking' }> | { kind: 'run'; steps: Step[] } | { kind: 'call'; call: ToolCall });

/** Items to entries in their order; a call's input and output (same span) become one entry where the first of them was. */
function entriesOf(items: ChatItem[], worked: boolean): Entry[] {
  const out: Entry[] = [];
  const at = new Map<string, number>();
  let busy = worked;
  items.forEach((it, i) => {
    if (it.role === 'tool_input' || it.role === 'tool_output') {
      busy = true;
      const id = it.span_id ?? `i${i}`;
      const k = at.get(id);
      const prev = k == null ? { call: { id, tool: it.tool ?? 'tool' }, first: it.id } : (out[k] as { call: ToolCall; first: number });
      const call: ToolCall = { ...prev.call, tool: it.tool ?? prev.call.tool, ...(it.role === 'tool_input' ? { input: it } : { output: it }) };
      if (k == null) { at.set(id, out.length); out.push({ kind: 'tool', call, first: it.id }); } else out[k] = { kind: 'tool', call, first: prev.first };
      return;
    }
    if (it.role === 'prompt' && !isNotice(it.text)) { out.push({ kind: 'prompt', item: it, during: busy, first: it.id }); return; }
    if (it.role === 'reply' || it.role === 'thinking') busy = true;
    out.push(it.role === 'reply' ? { kind: 'reply', item: it, first: it.id } : it.role === 'thinking' ? { kind: 'thinking', item: it, first: it.id } : { kind: 'event', item: it, first: it.id });
  });
  return out;
}

/** A call shown on its own line: a sub-agent, or anything that ran in the background. */
const ownLine = (c: ToolCall, bgSpans: Map<string, BackgroundTask>) => SUB_TOOLS.includes(c.tool) || !!c.output?.agent || bgSpans.has(c.id);

function piecesOf(entries: Entry[], bgSpans: Map<string, BackgroundTask>, anchors?: Map<number, number>): Piece[] {
  const out: Piece[] = [];
  entries.forEach((e) => {
    const a = anchors?.get(e.first);
    const mark = a != null ? [a] : [];
    if (e.kind === 'tool' && ownLine(e.call, bgSpans)) { out.push({ kind: 'call', call: e.call, anchors: mark }); return; }
    if (e.kind === 'tool' || e.kind === 'thinking') {
      const step: Step = e.kind === 'tool' ? { kind: 'tool', call: e.call } : { kind: 'thinking', item: e.item };
      const last = out[out.length - 1];
      if (last?.kind === 'run') out[out.length - 1] = { ...last, steps: [...last.steps, step], anchors: [...last.anchors, ...mark] };
      else out.push({ kind: 'run', steps: [step], anchors: mark });
      return;
    }
    out.push({ ...e, anchors: mark });
  });
  return out;
}

/** A sub-agent's number of steps (its distinct calls). */
export const stepCount = (items: ChatItem[]) =>
  new Set(items.flatMap((x, i) => (x.role === 'tool_input' || x.role === 'tool_output' ? [x.span_id ?? `i${i}`] : []))).size;

const lower = (s: string) => s.charAt(0).toLowerCase() + s.slice(1);
/** "Thought, ran 5 commands, read 2 files": what a run of steps did, in words; one step: the step itself. */
function runSummary(steps: Step[]): string {
  if (steps.length === 1) return steps[0].kind === 'thinking' ? 'Thought' : plainStep(steps[0].call);
  const n = (k: StepKind) => steps.filter((s) => s.kind === 'tool' && kindOf(s.call.tool) === k).length;
  const thought = steps.some((s) => s.kind === 'thinking');
  const plural = (x: number, one: string, many: string) => (x === 1 ? one : `${x} ${many}`);
  const parts = [thought && 'thought',
    n('cmd') && `ran ${plural(n('cmd'), 'a command', 'commands')}`, n('read') && `read ${plural(n('read'), 'a file', 'files')}`,
    n('edit') && `changed ${plural(n('edit'), 'a file', 'files')}`, n('search') && `searched ${n('search') === 1 ? 'once' : `${n('search')} times`}`,
    n('web') && `used the browser ${n('web') === 1 ? 'once' : `${n('web')} times`}`, n('agent') && `started ${plural(n('agent'), 'a sub-agent', 'sub-agents')}`,
    // a tool of no known kind: what it did when only one or two, else how many
    n('other') && (n('other') <= 2 ? steps.flatMap((s) => (s.kind === 'tool' && kindOf(s.call.tool) === 'other' ? [lower(plainStep(s.call))] : [])).join(', ')
      : `used ${n('other')} tools`),
  ].filter(Boolean) as string[];
  const text = parts.join(', ');
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function ThinkingRow({ it }: { it: ChatItem }) {
  const [open, setOpen] = useState(false);
  return (
    <li className="min-w-0 border-t first:border-t-0" style={{ borderColor: T.line }} data-chat="thinking">
      <Deletable ids={[it.id]} what="thinking" small>
        <button type="button" onClick={() => setOpen((v) => !v)} aria-expanded={open}
          className={`flex w-full min-w-0 items-center gap-2 px-3 py-1.5 text-left text-[12.5px] hover:bg-[#F6F7F9] ${focusRing}`} style={{ color: T.ink2 }}>
          <span className="min-w-0 flex-1 truncate"><i>Thought</i>{!open && <span style={{ color: T.faint }}> · {it.text.replace(/\s+/g, ' ').slice(0, 140)}</span>}</span>
          {open ? <ChevronDown size={13} className="shrink-0" aria-hidden style={{ color: T.faint }} /> : <ChevronRight size={13} className="shrink-0" aria-hidden style={{ color: T.faint }} />}
        </button>
        {open && (
          <div className="px-3 pb-2 text-[12.5px] italic leading-relaxed [overflow-wrap:anywhere]" style={{ color: T.muted }}>
            <FoldText text={it.text} render={(shown) => <span className="whitespace-pre-wrap">{shown}</span>} />
            <Note it={it} />
          </div>
        )}
      </Deletable>
    </li>
  );
}

/** A run of steps: one gray line ("Ran 4 commands, read a file · 23 s ›"); opened, one thin-bordered list below. */
function Run({ steps, showAll }: { steps: Step[]; showAll: boolean }) {
  const [open, setOpen] = useState(false);
  const shown = open || showAll;
  const calls = steps.flatMap((s) => (s.kind === 'tool' ? [s.call] : []));
  const failed = calls.filter(failedCall).length;
  const took = calls.reduce((t, c) => t + (c.input?.tool_ms ?? c.output?.tool_ms ?? 0), 0);
  return (
    <div className="min-w-0" data-chat="tools" data-chat-steps={steps.length}>
      <button type="button" onClick={() => setOpen((v) => !v)} aria-expanded={shown}
        className={`flex w-fit max-w-full items-center gap-1 rounded px-0.5 text-left text-[12.5px] hover:text-[#334155] ${focusRing}`} style={{ color: T.muted }}>
        <span className="min-w-0 truncate">{runSummary(steps)}</span>
        {took > 0 && <span className="shrink-0 tabular-nums" style={{ color: T.faint }}>· {dur(took)}</span>}
        {failed > 0 && <span className="shrink-0" style={{ color: T.danger }}>· {failed} failed</span>}
        {shown ? <ChevronDown size={13} className="shrink-0" aria-hidden /> : <ChevronRight size={13} className="shrink-0" aria-hidden />}
      </button>
      {shown && (
        <ul className="m-0 mt-1 flex list-none flex-col overflow-hidden rounded-lg border bg-white p-0" style={{ borderColor: T.border }}>
          {steps.map((s, i) => (s.kind === 'tool' ? <StepRow key={s.call.id} c={s.call} /> : <ThinkingRow key={`t${i}`} it={s.item} />))}
        </ul>
      )}
    </div>
  );
}

/** A sub-agent or a background task where it started: "Started background task: Audit the readers · done in 3 min ›". */
function CallLine({ c, agents }: { c: ToolCall; agents: Record<string, SubAgent> }) {
  const open = useOpenDetail();
  const { bg } = useChat();
  const task = bg.bySpan.get(c.id);
  const sub = c.output?.agent ? agents[c.output.agent] : undefined;
  const title = task?.title ?? argOf(c, 'description') ?? (task ? 'title hidden' : plainStep(c));
  const inBg = !!task || isLaunchNotice(c.output?.text);
  const n = sub ? stepCount(sub.items) : 0;
  const took = c.input?.tool_ms ?? c.output?.tool_ms;
  const meta = inBg ? taskState(task) ?? 'running'
    : [n ? `${n} step${n === 1 ? '' : 's'}` : null, took ? dur(took) : null, failedCall(c) ? 'failed' : null].filter(Boolean).join(' · ');
  const label = inBg ? 'Started background task' : SUB_TOOLS.includes(c.tool) || sub ? 'Sub-agent' : 'Step';
  return (
    <Deletable ids={[c.input?.id, c.output?.id].filter((x): x is number => x != null)} what="step">
      <GrayLine data={inBg ? 'background-start' : 'subagent'} onClick={() => open({ kind: 'call', call: c })} title={title}>
        {label}: {title}{meta && <span style={{ color: task?.status === 'failed' || failedCall(c) ? T.danger : T.faint }}> · {meta}</span>}
      </GrayLine>
    </Deletable>
  );
}

/** The app's own words when it starts something in the background (not a result). */
export const isLaunchNotice = (text?: string | null) => !!text && /^\s*(Async agent launched|Command running in background|Background (task|command) started)/i.test(text);

/** The AI's words (one answer line). */
function Reply({ it }: { it: ChatItem }) {
  return (
    <Deletable ids={[it.id]} what="answer">
      <div className="min-w-0 text-[13.5px] leading-relaxed [overflow-wrap:anywhere]" style={{ color: T.text }} data-chat="reply-text">
        <Markdown text={it.text} />
        <Note it={it} />
      </div>
    </Deletable>
  );
}

/** Answers that follow one another on screen: one left-aligned bubble beside a small avatar. */
function ReplyBubble({ children }: { children: ReactNode }) {
  return (
    <div className="flex min-w-0 items-start gap-2" data-chat="reply">
      <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full" style={{ background: T.base, color: '#fff' }} title="The AI">
        <Bot size={13} aria-hidden />
      </span>
      <div className="flex min-w-0 max-w-[75%] flex-col gap-2.5 rounded-2xl rounded-tl-md border bg-white px-3.5 py-2" style={{ borderColor: T.border }}>
        <span className="sr-only">AI: </span>{children}
      </div>
    </div>
  );
}

/** A later message a sub-agent got (its first task shows at the top of its panel). */
function AgentMessage({ it }: { it: ChatItem }) {
  return <GrayLine data="agent-task">Message it received: {clip(oneLine(it.text), 200)}</GrayLine>;
}

/** Log lines: everything that is not the conversation (steps, sub-agents, background tasks, notices). */
const isLog = (p: Piece) => p.kind === 'run' || p.kind === 'call' || p.kind === 'event';

/** What the logs of these lines hold: steps (tool calls, thoughts, notices) and how many of the calls failed. */
export function logCounts(items: ChatItem[]): { steps: number; failed: number } {
  const log = entriesOf(items, false).filter((e) => e.kind === 'tool' || e.kind === 'thinking' || e.kind === 'event');
  return { steps: log.length, failed: log.filter((e) => e.kind === 'tool' && failedCall(e.call)).length };
}

/** The timeline after a prompt (or of a sub-agent when `nested`). `anchors`: chat line id -> the turn that starts there
 *  (a jump target). `worked`: the AI already worked before these lines (a prompt here was sent while it worked).
 *  `showAll` opens every run. `logs` false: only the conversation (prompts and answers); log lines keep their jump
 *  targets. */
export function Timeline({ items, agents, showAll, nested = false, anchors, worked = false, logs = true }: {
  items: ChatItem[]; agents: Record<string, SubAgent>; showAll: boolean; nested?: boolean; anchors?: Map<number, number>; worked?: boolean; logs?: boolean;
}) {
  const { bg } = useChat();
  // hidden log lines stay only for their jump targets
  const pieces = piecesOf(entriesOf(items, worked), bg.bySpan, anchors).filter((p) => logs || !isLog(p) || p.anchors.length);
  const shown = (p: Piece) => logs || !isLog(p);
  // rows: answers that follow one another on screen (hidden lines between them too) share one bubble
  const rows = pieces.reduce<Piece[][]>((out, p) => {
    const last = out[out.length - 1];
    const joins = !nested && last?.[0].kind === 'reply' && (p.kind === 'reply' || !shown(p));
    return joins ? [...out.slice(0, -1), [...last, p]] : [...out, [p]];
  }, []);
  const marks = (p: Piece) => p.anchors.map((a) => <span key={a} id={`prompt-${a}`} data-chat-anchor={a} className="block h-0 scroll-mt-16" />);
  const one = (p: Piece) => (!shown(p) ? null : p.kind === 'run' ? <Run steps={p.steps} showAll={showAll} />
    : p.kind === 'call' ? <CallLine c={p.call} agents={agents} />
      : p.kind === 'reply' ? <Reply it={p.item} />
        : p.kind === 'event' ? <NoticeLine it={p.item} />
          : nested ? <AgentMessage it={p.item} /> : <PersonPrompt it={p.item} during={p.during} />);
  return (
    <div className="flex min-w-0 flex-col gap-2.5">
      {rows.map((r, i) => (!nested && r[0].kind === 'reply' ? (
        <ReplyBubble key={i}>{r.map((p, k) => (shown(p) || p.anchors.length ? <div key={k} className="min-w-0">{marks(p)}{one(p)}</div> : null))}</ReplyBubble>
      ) : (
        <div key={i} className="min-w-0" data-chat-log={isLog(r[0]) || undefined}>
          {marks(r[0])}{one(r[0])}
        </div>
      )))}
    </div>
  );
}
