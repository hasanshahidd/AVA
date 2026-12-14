'use client';

/** A session read off an AI program's own files, shown as a chat that reads like the app's own transcript. Every block
 *  starts with the person's prompt and its numbers (answered in, tokens, cost, rule hits); what the machine began after
 *  it (a background task's finish notice, another session's message, the AI going on by itself) folds into that block
 *  as quiet gray lines, in the order it happened. The newest prompt is on top; older ones load as you scroll down.
 *  Search and filters come from the page's toolbar and are applied on the server (GET /sessions/{id}/conversation, each
 *  page read audited). Works for any AI app: missing parts show less, never break it. */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { isAxiosError } from 'axios';
import { useQuery, useQueryClient, type InfiniteData } from '@tanstack/react-query';
import {
  CalendarClock, ChevronDown, ChevronUp, Coins, Cpu, Hash, ScrollText, Timer, Zap, type LucideIcon,
} from 'lucide-react';
import { T, alpha, focusRing } from '@/lib/interactive/tokens';
import {
  CHAT_PAGE, QK, deleteChatItem, errText, getBackground, type ChatItem, type ChatPage, type ChatTurn, type SessionActivity, type SubAgent,
} from '../../_api';
import { Box, Empty, Failed, Loading, btn, compact, shortWhen, usd } from '../../_ui';
import { ChatContext, DeleteContext, DetailContext, bgIndex, type ChatDetail } from './_detail_ctx';
import { ChatDrawer } from './_drawer';
import { useChatFeed, windowOf, withoutItems, type ChatFilter } from './_feed';
import { PersonPrompt, Timeline, isNotice, logCounts } from './_timeline';
import type { Shown } from './_toolbar';
import { dur, friendlyTool } from './_tool_step';

export type { ChatFilter } from './_feed';

/** No person began it: a background task's, another session's or the AI's own continuation. */
/** A turn no person began: so flagged, or (whatever the flag says; older readers set it wrong) it has lines but no
 *  prompt, or its prompt is a notice or another session's message. */
export const isBackground = (t: ChatTurn) => {
  if (t.by_person === false) return true;
  const prompt = t.items.find((i) => i.role === 'prompt');
  return prompt ? isNotice(prompt.text) : t.items.length > 0;
};

/** One block of the chat: a person's turn (head) and the machine-begun turns after it, as one list of lines.
 *  anchors: chat line id -> the turn that starts there (a jump target inside the block). */
export type ChatBlock = { key: string; head: ChatTurn | null; prompt: ChatItem | null; turns: ChatTurn[]; items: ChatItem[]; anchors: Map<number, number> };

/** Turns (oldest first) to blocks. A person's turn starts a block at its prompt: what the AI did in it before the prompt
 *  arrived (it was still busy with a background task's notice) stays with the block before, and a call begun there
 *  keeps its output with it. A machine-begun turn folds into the block before it. */
export function blocksOf(turns: ChatTurn[]): ChatBlock[] {
  const blocks: ChatBlock[] = [];
  let cur: ChatBlock = { key: 'lead', head: null, prompt: null, turns: [], items: [], anchors: new Map() };
  for (const t of turns) {
    if (isBackground(t)) {
      if (t.items[0]) cur.anchors.set(t.items[0].id, t.idx);
      cur = { ...cur, turns: [...cur.turns, t], items: [...cur.items, ...t.items] };
      continue;
    }
    const k = Math.max(0, t.items.findIndex((i) => i.role === 'prompt'));
    const before = t.items.slice(0, k);
    const open = new Set(before.flatMap((i) => (i.role === 'tool_input' && i.span_id ? [i.span_id] : [])));
    const moved = t.items.slice(k).filter((i) => i.role === 'tool_output' && !!i.span_id && open.has(i.span_id));
    if (before.length || cur.turns.length || cur.items.length) blocks.push({ ...cur, items: [...cur.items, ...before, ...moved] });
    const rest = t.items.slice(k).filter((i) => !moved.includes(i));
    const prompt = rest[0]?.role === 'prompt' ? rest[0] : null;
    cur = { key: `t${t.id}`, head: t, prompt, turns: [t], items: prompt ? rest.slice(1) : rest, anchors: new Map() };
  }
  if (cur.turns.length || cur.items.length) blocks.push(cur);
  return blocks;
}

