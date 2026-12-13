'use client';

/** A session read off an AI program's own files, shown as the conversation it was: the user's prompts on the right,
 *  the AI's answer on the left with its own usage (model, active time, first reply, tokens, cost, rule hits), the answer,
 *  then one line summing up its tool calls that opens to chips (each to its input and output). Messages no person typed
 *  (role 'event') are small centred lines; a turn started by one keeps the AI's work closed. Filtered by time, text (administrators), errors or rule
 *  hits, in pages of 20 prompts (GET /sessions/{id}/conversation); each page read is audited. Plus what the session
 *  touched (files, programs, websites, MCP servers). */
import { useEffect, useId, useMemo, useState, type ReactNode } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import ReactMarkdown, { type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { Bell, Bot, ChevronDown, ChevronLeft, ChevronRight, Search, User, Wrench } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import { CHAT_PAGE, getChat, QK, type ChatItem, type ChatParams, type ChatTurn, type SessionActivity } from '../../_api';
import { Box, DateTimeRange, Empty, Failed, Loading, btn, compact, ms, shortWhen, usd } from '../../_ui';

/** The chat's filters and page, kept by the page so a rule hit can jump to its prompt. */
export type ChatFilter = { since?: string; until?: string; only?: 'errors' | 'rule_hits'; q?: string; offset: number };

type ToolCall = { id: string; tool: string; input?: ChatItem; output?: ChatItem };

/** Tool input and output of the same call become one call, in the order the calls were made. */
function toolCalls(items: ChatItem[]): ToolCall[] {
  const out = new Map<string, ToolCall>();
  items.forEach((it, i) => {
    if (it.role !== 'tool_input' && it.role !== 'tool_output') return;
    const id = it.span_id ?? `i${i}`;
    const c = out.get(id) ?? { id, tool: it.tool ?? 'tool' };
    out.set(id, { ...c, tool: it.tool ?? c.tool, ...(it.role === 'tool_input' ? { input: it } : { output: it }) });
  });
  return Array.from(out.values());
}

const masked = (it: ChatItem) => [it.secrets_masked ? `${it.secrets_masked} secret${it.secrets_masked > 1 ? 's' : ''} hidden` : '',
  it.pii_masked ? 'personal data hidden' : '', it.truncated ? 'shortened' : ''].filter(Boolean).join(' · ');
const isLong = (s: string) => s.length > 2200 || s.split('\n').length > 25;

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

function UserBubble({ it, first }: { it: ChatItem; first: boolean }) {
  return (
    <div className={`min-w-0 max-w-full rounded-2xl px-3.5 py-2 text-[13px] leading-relaxed ${first ? 'rounded-tr-sm' : ''}`}
      style={{ background: '#E8F1F8', color: T.text }} data-chat="prompt">
      <span className="sr-only">User: </span>
      <Folded long={isLong(it.text)} fade="from-[#E8F1F8]" what="prompt"><div className="whitespace-pre-wrap [overflow-wrap:anywhere]">{it.text}</div></Folded>
      <Note it={it} />
    </div>
  );
}

/** The prompts typed in one turn as one right-aligned stack: the first started the turn, the rest were sent while the AI worked. */
function PromptStack({ items }: { items: ChatItem[] }) {
  const later = items.length - 1;
  return (
    <div className="flex flex-row-reverse gap-2" data-chat-prompts={items.length}>
      <span className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full" style={{ background: T.base, color: '#fff' }} aria-hidden><User size={13} /></span>
      <div className="flex min-w-0 max-w-[75%] flex-col items-end gap-1">
        {later > 0 && (
          <p className="m-0 text-[10.5px]" style={{ color: T.muted }}>{items.length} messages · {later} sent while the AI was working</p>
        )}
        {items.map((it, i) => <UserBubble key={i} it={it} first={i === 0} />)}
      </div>
    </div>
  );
}

const EVENT_CHARS = 120;

/** One line for a message no person typed: its <summary> if it has one, else its first 120 characters without XML tags. */
function eventSummary(text: string): string {
  const src = /<summary>([\s\S]*?)<\/summary>/i.exec(text)?.[1] ?? text;
  const one = src.replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ').trim();
  if (!one) return 'System message';
  return one.length > EVENT_CHARS ? `${one.slice(0, EVENT_CHARS).trimEnd()}…` : one;
}
/** A background notice, another AI session's message or a system notice: a small centred grey line that opens to the full text. */
/** What kind of message no person typed: the tag on its line. */
const eventKind = (text: string) => {
  const t = text.trimStart();
  if (t.startsWith('<task-notification')) return 'Background task';
  if (t.startsWith('<cross-session-message') || t.startsWith('<artifact-content')) return 'Message from another session';
  return 'System';
};

function EventLine({ it, when }: { it: ChatItem; when?: string }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  return (
    <div className="flex flex-col items-center gap-1" data-chat="event">
      <div className="flex w-full items-center gap-2">
        <span className="h-px min-w-4 flex-1" style={{ background: T.border }} aria-hidden />
        <button type="button" onClick={() => setOpen((v) => !v)} aria-expanded={open} aria-controls={id}
          className={`inline-flex min-w-0 max-w-[85%] items-center gap-1.5 rounded-full border px-2.5 py-[3px] text-[11.5px] hover:bg-[#F1F4F6] ${focusRing}`}
          style={{ borderColor: T.border, background: T.subtle, color: T.muted }}>
          <Bell size={11} className="shrink-0" aria-hidden />
          <span className="sr-only">Not typed by a person: </span>
          <span className="shrink-0 rounded-full px-1.5 text-[10.5px] font-semibold" style={{ background: T.soft, color: T.base }}>{eventKind(it.text)}</span>
          <span className="min-w-0 truncate">{eventSummary(it.text)}</span>
          {when && <span className="shrink-0 tabular-nums" style={{ color: T.faint }}>· {when}</span>}
          {open ? <ChevronDown size={12} className="shrink-0" aria-hidden /> : <ChevronRight size={12} className="shrink-0" aria-hidden />}
        </button>
        <span className="h-px min-w-4 flex-1" style={{ background: T.border }} aria-hidden />
      </div>
      {open && (
        <div id={id} className="w-full max-w-[85%]">
          <pre className="m-0 max-h-[320px] overflow-auto whitespace-pre-wrap rounded-md border bg-[#F8FAFC] p-2.5 font-mono text-[11.5px] [overflow-wrap:anywhere]"
            style={{ borderColor: T.border, color: T.text }}>{it.text}</pre>
          <Note it={it} />
        </div>
      )}
    </div>
  );
}

function CallDetail({ c }: { c: ToolCall }) {
  return (
    <div className="flex flex-col gap-1.5">
      {[c.input, c.output].filter((x): x is ChatItem => !!x).map((it) => (
        <div key={it.role} className="min-w-0">
          <p className="m-0 mb-0.5 text-[10.5px] font-semibold uppercase tracking-[.04em]" style={{ color: T.muted }}>
            {it.role === 'tool_input' ? 'Asked' : 'Result'}{masked(it) ? ` · ${masked(it)}` : ''}
          </p>
          <pre className="m-0 max-h-[260px] overflow-auto whitespace-pre-wrap rounded bg-[#F8FAFC] p-2 font-mono text-[11.5px] [overflow-wrap:anywhere]" style={{ color: T.text }}>{it.text}</pre>
        </div>
      ))}
    </div>
  );
}

const failedCall = (c: ToolCall) => (c.input?.tool_status ?? c.output?.tool_status) === 'error';
const preview = (c: ToolCall) => (c.input?.text ?? '').replace(/\s+/g, ' ').slice(0, 120);

/** "mcp__claude-in-chrome__computer" -> "computer (Chrome)", "mcp__ccd_turn__update_plan" -> "update_plan (ccd turn)". */
function serverLabel(server: string): string {
  if (/^[0-9a-f]{8}-[0-9a-f]{4}-/i.test(server)) return 'connector';
  const words = server.replace(/^plugin_[^_]+_/, '').replace(/[_-]+/g, ' ').trim();
  const short = words.replace(/^claude in /i, '');
  return short === words ? words : short.charAt(0).toUpperCase() + short.slice(1);
}
function friendlyTool(raw: string): string {
  const m = /^mcp__(.+?)__(.+)$/.exec(raw);
  return m ? `${m[2]} (${serverLabel(m[1])})` : raw;
}

/** A call in an opened group: one line, opens to its input and output. */
function CallRow({ c }: { c: ToolCall }) {
  const [open, setOpen] = useState(false);
  const toolMs = c.input?.tool_ms ?? c.output?.tool_ms;
  return (
    <li className="min-w-0 border-b last:border-b-0" style={{ borderColor: T.line }}>
      <button type="button" onClick={() => setOpen((v) => !v)} aria-expanded={open}
        className={`flex w-full min-w-0 items-center gap-1.5 px-1 py-1 text-left text-[11.5px] hover:bg-[#F8FAFC] ${focusRing}`}>
        {open ? <ChevronDown size={12} className="shrink-0" aria-hidden /> : <ChevronRight size={12} className="shrink-0" aria-hidden />}
        <span className="min-w-0 flex-1 truncate font-mono" style={{ color: T.ink2 }}>{preview(c) || c.tool}</span>
        {toolMs ? <span className="shrink-0 tabular-nums" style={{ color: T.muted }}>{ms(toolMs)}</span> : null}
        {failedCall(c) && <span className="shrink-0 font-semibold" style={{ color: T.danger }}>failed</span>}
      </button>
      {open && <div className="px-1 pb-2"><CallDetail c={c} /></div>}
    </li>
  );
}

type Tally = { tool: string; count: number; failed: number };
const SUMMARY_TOOLS = 3;

/** Calls per tool, most used first; from the readable calls, else from the turn's tool counts (no failures known). */
function tallies(calls: ToolCall[], used: ChatTurn['tools_used']): Tally[] {
  if (!calls.length) return used.map((u) => ({ tool: u.name, count: u.count, failed: 0 })).sort((a, b) => b.count - a.count);
  const by = new Map<string, Tally>();
  calls.forEach((c) => {
    const r = by.get(c.tool) ?? { tool: c.tool, count: 0, failed: 0 };
    by.set(c.tool, { ...r, count: r.count + 1, failed: r.failed + (failedCall(c) ? 1 : 0) });
  });
  return Array.from(by.values()).sort((a, b) => b.count - a.count);
}

const FailedCount = ({ n }: { n: number }) => (n > 0 ? <span className="font-semibold" style={{ color: T.danger }}> ({n} failed)</span> : null);

/** "110 tool calls · Bash 43 (1 failed) · Edit 14 · Agent 12 · +9 more ▸" — one line that opens the chips. */
function ToolSummary({ rows, open, onToggle, panelId }: { rows: Tally[]; open: boolean; onToggle: () => void; panelId: string }) {
  const total = rows.reduce((s, r) => s + r.count, 0);
  const rest = rows.slice(SUMMARY_TOOLS);
  return (
    <button type="button" onClick={onToggle} aria-expanded={open} aria-controls={panelId}
      className={`flex w-fit max-w-full min-w-0 items-center gap-1.5 rounded-md px-1 py-0.5 text-left text-[11.5px] hover:bg-[#F1F4F6] ${focusRing}`} style={{ color: T.muted }}>
      <Wrench size={11} className="shrink-0" aria-hidden style={{ color: T.warning }} />
      <span className="min-w-0 truncate">
        <b className="font-semibold" style={{ color: T.ink2 }}>{total.toLocaleString()} tool call{total === 1 ? '' : 's'}</b>
        {rows.slice(0, SUMMARY_TOOLS).map((r) => (
          <span key={r.tool} title={r.tool}> · {friendlyTool(r.tool)} <span className="tabular-nums">{r.count}</span><FailedCount n={r.failed} /></span>
        ))}
        {rest.length > 0 && <span> · +{rest.length} more<FailedCount n={rest.reduce((s, r) => s + r.failed, 0)} /></span>}
      </span>
      {open ? <ChevronDown size={12} className="shrink-0" aria-hidden /> : <ChevronRight size={12} className="shrink-0" aria-hidden />}
    </button>
  );
}

/** The chip grid: one chip per call when there are 3 or fewer, else one per tool with its count; a chip opens below the row. */
function ToolChips({ calls }: { calls: ToolCall[] }) {
  const [open, setOpen] = useState<string | null>(null);
  const groups = useMemo(() => {
    if (calls.length <= 3) return calls.map((c) => ({ key: c.id, tool: c.tool, calls: [c] }));
    const by = new Map<string, ToolCall[]>();
    calls.forEach((c) => by.set(c.tool, [...(by.get(c.tool) ?? []), c]));
    return Array.from(by).sort((a, b) => b[1].length - a[1].length).map(([tool, cs]) => ({ key: tool, tool, calls: cs }));
  }, [calls]);
  const g = groups.find((x) => x.key === open);
  return (
    <>
      <div className="flex flex-wrap gap-1.5">
        {groups.map((x) => {
          const failed = x.calls.filter(failedCall).length;
          const one = x.calls.length === 1 ? x.calls[0] : null;
          const toolMs = one ? one.input?.tool_ms ?? one.output?.tool_ms : null;
          return (
            <button key={x.key} type="button" onClick={() => setOpen(open === x.key ? null : x.key)} aria-expanded={open === x.key}
              title={one ? `${x.tool}${preview(one) ? `: ${preview(one)}` : ''}` : `${x.calls.length} calls of ${x.tool}`}
              className={`flex max-w-full min-w-0 items-center gap-1.5 rounded-full border px-2.5 py-[2px] text-[11.5px] hover:bg-[#F1F4F6] ${focusRing}`}
              style={{ borderColor: failed ? '#F3C5C5' : open === x.key ? T.base : T.border, color: T.ink2, background: failed ? '#FDF3F3' : T.subtle }}>
              {open === x.key ? <ChevronDown size={12} className="shrink-0" aria-hidden /> : <ChevronRight size={12} className="shrink-0" aria-hidden />}
              <span className="shrink-0 font-semibold">{friendlyTool(x.tool)}</span>
              {one ? preview(one) && <span className="min-w-0 max-w-[260px] truncate font-mono text-[11px]" style={{ color: T.muted }}>{preview(one)}</span>
                : <span className="shrink-0 tabular-nums" style={{ color: T.muted }}>×{x.calls.length}</span>}
              {toolMs ? <span className="shrink-0 tabular-nums" style={{ color: T.muted }}>{ms(toolMs)}</span> : null}
              {failed > 0 && <span className="shrink-0 font-semibold" style={{ color: T.danger }}>{one ? 'failed' : `${failed} failed`}</span>}
            </button>
          );
        })}
      </div>
      {g && (
        <div className="mt-1.5 rounded-lg border p-2" style={{ borderColor: T.border }}>
          {g.calls.length === 1 ? <CallDetail c={g.calls[0]} /> : <ul className="m-0 list-none p-0">{g.calls.map((c) => <CallRow key={c.id} c={c} />)}</ul>}
        </div>
      )}
    </>
  );
}

/** The tools of a turn: one summary line, closed by default; opened, the chips (each opens to its calls' input and output). */
function Tools({ calls, used }: { calls: ToolCall[]; used: ChatTurn['tools_used'] }) {
  const [shown, setShown] = useState(false);
  const panelId = useId();
  const rows = useMemo(() => tallies(calls, used), [calls, used]);
  if (!rows.length) return null;
  return (
    <div className="border-t px-2.5 py-1" style={{ borderColor: T.line }} data-chat="tools">
      <ToolSummary rows={rows} open={shown} onToggle={() => setShown((v) => !v)} panelId={panelId} />
      {shown && (
        <div id={panelId} className="px-1 pb-1.5 pt-1">
          {calls.length ? <ToolChips calls={calls} /> : (
            <>
              <div className="flex flex-wrap gap-1.5">
                {rows.map((r) => (
                  <span key={r.tool} title={r.tool} className="inline-flex items-center gap-1 rounded-full border px-2 py-[2px] text-[11.5px]" style={{ borderColor: T.border, background: T.subtle, color: T.ink2 }}>
                    <span className="font-semibold">{friendlyTool(r.tool)}</span>{r.count > 1 && <span className="tabular-nums" style={{ color: T.muted }}>×{r.count}</span>}
                  </span>
                ))}
              </div>
              <p className="m-0 mt-1 text-[10.5px]" style={{ color: T.faint }}>What each tool was asked is shown to administrators only.</p>
            </>
          )}
        </div>
      )}
    </div>
  );
}

const pill = 'inline-flex items-center rounded-full px-1.5 py-[1px] text-[10.5px] font-semibold';

function UsageStrip({ t }: { t: ChatTurn }) {
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 border-b px-3 py-1.5 text-[11px] tabular-nums" style={{ borderColor: T.line, background: T.subtle, color: T.muted }}>
      {t.model && <span className="font-mono font-semibold" style={{ color: T.ink2 }}>{t.model}</span>}
      <span title="Time the AI was busy on this prompt; pauses over 15 minutes are not counted">answered in <b className="font-semibold" style={{ color: T.ink2 }}>{ms(t.duration_ms)}</b></span>
      {t.first_token_ms != null && t.first_token_ms > 0 && <span title="From the prompt to the AI's first words">first reply {ms(t.first_token_ms)}</span>}
      <span title={`${t.tokens_in.toLocaleString()} new prompt tokens · ${t.tokens_out.toLocaleString()} written by the AI · ${t.cache_read.toLocaleString()} read from the prompt cache (cheaper)`}>
        {compact(t.tokens_in)} in · {compact(t.tokens_out)} out · {compact(t.cache_read)} cached
      </span>
      <span title="At the vendor's list price" style={{ color: T.ink2 }}>{usd(t.cost_usd)}</span>
      <Flags t={t} />
    </div>
  );
}

