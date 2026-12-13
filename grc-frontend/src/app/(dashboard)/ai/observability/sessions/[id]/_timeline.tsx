'use client';

/** What happened in one turn, in the order it happened: the AI's words (Markdown), each tool call as one line,
 *  messages no person typed as dividers, and prompts the person sent while the AI was working at the point they were
 *  sent. A divider or a sub-agent's step opens the side window. Long runs of steps show their first and last 3. Private. */
import { useState, type ReactNode } from 'react';
import ReactMarkdown, { type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { Bell, ChevronDown, ChevronRight, PanelRightOpen, User } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import type { ChatItem, SubAgent } from '../../_api';
import { ms, shortWhen } from '../../_ui';
import { Deletable } from './_delete';
import { useOpenDetail } from './_detail_ctx';
import { ToolStep, failedCall, masked, type ToolCall } from './_tool_step';

/** Answer Markdown at chat size: no page-size headings; code and tables scroll inside the bubble. */
const head = (size: string) => function Heading({ children }: { children?: ReactNode }) {
  return <p className={`mb-1 mt-3 font-semibold leading-snug first:mt-0 ${size}`} style={{ color: T.text }}>{children}</p>;
};
const MD: Components = {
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

/** Only what changes how a line reads (secrets hidden, text shortened); "personal data hidden" is said once for the chat. */
export function Note({ it }: { it: ChatItem }) {
  const n = masked({ ...it, pii_masked: false });
  return n ? <p className="m-0 mt-0.5 text-[10.5px]" style={{ color: T.muted }}>{n}</p> : null;
}

function UserBubble({ it }: { it: ChatItem }) {
  return (
    <Deletable ids={[it.id]} what="message" className="max-w-full">
      <div className="min-w-0 max-w-full rounded-2xl rounded-tr-sm px-3.5 py-2 text-[13px] leading-relaxed" style={{ background: '#E8F1F8', color: T.text }} data-chat="prompt">
        <span className="sr-only">User: </span>
        <FoldText text={it.text} render={plain} />
        <Note it={it} />
      </div>
    </Deletable>
  );
}

/** A person's prompt, right-aligned; `during`: sent while the AI was working (shown at that point). */
export function PersonPrompt({ it, during }: { it: ChatItem; during?: boolean }) {
  return (
    <div className="flex flex-row-reverse gap-2" data-chat-during={during || undefined}>
      <span className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full" style={{ background: T.base, color: '#fff' }} aria-hidden><User size={13} /></span>
      <div className="flex min-w-0 max-w-[75%] flex-col items-end gap-0.5">
        {during && <p className="m-0 text-[10.5px]" style={{ color: T.muted }}>sent while the AI was working{it.at ? ` · ${shortWhen(it.at)}` : ''}</p>}
        <UserBubble it={it} />
      </div>
    </div>
  );
}

/** A prompt a sub-agent got (the task its parent gave it, or a later message): a plain box, not a person's bubble. */
function AgentTask({ it, first }: { it: ChatItem; first: boolean }) {
  return (
    <Deletable ids={[it.id]} what="message">
      <div className="min-w-0 rounded-md border px-2.5 py-1.5 text-[12px]" style={{ borderColor: T.border, background: T.subtle, color: T.text }} data-chat="agent-task">
        <p className="m-0 mb-0.5 text-[10.5px] font-semibold uppercase tracking-[.04em]" style={{ color: T.muted }}>{first ? 'Task it was given' : 'Message it received'}</p>
        <FoldText text={it.text} render={plain} />
        <Note it={it} />
      </div>
    </Deletable>
  );
}

// ── messages no person typed ─────────────────────────────────────────────────────────────────────────────────────
const RELAYED = /^\s*Another Claude session sent a message:\s*/i;
const SUMMARY_CHARS = 280;
/** summary: one line, cut; body: the whole message without its tags; callId: the step that started a background task. */
export type EventInfo = { kind: string; from?: string; status?: string; summary: string; body: string; callId?: string };

/** A background task's notice, another session's or a sub-agent's message, or a system notice: kind, sender, summary. */
export function eventInfo(text: string): EventInfo {
  const relayed = RELAYED.test(text);
  const t = text.replace(RELAYED, '').trimStart();
  const kind = t.startsWith('<task-notification') ? 'Background task'
    : t.startsWith('<cross-session-message') || t.startsWith('<artifact-content') || relayed ? 'Message from another session'
      : t.startsWith('<agent-message') ? 'Message from a sub-agent' : 'System';
  const from = /\bfrom(?:-name)?="([^"]*)"/.exec(t)?.[1];
  const status = /<status>([\s\S]*?)<\/status>/i.exec(t)?.[1]?.trim();
  const src = /<summary>([\s\S]*?)<\/summary>/i.exec(t)?.[1] ?? t;
  const one = src.replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ').trim();
  const body = t.replace(/<(status|task-id|tool-use-id|output-file)>[\s\S]*?<\/\1>/gi, '').replace(/<[^>]*>/g, '').replace(/\n{3,}/g, '\n\n').trim();
  const callId = /<tool-use-id>\s*([^<\s]+)\s*<\/tool-use-id>/i.exec(t)?.[1];
  return { kind, from, status, body, callId, summary: one.length > SUMMARY_CHARS ? `${one.slice(0, SUMMARY_CHARS).trimEnd()}…` : one };
}