const sum = (ts: ChatTurn[], f: (t: ChatTurn) => number | null | undefined) => ts.reduce((n, t) => n + (f(t) ?? 0), 0);

/** One small blue box for one number of the prompt; the tooltip carries the full detail. */
function Chip({ icon: Icon, title, children }: { icon?: LucideIcon; title: string; children: ReactNode }) {
  return (
    <span className="inline-flex shrink-0 items-center gap-1 whitespace-nowrap rounded-md border px-1.5 py-[1px] text-[11px] font-semibold"
      style={{ color: T.base, background: T.soft, borderColor: alpha(T.base, 0.18) }} title={title}>
      {Icon && <Icon size={11} aria-hidden />}{children}
    </span>
  );
}
const pill = 'inline-flex shrink-0 items-center whitespace-nowrap rounded-full px-1.5 py-[1px] text-[10.5px] font-semibold';

/** The block's numbers on one row of small blue boxes: prompt number, when, model, answered in, first reply, tokens,
 *  cost; rule hits and errors keep their red marks. */
function StatsLine({ b, no }: { b: ChatBlock; no: number | null }) {
  const ts = b.turns;
  const t0 = b.head ?? ts[0];
  const costs = ts.map((t) => t.cost_usd).filter((c): c is number => c != null);
  const hits = sum(ts, (t) => t.rule_hits);
  const errors = sum(ts, (t) => (t.status === 'error' ? Math.max(1, t.errors) : 0));
  const folded = ts.length - (b.head ? 1 : 0);
  const tin = sum(ts, (t) => t.tokens_in), tout = sum(ts, (t) => t.tokens_out), cached = sum(ts, (t) => t.cache_read);
  const took = dur(sum(ts, (t) => t.duration_ms));
  return (
    <p className="m-0 flex min-w-0 flex-nowrap items-center gap-1 overflow-hidden tabular-nums" data-chat-stats>
      <Chip title={b.head ? "The prompt's number in this session" : 'Lines the AI went on with after an earlier prompt'}>
        {b.head ? `Prompt ${no ?? b.head.prompt_no ?? b.head.idx}` : 'Continued'}</Chip>
      {t0?.started_at && <Chip icon={CalendarClock} title={`Sent ${shortWhen(t0.started_at)}`}>{shortWhen(t0.started_at)}</Chip>}
      {t0?.model && <Chip icon={Cpu} title={`Model: ${t0.model}`}>{t0.model.replace(/^claude-/, '')}</Chip>}
      <Chip icon={Timer}
        title={`Answered in ${took}: the time the AI was busy on this prompt${folded ? `, with the ${folded} turn${folded > 1 ? 's' : ''} it went on with by itself` : ''}; pauses over 15 minutes are not counted`}>
        {took}</Chip>
      {b.head?.first_token_ms ? <Chip icon={Zap} title={`First reply after ${dur(b.head.first_token_ms)}: from the prompt to the AI's first words`}>{dur(b.head.first_token_ms)}</Chip> : null}
      <Chip icon={Hash}
        title={`Tokens: ${tin.toLocaleString()} new prompt tokens in · ${tout.toLocaleString()} written by the AI · ${cached.toLocaleString()} read from the prompt cache`}>
        {compact(tin)} in · {compact(tout)} out{cached ? ` · ${compact(cached)} cached` : ''}</Chip>
      <Chip icon={Coins} title="Cost at the vendor's list price">{costs.length ? usd(costs.reduce((a, c) => a + c, 0)) : usd(null)}</Chip>
      {hits > 0 && <span className={pill} style={{ color: T.danger, background: '#FEF2F2' }}
        title="Rules this prompt, its answer or a tool step broke; masked and raised as a finding">{hits} rule hit{hits > 1 ? 's' : ''}</span>}
      {errors > 0 && <span className={pill} style={{ color: '#9A3412', background: '#FFF1E7' }} title="A step failed: a tool error or a stopped answer">
        {errors > 1 ? `${errors} errors` : 'error'}</span>}
    </p>
  );
}

