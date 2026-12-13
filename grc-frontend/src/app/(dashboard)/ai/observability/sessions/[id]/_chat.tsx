'use client';

/** A session read off an AI program's own files, shown as a chat: the newest turn on top, older ones load as you scroll
 *  down. Each turn in the order it happened: the person's prompt; the AI's card with its usage (model, active time,
 *  first reply, tokens, cost, rule hits), then its thinking (closed), words and each tool call as one line (opens to
 *  input and output), messages no person typed as dividers and prompts sent while it worked at that point. A background
 *  task, another session's message or a sub-agent's step opens in a side window. Range, search and filters come from
 *  the page's toolbar and are applied on the server (GET /sessions/{id}/conversation, each page read audited). */
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { isAxiosError } from 'axios';
import { useQueryClient, type InfiniteData } from '@tanstack/react-query';
import { Bot, ChevronDown, ChevronUp } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import { CHAT_PAGE, deleteChatItem, errText, type ChatItem, type ChatPage, type ChatTurn, type SessionActivity, type SubAgent } from '../../_api';
import { OlderDays } from '../../_older';
import { hostOf, useSources } from '../../_reading';
import { Box, Empty, Failed, Loading, btn, compact, ms, shortWhen, usd } from '../../_ui';
import { DeleteContext, DetailContext, type ChatDetail } from './_detail_ctx';
import { ChatDrawer } from './_drawer';
import { countLine, useChatFeed, windowOf, withoutItems, type ChatFilter, type ChatRange } from './_feed';
import { Timeline, eventInfo } from './_timeline';
import { Coverage, type Shown, type Who } from './_toolbar';
import { friendlyTool } from './_tool_step';

export { chatFilterFromUrl, chatRange, type ChatFilter } from './_feed';

const pill = 'inline-flex items-center rounded-full px-1.5 py-[1px] text-[10.5px] font-semibold';

