'use client';

/** A session read off an AI program's own files, shown as the conversation it was: the user's prompts on the right,
 *  the AI's answer on the left with its own usage (model, active time, first reply, tokens, cost, rule hits) and its
 *  tool calls as chips that open to their input and output. Filtered by time, text (administrators), errors or rule
 *  hits, in pages of 20 prompts (GET /sessions/{id}/conversation); each page read is audited. Plus what the session
 *  touched (files, programs, websites, MCP servers). */
import { useEffect, useMemo, useState, type ReactNode } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import ReactMarkdown, { type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { Bot, ChevronDown, ChevronLeft, ChevronRight, Search, User, Wrench } from 'lucide-react';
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

function UserBubble({ it }: { it: ChatItem }) {
  return (
    <div className="flex flex-row-reverse gap-2" data-chat="prompt">
      <span className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full" style={{ background: T.base, color: '#fff' }} aria-hidden><User size={13} /></span>
      <div className="min-w-0 max-w-[85%] rounded-2xl rounded-tr-sm px-3.5 py-2 text-[13px] leading-relaxed" style={{ background: '#E8F1F8', color: T.text }}>
        <span className="sr-only">User: </span>
        <Folded long={isLong(it.text)} fade="from-[#E8F1F8]" what="prompt"><div className="whitespace-pre-wrap [overflow-wrap:anywhere]">{it.text}</div></Folded>
        <Note it={it} />
      </div>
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

/** Tool chips: one per call when there are 3 or fewer, else one per tool with its count; a chip opens below the row. */
function Tools({ calls, used }: { calls: ToolCall[]; used: ChatTurn['tools_used'] }) {
  const [open, setOpen] = useState<string | null>(null);
  const groups = useMemo(() => {
    if (calls.length <= 3) return calls.map((c) => ({ key: c.id, tool: c.tool, calls: [c] }));
    const by = new Map<string, ToolCall[]>();
    calls.forEach((c) => by.set(c.tool, [...(by.get(c.tool) ?? []), c]));
    return Array.from(by).sort((a, b) => b[1].length - a[1].length).map(([tool, cs]) => ({ key: tool, tool, calls: cs }));
  }, [calls]);
  if (!calls.length) {
    // no tool text to open (not an administrator, or text capture off): the tools and their counts only
    return used.length ? (
      <div className="flex flex-wrap gap-1.5 px-3 pt-2" title="What each tool was asked is shown to administrators only">
        {used.map((u) => (
          <span key={u.name} className="inline-flex items-center gap-1 rounded-full border px-2 py-[2px] text-[11.5px]" style={{ borderColor: T.border, background: T.subtle, color: T.ink2 }}>
            <Wrench size={11} aria-hidden style={{ color: T.warning }} /><span className="font-semibold">{u.name}</span>{u.count > 1 && <span className="tabular-nums" style={{ color: T.muted }}>×{u.count}</span>}
          </span>
        ))}
      </div>
    ) : null;
  }
  const g = groups.find((x) => x.key === open);
  return (
    <div className="px-3 pt-2" data-chat="tools">
      <div className="flex flex-wrap gap-1.5">
        {groups.map((x) => {
          const failed = x.calls.filter(failedCall).length;
          const one = x.calls.length === 1 ? x.calls[0] : null;
          const toolMs = one ? one.input?.tool_ms ?? one.output?.tool_ms : null;
          return (
            <button key={x.key} type="button" onClick={() => setOpen(open === x.key ? null : x.key)} aria-expanded={open === x.key}
              title={one ? preview(one) || undefined : `${x.calls.length} calls of ${x.tool}`}
              className={`flex max-w-full min-w-0 items-center gap-1.5 rounded-full border px-2.5 py-[2px] text-[11.5px] hover:bg-[#F1F4F6] ${focusRing}`}
              style={{ borderColor: failed ? '#F3C5C5' : open === x.key ? T.base : T.border, color: T.ink2, background: failed ? '#FDF3F3' : T.subtle }}>
              {open === x.key ? <ChevronDown size={12} className="shrink-0" aria-hidden /> : <ChevronRight size={12} className="shrink-0" aria-hidden />}
              <Wrench size={11} className="shrink-0" aria-hidden style={{ color: T.warning }} />
              <span className="shrink-0 font-semibold">{x.tool}</span>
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
      {t.rule_hits > 0 && <span className={pill} style={{ color: T.danger, background: '#FEF2F2' }}
        title="Rules this prompt, its answer or a tool step broke; masked and raised as a finding">{t.rule_hits} rule hit{t.rule_hits > 1 ? 's' : ''}</span>}
      {t.status === 'error' && <span className={pill} style={{ color: '#9A3412', background: '#FFF1E7' }} title="A step failed: a tool error or a stopped answer">
        {t.errors > 1 ? `${t.errors} errors` : 'error'}</span>}
    </div>
  );
}

function TurnChat({ t }: { t: ChatTurn }) {
  const prompts = t.items.filter((i) => i.role === 'prompt');
  const replies = t.items.filter((i) => i.role === 'reply');
  const calls = useMemo(() => toolCalls(t.items), [t.items]);
  return (
    <section id={`prompt-${t.idx}`} tabIndex={-1} className="flex scroll-mt-2 flex-col gap-2 border-t px-4 py-3 outline-none" style={{ borderColor: T.line }}
      data-chat-turn={t.idx} aria-label={`Prompt ${t.idx}`}>
      <p className="m-0 flex items-center justify-between gap-2 text-[11px]" style={{ color: T.muted }}>
        <span className="font-semibold" style={{ color: T.ink2 }}>Prompt {t.idx}</span>
        <span className="tabular-nums">{shortWhen(t.started_at)}</span>
      </p>
      {prompts.map((it, i) => <UserBubble key={i} it={it} />)}
      <div className="flex gap-2" data-chat="reply">
        <span className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full" style={{ background: T.soft, color: T.base }} aria-hidden><Bot size={13} /></span>
        <div className="min-w-0 flex-1 overflow-hidden rounded-2xl rounded-tl-sm border bg-white" style={{ borderColor: T.border }}>
          <span className="sr-only">AI: </span>
          <UsageStrip t={t} />
          <Tools calls={calls} used={t.tools_used ?? []} />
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
            ) : <p className="m-0 text-[12px]" style={{ color: T.faint }}>{t.items.length ? 'No written answer: the AI only used tools.' : 'No text was kept for this prompt.'}</p>}
          </div>
        </div>
      </div>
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
          ) : p.turns.map((t) => <TurnChat key={t.id} t={t} />)}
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