/** Under the answer: "Show logs · 23 steps · 2 failed" (failed in red, so a hidden failure still shows). */
function LogsPill({ open, steps, failed, onClick }: { open: boolean; steps: number; failed: number; onClick: () => void }) {
  return (
    <button type="button" onClick={onClick} aria-expanded={open} data-chat-logs-toggle
      className={`inline-flex w-fit items-center gap-1 rounded-full border px-2.5 py-[2px] text-[11.5px] font-semibold hover:bg-[#F1F4F6] ${focusRing}`}
      style={{ borderColor: failed ? alpha(T.danger, 0.35) : T.border, color: T.ink2, background: '#fff' }}>
      <ScrollText size={12} aria-hidden />
      {open ? 'Hide logs' : 'Show logs'}
      <span style={{ color: T.muted }}>· {steps} step{steps === 1 ? '' : 's'}</span>
      {failed > 0 && <span style={{ color: T.danger }}>· {failed} failed</span>}
      {open ? <ChevronUp size={12} aria-hidden /> : <ChevronDown size={12} aria-hidden />}
    </button>
  );
}

/** The tools of a block whose text is not readable here: names and counts only, in gray. */
function ToolsUsed({ turns, canRead }: { turns: ChatTurn[]; canRead: boolean }) {
  const n = new Map<string, number>();
  turns.forEach((t) => (t.tools_used ?? []).forEach((r) => n.set(r.name, (n.get(r.name) ?? 0) + r.count)));
  if (!n.size) return null;
  const list = Array.from(n).sort((x, y) => y[1] - x[1]).map(([k, c]) => `${friendlyTool(k)}${c > 1 ? ` ×${c}` : ''}`).join(', ');
  return (
    <p className="m-0 text-[12px]" style={{ color: T.muted }} data-chat="tools-used">
      Used {list}. <span style={{ color: T.faint }}>{canRead ? 'Only the tool names and counts were kept.' : 'What each tool was asked is shown to administrators only.'}</span>
    </p>
  );
}

function BlockView({ b, no, agents, shown, canRead, earlier }: {
  b: ChatBlock; no: number | null; agents: Record<string, SubAgent>; shown: Shown; canRead: boolean; earlier: boolean;
}) {
  const id = b.head ? `prompt-${b.head.idx}` : undefined;
  const hasText = b.prompt || b.items.length;
  const pageLogs = shown.logs || shown.expand;
  // this prompt's own choice, until the page-level one changes
  const [own, setOwn] = useState<boolean | null>(null);
  useEffect(() => setOwn(null), [pageLogs]);
  const logs = own ?? pageLogs;
  const counts = useMemo(() => logCounts(b.items), [b.items]);
  return (
    <section id={id} tabIndex={-1} className="flex scroll-mt-2 flex-col gap-2.5 border-t px-3 py-3 outline-none first:border-t-0 sm:px-4" style={{ borderColor: T.line }}
      data-chat-turn={b.head?.idx ?? b.turns[0]?.idx} data-chat-block aria-label={b.head ? `Prompt ${no ?? b.head.idx}` : 'Continued from an earlier prompt'}>
      <StatsLine b={b} no={no} />
      {!b.head && <p className="m-0 text-[12px]" style={{ color: T.faint }}>{earlier ? 'The prompt these lines follow is older: scroll down to load it.' : 'The AI began this without a prompt.'}</p>}
      {b.prompt && <PersonPrompt it={b.prompt} />}
      {b.head && !b.prompt && b.head.items.length === 0 && <p className="m-0 text-[12px]" style={{ color: T.faint }}>The prompt&apos;s text was not kept.</p>}
      {b.items.length > 0 && <Timeline items={b.items} agents={agents} showAll={shown.expand} anchors={b.anchors} logs={logs} />}
      {counts.steps > 0 && <LogsPill open={logs} steps={counts.steps} failed={counts.failed} onClick={() => setOwn(!logs)} />}
      {!hasText && <ToolsUsed turns={b.turns} canRead={canRead} />}
    </section>
  );
}

/** A desktop app that keeps its chats on the vendor's servers: why its chat has only times and titles. */
function vendorNote(app?: string | null): string | null {
  if (!app) return null;
  if (/chatgpt/i.test(app) && /desktop/i.test(app)) return "The ChatGPT desktop app keeps its messages on OpenAI's servers, not on this PC, so only the times and titles of its chats show here.";
  if (/claude desktop/i.test(app)) return "The Claude desktop app keeps its messages on Anthropic's servers, not on this PC, so only the times and titles (and its MCP tool calls) show here.";
  return null;
}

