'use client';

/** What happened in one turn, in the order it happened: the AI's words (Markdown), each tool call as one line (a
 *  sub-agent's own steps nested under its call), messages no person typed as dividers, and prompts the person sent
 *  while the AI was working at the point they were sent. Long runs of steps show their first and last 3. Private. */
import { Fragment, useId, useState, type ReactNode } from 'react';
import ReactMarkdown, { type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { Bell, ChevronDown, ChevronRight, User } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import type { ChatItem, SubAgent } from '../../_api';
import { shortWhen } from '../../_ui';
import { ToolStep, masked, type ToolCall } from './_tool_step';

export const isLong = (s: string) => s.length > 2200 || s.split('\n').length > 25;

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

/** Long text shows ~25 lines, then a button opens the rest. */
function Folded({ long, fade, what, children }: { long: boolean; fade: string; what: string; children: ReactNode }) {
  const [all, setAll] = useState(false);
  if (!long) return <>{children}</>;
  return (
    <>
      <div className={all ? '' : 'relative max-h-[400px] overflow-hidden'}>
        {children}
        {!all && <div className={`pointer-events-none absolute inset-x-0 bottom-0 h-14 bg-gradient-to-t ${fade} to-transparent`} aria-hidden />}
      </div>
      <button type="button" onClick={() => setAll((v) => !v)} aria-expanded={all}
        className={`mt-1 cursor-pointer border-0 bg-transparent p-0 text-[12px] font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>
        {all ? 'Show less' : `Show the whole ${what}`}
      </button>
    </>
  );
}

function Note({ it }: { it: ChatItem }) {
  const n = masked(it);
  return n ? <p className="m-0 mt-1 text-[10.5px]" style={{ color: T.muted }}>{n}</p> : null;
}

function UserBubble({ it }: { it: ChatItem }) {
  return (
    <div className="min-w-0 max-w-full rounded-2xl rounded-tr-sm px-3.5 py-2 text-[13px] leading-relaxed" style={{ background: '#E8F1F8', color: T.text }} data-chat="prompt">
      <span className="sr-only">User: </span>
      <Folded long={isLong(it.text)} fade="from-[#E8F1F8]" what="prompt"><div className="whitespace-pre-wrap [overflow-wrap:anywhere]">{it.text}</div></Folded>
      <Note it={it} />
    </div>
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
    <div className="min-w-0 rounded-md border px-2.5 py-1.5 text-[12px]" style={{ borderColor: T.border, background: T.subtle, color: T.text }} data-chat="agent-task">
      <p className="m-0 mb-0.5 text-[10.5px] font-semibold uppercase tracking-[.04em]" style={{ color: T.muted }}>{first ? 'Task it was given' : 'Message it received'}</p>
      <Folded long={isLong(it.text)} fade="from-[#F6F7FB]" what="task"><div className="whitespace-pre-wrap [overflow-wrap:anywhere]">{it.text}</div></Folded>
      <Note it={it} />
    </div>
  );
}

// ── messages no person typed ─────────────────────────────────────────────────────────────────────────────────────
const RELAYED = /^\s*Another Claude session sent a message:\s*/i;
const SUMMARY_CHARS = 280;
export type EventInfo = { kind: string; from?: string; status?: string; summary: string };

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
  return { kind, from, status, summary: one.length > SUMMARY_CHARS ? `${one.slice(0, SUMMARY_CHARS).trimEnd()}…` : one };
}

/** A full-width divider at the point the message came; opens to its full text. */
export function EventDivider({ it }: { it: ChatItem }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const e = eventInfo(it.text);
  return (
    <div className="flex flex-col items-center gap-1 py-0.5" data-chat="event">
      <div className="flex w-full items-center gap-2">
        <span className="h-px min-w-3 flex-1" style={{ background: T.border }} aria-hidden />
        <button type="button" onClick={() => setOpen((v) => !v)} aria-expanded={open} aria-controls={id}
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
          {open ? <ChevronDown size={12} className="mt-[3px] shrink-0" aria-hidden /> : <ChevronRight size={12} className="mt-[3px] shrink-0" aria-hidden />}
        </button>
        <span className="h-px min-w-3 flex-1" style={{ background: T.border }} aria-hidden />
      </div>
      {open && (
        <div id={id} className="w-full max-w-[88%]">
          <pre className="m-0 max-h-[360px] overflow-auto whitespace-pre-wrap rounded-md border bg-[#F8FAFC] p-2.5 font-mono text-[11.5px] [overflow-wrap:anywhere]"
            style={{ borderColor: T.border, color: T.text }}>{it.text}</pre>
          <Note it={it} />
        </div>
      )}
    </div>
  );
}

// ── the timeline ─────────────────────────────────────────────────────────────────────────────────────────────────
type Entry =
  | { kind: 'reply'; item: ChatItem }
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
    if (it.role === 'reply') worked = true;
    out.push(it.role === 'reply' ? { kind: 'reply', item: it } : { kind: 'event', item: it });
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

const RUN_MAX = 8, RUN_EDGE = 3, MAX_DEPTH = 4;
type Ctx = { agents: Record<string, SubAgent>; showAll: boolean; seen: string[] };

function Step({ c, ctx }: { c: ToolCall; ctx: Ctx }) {
  // the parent's Agent/Task result names the sub-agent it started; a sub-agent's own lines carry its own id (seen: not nested again)
  const aid = c.output?.agent;
  const sub = aid && !ctx.seen.includes(aid) && ctx.seen.length < MAX_DEPTH ? ctx.agents[aid] : undefined;
  if (!aid || !sub) return <ToolStep c={c} />;
  const steps = new Set(sub.items.flatMap((x, i) => (x.role === 'tool_input' || x.role === 'tool_output' ? [x.span_id ?? `i${i}`] : []))).size;
  return (
    <ToolStep c={c} note={`${steps} step${steps === 1 ? '' : 's'} inside`}
      nested={(
        <div className="min-w-0 border-l-2 pl-2.5" style={{ borderColor: T.soft }} data-chat-subagent={aid}>
          <p className="m-0 mb-1 text-[10.5px] font-semibold uppercase tracking-[.04em]" style={{ color: T.base }}>What the sub-agent did</p>
          <Timeline items={sub.items} agents={ctx.agents} showAll={ctx.showAll} nested seen={[...ctx.seen, aid]} />
        </div>
      )} />
  );
}

/** A run of calls; past RUN_MAX the middle folds into one "N more steps" button (nothing dropped). */
function ToolRun({ calls, ctx }: { calls: ToolCall[]; ctx: Ctx }) {
  const [all, setAll] = useState(false);
  const fold = calls.length > RUN_MAX && !all && !ctx.showAll;
  const shown = fold ? [...calls.slice(0, RUN_EDGE), ...calls.slice(-RUN_EDGE)] : calls;
  const hidden = calls.length - 2 * RUN_EDGE;
  return (
    <ul className="m-0 flex list-none flex-col p-0" data-chat="tools" data-chat-steps={calls.length}>
      {shown.map((c, i) => (
        <Fragment key={c.id}>
          {fold && i === RUN_EDGE && (
            <li>
              <button type="button" onClick={() => setAll(true)} aria-expanded={false}
                className={`my-0.5 ml-1.5 w-fit rounded-md px-1.5 py-[2px] text-[11.5px] font-semibold hover:bg-[#F1F4F6] ${focusRing}`} style={{ color: T.base }}>
                ▸ {hidden} more steps
              </button>
            </li>
          )}
          <Step c={c} ctx={ctx} />
        </Fragment>
      ))}
    </ul>
  );
}

