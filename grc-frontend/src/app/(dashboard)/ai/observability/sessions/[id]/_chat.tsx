'use client';

/** A session read off an AI program's own files, shown as the conversation it was: the user's prompts on the right,
 *  the AI's answers on the left, each tool call as a chip that opens to its input and output. Pages of 20 prompts
 *  (GET /sessions/{id}/conversation); each page read is audited. Plus what the session touched (files, programs,
 *  websites, MCP servers). */
import { useMemo, useState } from 'react';
import { useInfiniteQuery } from '@tanstack/react-query';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { Bot, ChevronDown, ChevronRight, User, Wrench } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import { getChat, QK, type ChatItem, type ChatTurn, type SessionActivity } from '../../_api';
import { Box, Empty, Failed, Loading, btn, compact, ms, usd, when } from '../../_ui';

type Block = { kind: 'text'; item: ChatItem } | { kind: 'tool'; id: string; tool: string; input?: ChatItem; output?: ChatItem };

/** Tool input and output of the same call become one chip, in the order the call was made. */
function blocks(items: ChatItem[]): Block[] {
  const out: Block[] = [];
  const tools = new Map<string, Extract<Block, { kind: 'tool' }>>();
  for (const it of items) {
    if (it.role === 'prompt' || it.role === 'reply') { out.push({ kind: 'text', item: it }); continue; }
    const id = it.span_id ?? `${out.length}`;
    let b = tools.get(id);
    if (!b) { b = { kind: 'tool', id, tool: it.tool ?? 'tool' }; tools.set(id, b); out.push(b); }
    if (it.role === 'tool_input') b.input = it; else b.output = it;
    if (it.tool) b.tool = it.tool;
  }
  return out;
}

const masked = (it: ChatItem) => [it.secrets_masked ? `${it.secrets_masked} secret${it.secrets_masked > 1 ? 's' : ''} hidden` : '',
  it.pii_masked ? 'personal data hidden' : '', it.truncated ? 'shortened' : ''].filter(Boolean).join(' · ');

function Bubble({ it }: { it: ChatItem }) {
  const user = it.role === 'prompt';
  const note = masked(it);
  return (
    <div className={`flex gap-2 ${user ? 'flex-row-reverse' : ''}`} data-chat={it.role}>
      <span className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full" style={{ background: user ? T.base : T.soft, color: user ? '#fff' : T.base }} aria-hidden>
        {user ? <User size={13} /> : <Bot size={13} />}
      </span>
      <div className={`max-w-[78%] rounded-2xl px-3.5 py-2 text-[13px] leading-relaxed ${user ? 'rounded-tr-sm' : 'rounded-tl-sm border'}`}
        style={{ background: user ? '#E8F1F8' : '#fff', borderColor: T.border, color: T.text }}>
        <span className="sr-only">{user ? 'User: ' : 'AI: '}</span>
        {user ? <div className="whitespace-pre-wrap break-words">{it.text}</div> : (
          // answers are Markdown: headings, lists, code and tables read as written
          <div className="prose prose-sm max-w-none break-words prose-headings:mb-1 prose-headings:mt-2 prose-headings:text-[13.5px] prose-p:my-1.5 prose-pre:my-1.5 prose-pre:max-h-[360px] prose-pre:overflow-auto prose-pre:bg-[#F8FAFC] prose-pre:text-[#0F172A] prose-code:text-[#014A81] prose-code:before:content-none prose-code:after:content-none prose-table:text-[12px]">
            <ReactMarkdown remarkPlugins={[remarkGfm]}>{it.text}</ReactMarkdown>
          </div>
        )}
        {note && <p className="m-0 mt-1 text-[10.5px]" style={{ color: T.muted }}>{note}</p>}
      </div>
    </div>
  );
}