function Flags({ t }: { t: ChatTurn }) {
  return (
    <>
      {t.rule_hits > 0 && <span className={pill} style={{ color: T.danger, background: '#FEF2F2' }}
        title="Rules this prompt, its answer or a tool step broke; masked and raised as a finding">{t.rule_hits} rule hit{t.rule_hits > 1 ? 's' : ''}</span>}
      {t.status === 'error' && <span className={pill} style={{ color: '#9A3412', background: '#FFF1E7' }} title="A step failed: a tool error or a stopped answer">
        {t.errors > 1 ? `${t.errors} errors` : 'error'}</span>}
    </>
  );
}

/** The AI's side of a turn: usage, then the answer, then the one-line tool summary (so the answer is read first). */
function ReplyCard({ t, replies, calls }: { t: ChatTurn; replies: ChatItem[]; calls: ToolCall[] }) {
  return (
    <div className="flex max-w-[88%] gap-2">
      <span className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full" style={{ background: T.soft, color: T.base }} aria-hidden><Bot size={13} /></span>
      <div className="min-w-0 flex-1 overflow-hidden rounded-2xl rounded-tl-sm border bg-white" style={{ borderColor: T.border }}>
        <span className="sr-only">AI: </span>
        <UsageStrip t={t} />
        <div className="px-3.5 py-2 text-[13px] leading-relaxed" style={{ color: T.text }}>
          {replies.length ? (
            <Folded long={isLong(replies.map((r) => r.text).join('\n'))} fade="from-white" what="answer">
              {replies.map((r, i) => (
                <div key={i} className={`min-w-0 [overflow-wrap:anywhere] ${i ? 'mt-2 border-t pt-2' : ''}`} style={{ borderColor: T.line }}>
                  <ReactMarkdown remarkPlugins={[remarkGfm]} components={MD}>{r.text}</ReactMarkdown>
                  <Note it={r} />
                </div>
              ))}
            </Folded>
          ) : <p className="m-0 text-[12px]" style={{ color: T.faint }}>{t.items.length ? 'No written answer: the AI only used tools (below).' : 'No text was kept for this prompt.'}</p>}
        </div>
        <Tools calls={calls} used={t.tools_used ?? []} />
      </div>
    </div>
  );
}