function UsageStrip({ t }: { t: ChatTurn }) {
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 border-b px-2.5 py-1 text-[11px] tabular-nums" style={{ borderColor: T.line, background: T.subtle, color: T.muted }}>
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

const isWork = (i: ChatItem) => i.role === 'reply' || i.role === 'thinking' || i.role === 'tool_input' || i.role === 'tool_output';
const isTool = (i: ChatItem) => i.role === 'tool_input' || i.role === 'tool_output';
/** No person began it: a background task's, another session's or the AI's own continuation. */
const isBackground = (t: ChatTurn) => t.by_person === false
  || (t.by_person == null && t.items.length > 0 && !t.items.some((i) => i.role === 'prompt'));

/** The tools of a turn whose text is not readable here: names and counts only. */
function ToolsUsed({ used, canRead }: { used: ChatTurn['tools_used']; canRead: boolean }) {
  return (
    <div className="border-t px-3 py-2" style={{ borderColor: T.line }} data-chat="tools-used">
      <div className="flex flex-wrap gap-1.5">
        {[...used].sort((x, y) => y.count - x.count).map((r) => (
          <span key={r.name} title={r.name} className="inline-flex items-center gap-1 rounded-full border px-2 py-[2px] text-[11.5px]" style={{ borderColor: T.border, background: T.subtle, color: T.ink2 }}>
            <span className="font-semibold">{friendlyTool(r.name)}</span>{r.count > 1 && <span className="tabular-nums" style={{ color: T.muted }}>×{r.count}</span>}
          </span>
        ))}
      </div>
      <p className="m-0 mt-1 text-[10.5px]" style={{ color: T.faint }}>
        {canRead ? 'Only the tool names and counts were kept.' : 'What each tool was asked is shown to administrators only.'}
      </p>
    </div>
  );
}

/** The AI's side of a turn: usage on top, then everything it did in order. */
function AiCard({ t, work, agents, showAll, canRead }: { t: ChatTurn; work: ChatItem[]; agents: Record<string, SubAgent>; showAll: boolean; canRead: boolean }) {
  const used = t.tools_used ?? [];
  return (
    <div className="flex gap-2" data-chat="reply">
      <span className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full" style={{ background: T.soft, color: T.base }} aria-hidden><Bot size={13} /></span>
      <div className="min-w-0 flex-1 overflow-hidden rounded-2xl rounded-tl-sm border bg-white" style={{ borderColor: T.border }}>
        <span className="sr-only">AI: </span>
        <UsageStrip t={t} />
        <div className="px-1.5 py-1.5">
          {work.length ? <Timeline items={work} agents={agents} showAll={showAll} />
            : <p className="m-0 px-1.5 text-[12px]" style={{ color: T.faint }}>{t.items.length ? 'No written answer was kept for this prompt.' : 'No text was kept for this prompt.'}</p>}
        </div>
        {!t.items.some(isTool) && used.length > 0 && <ToolsUsed used={used} canRead={canRead} />}
      </div>
    </div>
  );
}

/** "Background · Background task · Build finished" — what began a turn no person started. */
function backgroundLabel(t: ChatTurn): string {
  const first = t.items.find((i) => i.role === 'event');
  if (!first) return 'The AI continued on its own';
  const e = eventInfo(first.text);
  return e.from ? `${e.kind} · ${e.from}` : e.kind;
}

function TurnChat({ t, agents, showAll, canRead }: { t: ChatTurn; agents: Record<string, SubAgent>; showAll: boolean; canRead: boolean }) {
  const cut = t.items.findIndex(isWork);
  const lead = cut < 0 ? t.items : t.items.slice(0, cut);
  const work = cut < 0 ? [] : t.items.slice(cut);
  const background = isBackground(t);
  const when = shortWhen(t.started_at);
  return (
    <section id={`prompt-${t.idx}`} tabIndex={-1} className="flex scroll-mt-2 flex-col gap-1.5 border-t px-3 py-2 outline-none"
      style={background ? { borderTopColor: T.line, borderLeft: `3px solid ${T.border}`, background: '#FBFCFD' } : { borderColor: T.line }}
      data-chat-turn={t.idx} data-chat-background={background || undefined} aria-label={background ? `Background turn ${t.idx}` : `Prompt ${t.prompt_no ?? t.idx}`}>
      <p className="m-0 flex items-center justify-between gap-2 text-[11px]" style={{ color: T.muted }}>
        {background ? (
          <span className="flex min-w-0 items-center gap-1.5">
            <span className="shrink-0 rounded-full px-1.5 text-[10.5px] font-semibold" style={{ background: T.track, color: T.ink2 }}>Background</span>
            <span className="truncate">{backgroundLabel(t)}</span>
          </span>
        ) : <span className="font-semibold" style={{ color: T.ink2 }}>Prompt {t.prompt_no ?? t.idx}</span>}
        <span className="shrink-0 tabular-nums">{when}</span>
      </p>
      {lead.length > 0 && <Timeline items={lead} agents={agents} showAll={showAll} />}
      <AiCard t={t} work={work} agents={agents} showAll={showAll} canRead={canRead} />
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

const LOAD_NEAR_PX = 300;
const loadBtn = `${btn} mx-auto my-2 flex w-fit items-center gap-1 !px-3 !py-1 !text-[12px]`;
const inView = (t: ChatTurn, who: Who) => (who === 'person' ? !isBackground(t) : who === 'background' ? isBackground(t) : true);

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

/** The conversation as a chat: newest turn on top, older ones loaded below as you scroll; `target`
 *  (a turn's number) is scrolled to once shown; `onJump` brings a turn that is not loaded (the page loads its part). */
export function ChatView({ sid, f, shown, canSearch, target, onTargetShown, onJump, sourceId, app }: {
  sid: string; f: ChatFilter; shown: Shown; canSearch: boolean; target: number | null; onTargetShown: () => void; onJump: (idx: number) => void;
  /** the session's program: its reading of older days, and what an empty chat means */
  sourceId?: number | null; app?: string | null;
}) {
  const q = useChatFeed(sid, f, canSearch);
  const { remove, error: delError } = useDeleteItems(sid);
  const source = useSources().data?.sources.find((s) => s.id === sourceId);
  const [detail, setDetail] = useState<ChatDetail | null>(null);
  const ready = !!q.data && !q.isPlaceholderData;
  const w = q.data ? windowOf(q.data.pages) : null;
  const feedKey = JSON.stringify([sid, f.since, f.until, f.only, f.q, f.start]);
  const { box, holdPlace } = useChatScroll(ready, feedKey, w?.to ?? 0, target == null && f.start == null);
  // older turns load by themselves when the end of the chat is scrolled near
  const nearEnd = (el: HTMLDivElement) => {
    if (q.hasPreviousPage && !q.isFetchingPreviousPage && el.scrollTop + el.clientHeight >= el.scrollHeight - LOAD_NEAR_PX) void q.fetchPreviousPage();
  };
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

  const shownTurns = w ? w.turns.filter((t) => inView(t, shown.who) || t.idx === target).reverse() : [];
  const filtered = !!(f.since || f.until || f.only || (canSearch && f.q));
  const note = !w ? null : !w.canRead ? 'Only administrators read the conversation text; the timings, counts and tools are shown.'
    : w.deleted ? 'The conversation text of this session was deleted; the timings and counts stay.'
      : w.turns.length && w.turns.every((t) => !t.items.length) ? (vendorNote(app) ?? 'Text capture is off for this organisation, so only the timings and counts were kept.') : null;
  const earlier = w ? Math.min(CHAT_PAGE, w.from - 1) : 0;

  return (
    <div data-chat-view>
      {q.isLoading ? <Loading what="the conversation" /> : q.isError || !w ? <Failed message="Could not load the conversation." onRetry={() => q.refetch()} /> : (
        <div className={q.isPlaceholderData ? 'opacity-60 transition-opacity' : ''} aria-busy={q.isFetching}>
          <p className="m-0 px-3 py-1.5 text-[12px] tabular-nums" style={{ color: T.ink2 }} aria-live="polite" data-chat-count>{countLine(f, w)}{w.turns.some((t) => t.items.some((i) => i.pii_masked)) ? ' · personal data in this chat is hidden' : ''}</p>
          {note && <p className="m-0 px-3 pb-1.5 text-[12px]" style={{ color: T.muted }} data-chat-note>{note}</p>}
          {source && (
            <div className="flex flex-col gap-1 px-3 pb-1.5">
              <Coverage source={source} />
              <OlderDays since={f.since} sourceId={source.id} targets={[{ app: source.label, host: hostOf(source), hostId: source.host_asset_id, sync: source.sync }]} />
            </div>
          )}
          {delError && <p role="alert" className="m-0 px-3 pb-1.5 text-[12px] font-semibold" style={{ color: T.danger }}>{delError}</p>}
          {!w.turns.length ? (
            <Empty title={filtered ? 'No turns match these filters' : 'No turns in this chat'}>
              {filtered ? 'Pick Whole chat, clear the search or turn off a filter.' : undefined}
            </Empty>
          ) : (
            <div ref={box} onScroll={(e) => nearEnd(e.currentTarget)} className="max-h-[78vh] overflow-y-auto border-t" style={{ borderColor: T.line }} data-chat-scroll>
              {q.hasNextPage && (
                <button type="button" className={loadBtn} style={{ borderColor: T.border }} disabled={q.isFetchingNextPage}
                  onClick={() => { holdPlace(); void q.fetchNextPage(); }} data-chat-later>
                  <ChevronUp size={13} aria-hidden />{q.isFetchingNextPage ? 'Loading…' : 'Load newer turns'}
                </button>
              )}
              {!shownTurns.length ? (
                <Empty title={shown.who === 'background' ? 'No background turns loaded' : 'No turns a person began are loaded'}>
                  Pick Everyone under Filter, or scroll down for older turns.
                </Empty>
              ) : (
                <DeleteContext.Provider value={w.canRead ? remove : null}>
                  <DetailContext.Provider value={setDetail}>
                    <div className="w-full max-w-[1180px]" data-chat-column>
                      {shownTurns.map((t) => <TurnChat key={t.id} t={t} agents={w.agents} showAll={shown.expand} canRead={w.canRead} />)}
                    </div>
                  </DetailContext.Provider>
                </DeleteContext.Provider>
              )}
              {q.hasPreviousPage && (
                <div>
                  <button type="button" className={loadBtn} style={{ borderColor: T.border }} disabled={q.isFetchingPreviousPage}
                    onClick={() => void q.fetchPreviousPage()} data-chat-earlier>
                    <ChevronDown size={13} aria-hidden />{q.isFetchingPreviousPage ? 'Loading older turns…' : `Load ${earlier} older turn${earlier === 1 ? '' : 's'}`}
                  </button>
                </div>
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