/** A full-width divider at the point the message came; a click opens it in the side window. */
export function EventDivider({ it }: { it: ChatItem }) {
  const open = useOpenDetail();
  const e = eventInfo(it.text);
  return (
    <Deletable ids={[it.id]} what="notice">
      <div className="flex w-full items-center gap-2 py-0.5" data-chat="event">
        <span className="h-px min-w-3 flex-1" style={{ background: T.border }} aria-hidden />
        <button type="button" onClick={() => open({ kind: 'event', item: it })} aria-haspopup="dialog"
          className={`flex min-w-0 max-w-[88%] items-start gap-1.5 rounded-xl border px-2.5 py-1 text-left text-[11.5px] hover:bg-[#F1F4F6] ${focusRing}`}
          style={{ borderColor: T.border, background: T.subtle, color: T.muted }}>
          <Bell size={11} className="mt-[3px] shrink-0" aria-hidden />
          <span className="sr-only">Not typed by a person: </span>
          <span className="min-w-0">
            <span className="mr-1.5 inline-block rounded-full px-1.5 text-[10.5px] font-semibold" style={{ background: T.soft, color: T.base }}>{e.kind}</span>
            {e.from && <b className="mr-1 font-semibold" style={{ color: T.ink2 }}>{e.from}</b>}
            {e.status && <span className="mr-1">({e.status})</span>}
            {it.at && <span className="tabular-nums" style={{ color: T.faint }}>· {shortWhen(it.at)}</span>}
            {e.summary && <span className="mt-0.5 line-clamp-2 [overflow-wrap:anywhere]" style={{ color: T.ink2 }}>{e.summary}</span>}
          </span>
          <PanelRightOpen size={12} className="mt-[3px] shrink-0" aria-hidden />
        </button>
        <span className="h-px min-w-3 flex-1" style={{ background: T.border }} aria-hidden />
      </div>
    </Deletable>
  );
}

// ── the timeline ─────────────────────────────────────────────────────────────────────────────────────────────────
type Entry =
  | { kind: 'reply'; item: ChatItem }
  | { kind: 'thinking'; item: ChatItem }
  | { kind: 'event'; item: ChatItem }
  | { kind: 'prompt'; item: ChatItem; during: boolean; first: boolean }
  | { kind: 'tool'; call: ToolCall };
type Block = Exclude<Entry, { kind: 'tool' }> | { kind: 'tools'; calls: ToolCall[] };

/** Items to entries in their order; a call's input and output (same span) become one entry where the first of them was. */
function entriesOf(items: ChatItem[]): Entry[] {
  const out: Entry[] = [];
  const at = new Map<string, number>();
  let worked = false, prompts = 0;
  items.forEach((it, i) => {
    if (it.role === 'tool_input' || it.role === 'tool_output') {
      worked = true;
      const id = it.span_id ?? `i${i}`;
      const k = at.get(id);
      const prev = k == null ? { id, tool: it.tool ?? 'tool' } : (out[k] as { call: ToolCall }).call;
      const call: ToolCall = { ...prev, tool: it.tool ?? prev.tool, ...(it.role === 'tool_input' ? { input: it } : { output: it }) };
      if (k == null) { at.set(id, out.length); out.push({ kind: 'tool', call }); } else out[k] = { kind: 'tool', call };
      return;
    }
    if (it.role === 'prompt') { out.push({ kind: 'prompt', item: it, during: worked, first: prompts === 0 }); prompts += 1; return; }
    if (it.role === 'reply' || it.role === 'thinking') worked = true;
    out.push(it.role === 'reply' ? { kind: 'reply', item: it } : it.role === 'thinking' ? { kind: 'thinking', item: it } : { kind: 'event', item: it });
  });
  return out;
}