/** A turn no person started: the AI's work stays closed behind one line (open when it broke a rule, so a rule-hit jump lands on it). */
function BackgroundReply({ t, replies, calls }: { t: ChatTurn; replies: ChatItem[]; calls: ToolCall[] }) {
  const [open, setOpen] = useState(t.rule_hits > 0);
  const id = useId();
  const n = calls.length || t.tool_calls;
  const facts = [t.duration_ms > 0 ? `worked ${ms(t.duration_ms)}` : '', n ? `${n.toLocaleString()} tool call${n > 1 ? 's' : ''}` : '',
    replies.length ? 'wrote an answer' : ''].filter(Boolean).join(' · ');
  return (
    <div className="flex flex-col gap-1.5" data-chat="reply">
      <button type="button" onClick={() => setOpen((v) => !v)} aria-expanded={open} aria-controls={id}
        className={`inline-flex w-fit max-w-full min-w-0 items-center gap-1.5 rounded-md px-1 py-0.5 text-left text-[12px] hover:bg-[#F1F4F6] ${focusRing}`}>
        {open ? <ChevronDown size={12} className="shrink-0" aria-hidden style={{ color: T.base }} /> : <ChevronRight size={12} className="shrink-0" aria-hidden style={{ color: T.base }} />}
        <Bot size={13} className="shrink-0" aria-hidden style={{ color: T.base }} />
        <span className="shrink-0 font-semibold" style={{ color: T.base }}>{open ? 'Hide what the AI did' : 'Show what the AI did'}</span>
        {facts && <span className="min-w-0 truncate tabular-nums" style={{ color: T.muted }}>{facts}</span>}
        <Flags t={t} />
      </button>
      {open && <div id={id}><ReplyCard t={t} replies={replies} calls={calls} /></div>}
    </div>
  );
}