function Reply({ it }: { it: ChatItem }) {
  return (
    <div className="min-w-0 px-1.5 text-[13px] leading-relaxed [overflow-wrap:anywhere]" style={{ color: T.text }} data-chat="reply-text">
      <Folded long={isLong(it.text)} fade="from-white" what="answer">
        <ReactMarkdown remarkPlugins={[remarkGfm]} components={MD}>{it.text}</ReactMarkdown>
      </Folded>
      <Note it={it} />
    </div>
  );
}

/** The timeline of a turn (or of a sub-agent when `nested`). `showAll` opens every folded run. */
export function Timeline({ items, agents, showAll, nested = false, seen = [] }: {
  items: ChatItem[]; agents: Record<string, SubAgent>; showAll: boolean; nested?: boolean; seen?: string[];
}) {
  const blocks = blocksOf(entriesOf(items));
  const ctx: Ctx = { agents, showAll, seen };
  return (
    <div className="flex min-w-0 flex-col gap-2">
      {blocks.map((b, i) => {
        if (b.kind === 'tools') return <ToolRun key={i} calls={b.calls} ctx={ctx} />;
        if (b.kind === 'reply') return <Reply key={i} it={b.item} />;
        if (b.kind === 'event') return <EventDivider key={i} it={b.item} />;
        return nested ? <AgentTask key={i} it={b.item} first={b.first} /> : <PersonPrompt key={i} it={b.item} during={b.during} />;
      })}
    </div>
  );
}