/** Calls one after another (nothing written between them) form one run. */
function blocksOf(entries: Entry[]): Block[] {
  return entries.reduce<Block[]>((acc, e) => {
    if (e.kind !== 'tool') return [...acc, e];
    const last = acc[acc.length - 1];
    return last?.kind === 'tools' ? [...acc.slice(0, -1), { kind: 'tools', calls: [...last.calls, e.call] }] : [...acc, { kind: 'tools', calls: [e.call] }];
  }, []);
}

type Ctx = { agents: Record<string, SubAgent>; showAll: boolean };
const SUB_TOOLS = ['Agent', 'Task'];

/** A sub-agent's number of steps (its distinct calls). */
export const stepCount = (items: ChatItem[]) =>
  new Set(items.flatMap((x, i) => (x.role === 'tool_input' || x.role === 'tool_output' ? [x.span_id ?? `i${i}`] : []))).size;

/** A call; a sub-agent's (Agent / Task, or one whose result names the sub-agent it started) opens the side window. */
function Step({ c, ctx }: { c: ToolCall; ctx: Ctx }) {
  const open = useOpenDetail();
  const sub = c.output?.agent ? ctx.agents[c.output.agent] : undefined;
  if (!sub && !SUB_TOOLS.includes(c.tool)) return <ToolStep c={c} />;
  const n = sub ? stepCount(sub.items) : 0;
  return <ToolStep c={c} note={sub ? `${n} step${n === 1 ? '' : 's'} inside` : undefined} onOpen={() => open({ kind: 'call', call: c })} />;
}

/** "Ran 5 commands, read 2 files · 23 s": what a run of steps did, in words. */
function runSummary(calls: ToolCall[]): string {
  const n = (k: string) => calls.filter((c) => KIND_OF(c.tool) === k).length;
  const plural = (x: number, one: string, many: string) => (x ? `${x} ${x === 1 ? one : many}` : '');
  const parts = [
    n('cmd') && `ran ${plural(n('cmd'), 'command', 'commands')}`, n('read') && `read ${plural(n('read'), 'file', 'files')}`,
    n('edit') && `changed ${plural(n('edit'), 'file', 'files')}`, n('search') && plural(n('search'), 'search', 'searches'),
    n('web') && plural(n('web'), 'web step', 'web steps'), n('agent') && `started ${plural(n('agent'), 'sub-agent', 'sub-agents')}`,
    n('other') && plural(n('other'), 'other step', 'other steps'),
  ].filter(Boolean) as string[];
  const text = parts.join(', ');
  return text.charAt(0).toUpperCase() + text.slice(1);
}
const KIND_OF = (tool: string) => {
  if (['Bash', 'PowerShell', 'BashOutput', 'KillShell'].includes(tool) || /shell|exec_command|run_in_terminal/i.test(tool)) return 'cmd';
  if (['Read', 'NotebookRead'].includes(tool) || /read_file/i.test(tool)) return 'read';
  if (['Edit', 'MultiEdit', 'Write', 'NotebookEdit'].includes(tool) || /apply_patch|write_file|replace/i.test(tool)) return 'edit';
  if (['Grep', 'Glob'].includes(tool) || /search|grep|glob|find/i.test(tool)) return 'search';
  if (['WebFetch', 'WebSearch'].includes(tool) || /browser|navigate|chrome|playwright/i.test(tool)) return 'web';
  if (SUB_TOOLS.includes(tool)) return 'agent';
  return 'other';
};

/** A run of steps: one step shows as it is; more fold into one line ("Ran 5 commands · 23 s"), closed like the app shows
 *  it, opening to every step (each opens to what it was asked and what came back). */