type Block = { kind: 'prompts'; items: ChatItem[] } | { kind: 'event'; item: ChatItem };

/** Prompts and events in the order they came; prompts typed one after another (tool steps between them) form one stack. */
function conversationBlocks(items: ChatItem[]): Block[] {
  return items.reduce<Block[]>((acc, it) => {
    if (it.role === 'event') return [...acc, { kind: 'event', item: it }];
    if (it.role !== 'prompt') return acc;
    const last = acc[acc.length - 1];
    return last?.kind === 'prompts' ? [...acc.slice(0, -1), { kind: 'prompts', items: [...last.items, it] }] : [...acc, { kind: 'prompts', items: [it] }];
  }, []);
}

function TurnChat({ t }: { t: ChatTurn }) {
  const replies = useMemo(() => t.items.filter((i) => i.role === 'reply'), [t.items]);
  const calls = useMemo(() => toolCalls(t.items), [t.items]);
  const blocks = useMemo(() => conversationBlocks(t.items), [t.items]);
  // no prompt a person typed: a background task's, another session's or the AI's own continuation
  const background = t.by_person === false || !blocks.some((b) => b.kind === 'prompts');
  const when = shortWhen(t.started_at);
  return (
    <section id={`prompt-${t.idx}`} tabIndex={-1} className="flex scroll-mt-2 flex-col gap-2 border-t px-4 py-3 outline-none" style={{ borderColor: T.line }}
      data-chat-turn={t.idx} data-chat-background={background || undefined} aria-label={background ? `Background message ${t.idx}` : `Prompt ${t.idx}`}>
      {!background && (
        <p className="m-0 flex items-center justify-between gap-2 text-[11px]" style={{ color: T.muted }}>
          <span className="font-semibold" style={{ color: T.ink2 }}>Prompt {t.prompt_no ?? t.idx}</span>
          <span className="tabular-nums">{when}</span>
        </p>
      )}
      {background && !blocks.length && (
        <p className="m-0 flex items-center justify-center gap-2 text-[11.5px]" style={{ color: T.muted }} data-chat="event">
          <span className="rounded-full px-1.5 text-[10.5px] font-semibold" style={{ background: T.soft, color: T.base }}>Background</span>
          The AI went on without a new prompt (after a background task or another session&apos;s message) · {when}
        </p>
      )}
      {blocks.map((b, i) => (b.kind === 'event'
        ? <EventLine key={i} it={b.item} when={background && i === 0 ? when : undefined} />
        : <PromptStack key={i} items={b.items} />))}
      {background ? <BackgroundReply t={t} replies={replies} calls={calls} />
        : <div data-chat="reply"><ReplyCard t={t} replies={replies} calls={calls} /></div>}
    </section>
  );
}