/** Deletes chat lines: gone from the view at once, back with a message if the server refuses (404 = already gone). */
function useDeleteItems(sid: string) {
  const qc = useQueryClient();
  const [error, setError] = useState<string | null>(null);
  const remove = useCallback((ids: number[]) => {
    const key = ['ai-obs', 'chat-feed', sid];
    const before = qc.getQueriesData<InfiniteData<ChatPage>>({ queryKey: key });
    void qc.cancelQueries({ queryKey: key });
    qc.setQueriesData<InfiniteData<ChatPage>>({ queryKey: key }, (old) => (old ? withoutItems(old, ids) : old));
    const gone = (e: unknown) => { if (isAxiosError(e) && e.response?.status === 404) return null; throw e; };
    Promise.all(ids.map((id) => deleteChatItem(sid, id).catch(gone)))
      .then(() => setError(null))
      .catch((e: unknown) => {
        before.forEach(([k, v]) => qc.setQueryData(k, v));
        setError(isAxiosError(e) && e.response?.status === 403 ? 'Only administrators can delete messages.' : errText(e, 'delete'));
      });
  }, [qc, sid]);
  return { remove, error };
}

/** Newest turn on top: a new list opens at the top; later turns put on top (after a jump) keep the place; older turns
 *  load by themselves when the end of the list scrolls into view. */
function useChatScroll(ready: boolean, feedKey: string, lastTo: number, top: boolean) {
  const box = useRef<HTMLDivElement>(null);
  const keep = useRef<{ h: number; top: number } | null>(null);
  const opened = useRef('');
  useLayoutEffect(() => {
    const el = box.current;
    if (!el || !ready) return;
    if (keep.current) { el.scrollTop = keep.current.top + el.scrollHeight - keep.current.h; keep.current = null; return; }
    if (opened.current === feedKey) return;
    opened.current = feedKey;
    if (top) el.scrollTop = 0;
  }, [ready, feedKey, lastTo, top]);
  const holdPlace = () => { if (box.current) keep.current = { h: box.current.scrollHeight, top: box.current.scrollTop }; };
  return { box, holdPlace };
}


const LOAD_NEAR_PX = 300;
const loadBtn = `${btn} mx-auto my-2 flex w-fit items-center gap-1 !px-3 !py-1 !text-[12px]`;

/** What the chat holds, for the page's back row: "245 prompts · newest first · personal data hidden". */
export type ChatInfo = { text: string };

/** The conversation as a chat: newest prompt on top, older ones loaded below as you scroll; `target` (a turn's number)
 *  is scrolled to once shown; `onJump` brings a turn that is not loaded (the page loads its part); `promptOf` gives the
 *  prompt number a turn belongs to; `onInfo` gets the count line. */