function ToolRun({ calls, ctx }: { calls: ToolCall[]; ctx: Ctx }) {
  const [open, setOpen] = useState(false);
  if (calls.length === 1) return <ul className="m-0 flex list-none flex-col p-0" data-chat="tools" data-chat-steps={1}><Step c={calls[0]} ctx={ctx} /></ul>;
  const shown = open || ctx.showAll;
  const failed = calls.filter(failedCall).length;
  const took = calls.reduce((t, c) => t + (c.input?.tool_ms ?? c.output?.tool_ms ?? 0), 0);
  return (
    <div className="min-w-0" data-chat="tools" data-chat-steps={calls.length}>
      <button type="button" onClick={() => setOpen((v) => !v)} aria-expanded={shown}
        className={`flex w-fit max-w-full items-center gap-1.5 rounded-md px-1.5 py-[3px] text-left text-[12px] font-semibold hover:bg-[#F1F4F6] ${focusRing}`} style={{ color: T.ink2 }}>
        {shown ? <ChevronDown size={13} aria-hidden /> : <ChevronRight size={13} aria-hidden />}
        <span className="truncate">{runSummary(calls)}</span>
        {took > 0 && <span className="shrink-0 font-normal tabular-nums" style={{ color: T.muted }}>· {ms(took)}</span>}
        {failed > 0 && <span className="shrink-0 rounded-full px-1.5 text-[10.5px]" style={{ color: T.danger, background: '#FEE2E2' }}>{failed} failed</span>}
      </button>
      {shown && (
        <ul className="m-0 ml-3 flex list-none flex-col border-l p-0 pl-1.5" style={{ borderColor: T.line }}>
          {calls.map((c) => <Step key={c.id} c={c} ctx={ctx} />)}
        </ul>
      )}
    </div>
  );
}

function Reply({ it }: { it: ChatItem }) {
  return (
    <Deletable ids={[it.id]} what="answer">
      <div className="min-w-0 px-1.5 text-[13px] leading-relaxed [overflow-wrap:anywhere]" style={{ color: T.text }} data-chat="reply-text">
        <FoldText text={it.text} render={(shown) => <ReactMarkdown remarkPlugins={[remarkGfm]} components={MD}>{closeFence(shown)}</ReactMarkdown>} />
        <Note it={it} />
      </div>
    </Deletable>
  );
}

/** The AI's thinking before it wrote or acted: closed, as the app shows it; opens to the full (masked) text. */
function Thinking({ it }: { it: ChatItem }) {
  const [open, setOpen] = useState(false);
  return (
    <Deletable ids={[it.id]} what="thinking">
      <div className="min-w-0 px-1.5" data-chat="thinking">
        <button type="button" onClick={() => setOpen((v) => !v)} aria-expanded={open}
          className={`flex w-fit items-center gap-1 rounded-md px-1 py-[1px] text-[12px] font-semibold italic hover:bg-[#F1F4F6] ${focusRing}`} style={{ color: T.muted }}>
          {open ? <ChevronDown size={13} aria-hidden /> : <ChevronRight size={13} aria-hidden />}Thinking
          {!open && <span className="ml-1 max-w-[520px] truncate font-normal not-italic" style={{ color: T.faint }}>{it.text.replace(/\s+/g, ' ').slice(0, 120)}</span>}
        </button>
        {open && (
          <div className="ml-2 mt-1 border-l-2 pl-3 text-[12.5px] italic leading-relaxed [overflow-wrap:anywhere]" style={{ borderColor: T.border, color: T.ink2 }}>
            <FoldText text={it.text} render={(shown) => <span className="whitespace-pre-wrap">{shown}</span>} />
            <Note it={it} />
          </div>
        )}
      </div>
    </Deletable>
  );
}

/** The timeline of a turn (or of a sub-agent when `nested`). `showAll` opens every folded run. */
export function Timeline({ items, agents, showAll, nested = false }: {
  items: ChatItem[]; agents: Record<string, SubAgent>; showAll: boolean; nested?: boolean;
}) {
  const blocks = blocksOf(entriesOf(items));
  const ctx: Ctx = { agents, showAll };
  return (
    <div className="flex min-w-0 flex-col gap-2">
      {blocks.map((b, i) => {
        if (b.kind === 'tools') return <ToolRun key={i} calls={b.calls} ctx={ctx} />;
        if (b.kind === 'reply') return <Reply key={i} it={b.item} />;
        if (b.kind === 'thinking') return <Thinking key={i} it={b.item} />;
        if (b.kind === 'event') return <EventDivider key={i} it={b.item} />;
        return nested ? <AgentTask key={i} it={b.item} first={b.first} /> : <PersonPrompt key={i} it={b.item} during={b.during} />;
      })}
    </div>
  );
}