function Pager({ f, total, shown, setF }: { f: ChatFilter; total: number; shown: number; setF: (f: ChatFilter) => void }) {
  if (total <= CHAT_PAGE) return null;
  const b = `${btn} inline-flex items-center gap-0.5 !px-2 !py-1 !text-[12px]`;
  return (
    <span className="flex gap-1.5">
      <button type="button" className={b} style={{ borderColor: T.border }} disabled={f.offset === 0}
        onClick={() => setF({ ...f, offset: Math.max(0, f.offset - CHAT_PAGE) })}><ChevronLeft size={13} aria-hidden />Earlier prompts</button>
      <button type="button" className={b} style={{ borderColor: T.border }} disabled={f.offset + shown >= total}
        onClick={() => setF({ ...f, offset: f.offset + CHAT_PAGE })}>Later prompts<ChevronRight size={13} aria-hidden /></button>
    </span>
  );
}

function Toggle({ on, onClick, children }: { on: boolean; onClick: () => void; children: ReactNode }) {
  return (
    <button type="button" aria-pressed={on} onClick={onClick}
      className={`h-[28px] rounded-md border px-2.5 text-[12px] font-semibold ${focusRing}`}
      style={on ? { borderColor: T.base, background: T.base, color: '#fff' } : { borderColor: T.border, background: '#fff', color: T.ink2 }}>
      {children}
    </button>
  );
}