export function ChatView({ sid, f, shown, canSearch, target, onTargetShown, onJump, promptOf, prompts, onInfo, app }: {
  sid: string; f: ChatFilter; shown: Shown; canSearch: boolean; target: number | null; onTargetShown: () => void; onJump: (idx: number) => void;
  promptOf: (idx: number) => number | null; prompts: number; onInfo: (i: ChatInfo | null) => void;
  /** the session's program: what an empty chat means */
  app?: string | null;
}) {
  const q = useChatFeed(sid, f, canSearch);
  const bgq = useQuery({ queryKey: QK.background(sid), queryFn: () => getBackground(sid), retry: false });
  const { remove, error: delError } = useDeleteItems(sid);
  const [detail, setDetail] = useState<ChatDetail | null>(null);
  const ready = !!q.data && !q.isPlaceholderData;
  const w = q.data ? windowOf(q.data.pages) : null;
  const feedKey = JSON.stringify([sid, f.only, f.q, f.start]);
  const { box, holdPlace } = useChatScroll(ready, feedKey, w?.to ?? 0, target == null && f.start == null);
  const ctx = useMemo(() => ({ bg: bgIndex(bgq.data?.tasks), jump: onJump, promptOf }), [bgq.data, onJump, promptOf]);
  // older turns load by themselves when the end of the chat is scrolled near
  const nearEnd = (el: HTMLDivElement) => {
    if (q.hasPreviousPage && !q.isFetchingPreviousPage && el.scrollTop + el.clientHeight >= el.scrollHeight - LOAD_NEAR_PX) void q.fetchPreviousPage();
  };
  useEffect(() => {
    if (target == null || !ready) return;
    const el = document.getElementById(`prompt-${target}`);
    if (el) {
      el.scrollIntoView({ behavior: 'smooth', block: 'start' });
      const block = el.closest<HTMLElement>('[data-chat-block]') ?? el;
      block.focus({ preventScroll: true });
      block.animate?.([{ background: '#FFF7D6' }, { background: 'transparent' }], { duration: 1800 });
    }
    onTargetShown();
  }, [target, ready, onTargetShown]);

  const pii = !!w?.turns.some((t) => t.items.some((i) => i.pii_masked));
  const filtered = !!(f.only || (canSearch && f.q));
  const n = (x: number) => x.toLocaleString();
  const info = !w ? null : [filtered ? `${n(w.total)} of ${n(w.inSession)} turns match` : `${n(prompts)} prompt${prompts === 1 ? '' : 's'}`,
    'newest first', pii && 'personal data hidden'].filter(Boolean).join(' · ');
  useEffect(() => { onInfo(info ? { text: info } : null); }, [info, onInfo]);

  const blocks = w ? blocksOf(w.turns).reverse() : [];
  const note = !w ? null : !w.canRead ? 'Only administrators read the conversation text; the timings, counts and tools are shown.'
    : w.deleted ? 'The conversation text of this session was deleted; the timings and counts stay.'
      : w.turns.length && w.turns.every((t) => !t.items.length) ? (vendorNote(app) ?? 'Text capture is off for this organisation, so only the timings and counts were kept.') : null;
  const earlier = w ? Math.min(CHAT_PAGE, w.from - 1) : 0;

  return (
    <ChatContext.Provider value={ctx}>
      <div data-chat-view>
        {q.isLoading ? <Loading what="the conversation" /> : q.isError || !w ? <Failed message="Could not load the conversation." onRetry={() => q.refetch()} /> : (
          <div className={q.isPlaceholderData ? 'opacity-60 transition-opacity' : ''} aria-busy={q.isFetching}>
            {note && <p className="m-0 px-4 py-2 text-[12px]" style={{ color: T.muted }} data-chat-note>{note}</p>}
            {delError && <p role="alert" className="m-0 px-4 py-1.5 text-[12px] font-semibold" style={{ color: T.danger }}>{delError}</p>}
            {!w.turns.length ? (
              <Empty title={filtered ? 'No turns match these filters' : 'No turns in this chat'}>
                {filtered ? 'Clear the search or turn off a filter.' : undefined}
              </Empty>
            ) : (
              <div ref={box} onScroll={(e) => nearEnd(e.currentTarget)} className="max-h-[78vh] overflow-y-auto" data-chat-scroll>
                {q.hasNextPage && (
                  <button type="button" className={loadBtn} style={{ borderColor: T.border }} disabled={q.isFetchingNextPage}
                    onClick={() => { holdPlace(); void q.fetchNextPage(); }} data-chat-later>
                    <ChevronUp size={13} aria-hidden />{q.isFetchingNextPage ? 'Loading…' : 'Load newer turns'}
                  </button>
                )}
                <DeleteContext.Provider value={w.canRead ? remove : null}>
                  <DetailContext.Provider value={setDetail}>
                    <div className="w-full" data-chat-column>
                      {blocks.map((b) => (
                        <BlockView key={b.key} b={b} no={b.head ? b.head.prompt_no ?? promptOf(b.head.idx) : null} agents={w.agents}
                          shown={shown} canRead={w.canRead} earlier={w.from > 1} />
                      ))}
                    </div>
                  </DetailContext.Provider>
                </DeleteContext.Provider>
                {q.hasPreviousPage && (
                  <button type="button" className={loadBtn} style={{ borderColor: T.border }} disabled={q.isFetchingPreviousPage}
                    onClick={() => void q.fetchPreviousPage()} data-chat-earlier>
                    <ChevronDown size={13} aria-hidden />{q.isFetchingPreviousPage ? 'Loading older turns…' : `Load ${earlier} older turn${earlier === 1 ? '' : 's'}`}
                  </button>
                )}
              </div>
            )}
          </div>
        )}
        {detail && w && (
          <DeleteContext.Provider value={w.canRead ? remove : null}>
            <DetailContext.Provider value={setDetail}>
              <ChatDrawer detail={detail} sid={sid} agents={w.agents} canRead={w.canRead} onClose={() => setDetail(null)}
                onGoTo={(idx) => { setDetail(null); onJump(idx); }} />
            </DetailContext.Provider>
          </DeleteContext.Provider>
        )}
      </div>
    </ChatContext.Provider>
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