function ToolChip({ b }: { b: Extract<Block, { kind: 'tool' }> }) {
  const [open, setOpen] = useState(false);
  const failed = b.output && (b.input?.tool_status ?? b.output.tool_status) === 'error';
  const toolMs = b.input?.tool_ms ?? b.output?.tool_ms;
  const preview = (b.input?.text ?? '').replace(/\s+/g, ' ').slice(0, 90);
  return (
    <div className="ml-8 max-w-[85%]" data-chat="tool">
      <button type="button" onClick={() => setOpen((v) => !v)} aria-expanded={open}
        className={`flex max-w-full items-center gap-1.5 rounded-full border px-2.5 py-[3px] text-[11.5px] hover:bg-[#F8FAFC] ${focusRing}`}
        style={{ borderColor: failed ? '#F3C5C5' : T.border, color: T.ink2, background: failed ? '#FDF3F3' : T.subtle }}>
        {open ? <ChevronDown size={12} aria-hidden /> : <ChevronRight size={12} aria-hidden />}
        <Wrench size={12} aria-hidden style={{ color: T.warning }} />
        <span className="font-semibold">{b.tool}</span>
        {preview && <span className="truncate font-mono text-[11px]" style={{ color: T.muted }}>{preview}</span>}
        {toolMs ? <span className="shrink-0 tabular-nums" style={{ color: T.muted }}>{ms(toolMs)}</span> : null}
        {failed && <span className="shrink-0 font-semibold" style={{ color: T.danger }}>failed</span>}
      </button>
      {open && (
        <div className="mt-1 flex flex-col gap-1.5 rounded-lg border p-2" style={{ borderColor: T.border, background: '#fff' }}>
          {[b.input, b.output].filter(Boolean).map((it) => (
            <div key={it!.role}>
              <p className="m-0 mb-0.5 text-[10.5px] font-semibold uppercase tracking-[.04em]" style={{ color: T.muted }}>
                {it!.role === 'tool_input' ? 'Asked' : 'Result'}{masked(it!) ? ` · ${masked(it!)}` : ''}
              </p>
              <pre className="m-0 max-h-[260px] overflow-auto whitespace-pre-wrap break-words rounded bg-[#F8FAFC] p-2 font-mono text-[11.5px]" style={{ color: T.text }}>{it!.text}</pre>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function TurnChat({ t }: { t: ChatTurn }) {
  const bl = useMemo(() => blocks(t.items), [t.items]);
  return (
    <section className="flex flex-col gap-2 border-t px-4 py-3" style={{ borderColor: T.line }} data-chat-turn={t.idx} aria-label={`Prompt ${t.idx}`}>
      <p className="m-0 flex flex-wrap items-center gap-x-3 text-[11px] tabular-nums" style={{ color: T.muted }}>
        <span className="font-semibold" style={{ color: T.ink2 }}>Prompt {t.idx}</span>
        <span>{when(t.started_at)}</span>
        {t.model && <span className="font-mono">{t.model}</span>}
        <span title="From the prompt to the AI's last step">answered in {ms(t.duration_ms)}</span>
        {t.first_token_ms != null && <span title="From the prompt to the AI's first answer">first reply {ms(t.first_token_ms)}</span>}
        {t.tool_calls > 0 && <span>{t.tool_calls} tool call{t.tool_calls > 1 ? 's' : ''}</span>}
        <span>{compact(t.tokens_in + t.cache_read)} in · {compact(t.tokens_out)} out</span>
        <span>{usd(t.cost_usd)}</span>
        {t.status === 'error' && <span className="font-semibold" style={{ color: T.danger }}>had errors</span>}
      </p>
      {bl.length ? bl.map((b, i) => (b.kind === 'text' ? <Bubble key={i} it={b.item} /> : <ToolChip key={b.id} b={b} />))
        : <p className="m-0 text-[12px]" style={{ color: T.faint }}>No text was kept for this prompt.</p>}
    </section>
  );
}

export function ChatView({ sid }: { sid: string }) {
  const q = useInfiniteQuery({
    queryKey: QK.chat(sid), initialPageParam: 0,
    queryFn: ({ pageParam }) => getChat(sid, pageParam),
    getNextPageParam: (last) => (last.offset + last.turns.length < last.total ? last.offset + last.turns.length : undefined),
  });
  if (q.isLoading) return <Loading what="the conversation" />;
  if (q.isError || !q.data) return <Failed message="Could not load the conversation." onRetry={() => q.refetch()} />;
  const first = q.data.pages[0];
  const turns = q.data.pages.flatMap((p) => p.turns);
  if (!turns.length) return <Empty title="No prompts in this session" />;
  const note = !first.can_read_content ? 'Only administrators read the conversation text; the timings and counts are shown.'
    : first.content_deleted ? 'The conversation text of this session was deleted; the timings and counts stay.'
      : turns.every((t) => !t.items.length) ? 'Text capture is off for this organisation, so only the timings and counts were kept.' : null;
  return (
    <div data-chat-view>
      {note && <p className="m-0 px-4 py-2 text-[12px]" style={{ color: T.muted }}>{note}</p>}
      {turns.map((t) => <TurnChat key={t.id} t={t} />)}
      {q.hasNextPage && (
        <div className="flex justify-center border-t px-4 py-3" style={{ borderColor: T.line }}>
          <button type="button" className={btn} style={{ borderColor: T.border }} disabled={q.isFetchingNextPage} onClick={() => q.fetchNextPage()}>
            {q.isFetchingNextPage ? 'Loading…' : `Show the next prompts (${turns.length} of ${first.total} shown)`}
          </button>
        </div>
      )}
    </div>
  );
}

const ACT: { key: keyof SessionActivity; title: string; mono?: boolean }[] = [
  { key: 'files', title: 'Files read or changed', mono: true }, { key: 'commands', title: 'Programs run', mono: true },
  { key: 'web', title: 'Websites opened', mono: true }, { key: 'mcp', title: 'MCP servers used' }, { key: 'tools', title: 'Tools used' },
];

export function ActivityBox({ a }: { a?: SessionActivity | null }) {
  const [more, setMore] = useState<Record<string, boolean>>({});
  const lists = ACT.map((c) => ({ ...c, rows: Object.entries(a?.[c.key] ?? {}).sort((x, y) => y[1] - x[1]) })).filter((c) => c.rows.length);
  if (!lists.length) return null;
  const sub = a?.subagents?.count ? `${a.subagents.count} sub-agent${a.subagents.count > 1 ? 's' : ''} started · ` : '';
  return (
    <Box title="What the AI touched" sub={`${sub}from the tool calls of this session, most used first`}>
      <div className="grid gap-x-6 gap-y-3 px-4 py-3 md:grid-cols-2 xl:grid-cols-3" data-chat-activity>
        {lists.map((c) => {
          const rows = more[c.key] ? c.rows : c.rows.slice(0, 8);
          return (
            <div key={c.key} className="min-w-0">
              <h4 className="m-0 mb-1 text-[11px] font-bold uppercase tracking-[.05em]" style={{ color: T.muted }}>{c.title} ({c.rows.length})</h4>
              <ul className="m-0 list-none p-0">
                {rows.map(([k, n]) => (
                  <li key={k} className="flex items-baseline justify-between gap-2 border-b py-0.5 text-[12px] last:border-b-0" style={{ borderColor: T.line }}>
                    <span className={`min-w-0 truncate ${c.mono ? 'font-mono text-[11.5px]' : 'font-semibold'}`} title={k} style={{ color: T.text }}>{k}</span>
                    <span className="shrink-0 tabular-nums" style={{ color: T.muted }}>{n}</span>
                  </li>
                ))}
              </ul>
              {c.rows.length > 8 && (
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