/** The conversation, one page at a time; `target` (a prompt's number) is scrolled to once its page is shown. */
export function ChatView({ sid, f, setF, canSearch, target, onTargetShown }: {
  sid: string; f: ChatFilter; setF: (f: ChatFilter) => void; canSearch: boolean; target: number | null; onTargetShown: () => void;
}) {
  const params: ChatParams = { offset: f.offset, since: f.since, until: f.until, only: f.only, q: canSearch && f.q ? f.q : undefined };
  const q = useQuery({ queryKey: QK.chat(sid, params), queryFn: () => getChat(sid, params), placeholderData: keepPreviousData });
  const [draft, setDraft] = useState(f.q ?? '');
  useEffect(() => setDraft(f.q ?? ''), [f.q]);
  const ready = !!q.data && !q.isPlaceholderData;
  useEffect(() => {
    if (target == null || !ready) return;
    const el = document.getElementById(`prompt-${target}`);
    if (el) {
      el.scrollIntoView({ behavior: 'smooth', block: 'start' });
      el.focus({ preventScroll: true });
      el.animate?.([{ background: '#FFF7D6' }, { background: 'transparent' }], { duration: 1800 });
    }
    onTargetShown();
  }, [target, ready, onTargetShown]);

  const set = (patch: Partial<ChatFilter>) => setF({ ...f, ...patch, offset: 0 });
  const p = q.data;
  const filtered = !!(f.since || f.until || f.only || (canSearch && f.q));
  const count = !p ? '' : !p.total ? (filtered ? 'No prompts match' : 'No prompts')
    : `Showing prompts ${p.offset + 1}–${p.offset + p.turns.length} of ${p.total.toLocaleString()}${p.total !== p.turns_in_session ? ` matching (${p.turns_in_session.toLocaleString()} in the session)` : ''}`;
  const note = !p ? null : !p.can_read_content ? 'Only administrators read the conversation text; the timings, counts and tools are shown.'
    : p.content_deleted ? 'The conversation text of this session was deleted; the timings and counts stay.'
      : p.turns.length && p.turns.every((t) => !t.items.length) ? 'Text capture is off for this organisation, so only the timings and counts were kept.' : null;

  return (
    <div data-chat-view>
      <div className="flex flex-wrap items-center gap-2 border-b px-4 py-2" style={{ borderColor: T.border, background: T.subtle }}>
        <DateTimeRange since={f.since} until={f.until} onChange={(since, until) => set({ since, until })} />
        {(f.since || f.until) && (
          <button type="button" onClick={() => set({ since: undefined, until: undefined })}
            className={`cursor-pointer border-0 bg-transparent p-0 text-[12px] font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>Whole session</button>
        )}
        {canSearch && (
          <form role="search" className="relative" onSubmit={(e) => { e.preventDefault(); set({ q: draft.trim() || undefined }); }}>
            <Search size={13} className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2" style={{ color: T.faint }} aria-hidden />
            <input type="search" value={draft} onChange={(e) => { setDraft(e.target.value); if (!e.target.value && f.q) set({ q: undefined }); }}
              placeholder="Search prompts and answers" aria-label="Search the prompts, answers and tool text (press Enter)"
              className={`h-[28px] w-[220px] rounded-md border bg-white pl-7 pr-2 text-[12px] ${focusRing}`} style={{ borderColor: T.border, color: T.text }} />
          </form>
        )}
        <Toggle on={f.only === 'errors'} onClick={() => set({ only: f.only === 'errors' ? undefined : 'errors' })}>Only with errors</Toggle>
        <Toggle on={f.only === 'rule_hits'} onClick={() => set({ only: f.only === 'rule_hits' ? undefined : 'rule_hits' })}>Only rule hits</Toggle>
      </div>
      {q.isLoading ? <Loading what="the conversation" /> : q.isError || !p ? <Failed message="Could not load the conversation." onRetry={() => q.refetch()} /> : (
        <div className={q.isPlaceholderData ? 'opacity-60 transition-opacity' : ''} aria-busy={q.isFetching}>
          <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-2 text-[12px] tabular-nums" style={{ color: T.muted }}>
            <span aria-live="polite">{count}</span>
            <Pager f={f} total={p.total} shown={p.turns.length} setF={setF} />
          </div>
          {note && <p className="m-0 px-4 pb-2 text-[12px]" style={{ color: T.muted }}>{note}</p>}
          {!p.turns.length ? (
            <Empty title={filtered ? 'No prompts match these filters' : 'No prompts in this session'}>
              {filtered ? 'Widen the time range, clear the search or turn off a filter.' : undefined}
            </Empty>
          ) : <div className="mx-auto w-full max-w-[820px]" data-chat-column>{p.turns.map((t) => <TurnChat key={t.id} t={t} />)}</div>}
          {p.turns.length > 3 && p.total > CHAT_PAGE && (
            <div className="flex flex-wrap items-center justify-between gap-2 border-t px-4 py-2 text-[12px] tabular-nums" style={{ borderColor: T.line, color: T.muted }}>
              <span>{count}</span>
              <Pager f={f} total={p.total} shown={p.turns.length} setF={(nf) => { setF(nf); document.querySelector('[data-chat-view]')?.scrollIntoView({ block: 'start' }); }} />
            </div>
          )}
        </div>
      )}
    </div>
  );
}

const ACT: { key: keyof SessionActivity; title: string; mono?: boolean }[] = [
  { key: 'files', title: 'Files read or changed', mono: true }, { key: 'commands', title: 'Programs run', mono: true },
  { key: 'web', title: 'Websites opened', mono: true }, { key: 'mcp', title: 'MCP servers used' }, { key: 'tools', title: 'Tools used' },
];
const SHOWN = 10;

export function ActivityBox({ a }: { a?: SessionActivity | null }) {
  const [more, setMore] = useState<Record<string, boolean>>({});
  const lists = ACT.map((c) => ({ ...c, rows: Object.entries(a?.[c.key] ?? {}).sort((x, y) => y[1] - x[1]) })).filter((c) => c.rows.length);
  const rep = a?.reported ?? {};
  const prs = Object.keys(a?.prs ?? {});
  const facts = [
    rep.cost_usd != null && `${new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(rep.cost_usd)} cost`,
    (rep.lines_added != null || rep.lines_removed != null) && `+${(rep.lines_added ?? 0).toLocaleString()} / −${(rep.lines_removed ?? 0).toLocaleString()} lines of code`,
    rep.api_ms != null && `${Math.round(rep.api_ms / 60000).toLocaleString()} min waiting on the model`,
  ].filter(Boolean) as string[];
  if (!lists.length && !facts.length && !prs.length) return null;
  const sub = a?.subagents?.count ? `${a.subagents.count} sub-agent${a.subagents.count > 1 ? 's' : ''} started · ` : '';
  return (
    <Box title="What the AI touched" sub={`${sub}from the tool calls of this session, most used first`}>
      {(facts.length > 0 || prs.length > 0) && (
        <div className="flex flex-col gap-1.5 border-b px-4 py-2.5 text-[12px]" style={{ borderColor: T.line, color: T.ink2 }} data-chat-reported>
          {facts.length > 0 && <p className="m-0"><span className="font-semibold" style={{ color: T.text }}>As the app reports it: </span>{facts.join(' · ')}</p>}
          {prs.length > 0 && (
            <p className="m-0 [overflow-wrap:anywhere]"><span className="font-semibold" style={{ color: T.text }}>Pull requests opened ({prs.length}): </span>
              {prs.map((u, i) => (
                <span key={u}>{i > 0 && ', '}{/^https:\/\//.test(u)
                  ? <a href={u} target="_blank" rel="noopener noreferrer" className="font-mono text-[11.5px] hover:underline" style={{ color: T.base }}>{u.replace(/^https:\/\/(www\.)?github\.com\//, '')}</a>
                  : <span className="font-mono text-[11.5px]">{u}</span>}</span>
              ))}
            </p>
          )}
        </div>
      )}
      <div className="grid gap-x-6 gap-y-4 px-4 py-3 lg:grid-cols-2" data-chat-activity>
        {lists.map((c) => {
          const rows = more[c.key] ? c.rows : c.rows.slice(0, SHOWN);
          return (
            <div key={c.key} className="min-w-0">
              <table className="w-full table-fixed border-collapse text-[12px] [&_td]:!py-[3px] [&_th]:!py-[4px]">
                <colgroup><col /><col style={{ width: 64 }} /></colgroup>
                <thead>
                  <tr className="border-b" style={{ borderColor: T.border }}>
                    <th scope="col" className="px-1 text-left text-[10.5px] font-bold uppercase tracking-[.05em]" style={{ color: T.muted }}>{c.title} ({c.rows.length})</th>
                    <th scope="col" className="px-1 text-right text-[10.5px] font-bold uppercase tracking-[.05em]" style={{ color: T.muted }}>Uses</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map(([k, n]) => (
                    <tr key={k} className="border-b last:border-b-0" style={{ borderColor: T.line }}>
                      <td className={`px-1 [overflow-wrap:anywhere] ${c.mono ? 'font-mono text-[11.5px]' : 'font-semibold'}`} style={{ color: T.text }}>{k}</td>
                      <td className="px-1 text-right tabular-nums" style={{ color: T.ink2 }}>{n.toLocaleString()}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {c.rows.length > SHOWN && (
                <button type="button" onClick={() => setMore((m) => ({ ...m, [c.key]: !m[c.key] }))}
                  className={`mt-1 cursor-pointer border-0 bg-transparent p-0 text-[11.5px] font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>
                  {more[c.key] ? 'Show fewer' : `Show all ${c.rows.length}`}
                </button>
              )}
            </div>
          );
        })}
      </div>
    </Box>
  );
}
