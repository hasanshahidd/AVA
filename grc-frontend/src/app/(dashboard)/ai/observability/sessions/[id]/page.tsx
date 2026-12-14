'use client';

/** One session (plan §8.27): a compact header (app, title, PC, user, model, when, five key numbers), the rule hits
 *  grouped per rule (each prompt number jumps to it in the chat), then three views: the conversation (local sessions),
 *  each turn's steps (agent > model calls and tools), and the tools, costly / slow turns and files it touched.
 *  Administrators read the captured (masked) text, every read audited, and delete it. */
import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react';
import Link from 'next/link';
import { useParams, useRouter, useSearchParams } from 'next/navigation';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowLeft, ChevronDown, ChevronLeft, ChevronRight, ListChecks, X } from 'lucide-react';
import { T, focusRing, utc } from '@/lib/interactive/tokens';
import { ConfirmHost, alertDialog, confirmDialog } from '../../../../helpdesk/_confirm';
import {
  CHAT_PAGE, QK, deleteSession, errText, getContent, getSession, reviewTurn, type SessionDetail, type Step, type Turn,
} from '../../_api';
import {
  Box, DENSE, Empty, Failed, ItemLinks, KIND_COLOR, KIND_LABEL, Loading, Segmented, SourceMark, StatusDot, TD, TH, btn,
  compact, dayTime, ms, pct, shortWhen, usd, when,
} from '../../_ui';
import { SessionActions } from '../../_session_actions';
import { ActivityBox, ChatView, type ChatFilter, type ChatInfo } from './_chat';
import { SessionCards } from './_cards';
import { SessionToolbar, type Shown, type View } from './_toolbar';

const VIEWS_LOCAL = [{ value: 'chat', label: 'Chat' }, { value: 'steps', label: 'Steps' }, { value: 'tools', label: 'Tools and files' }] as const;
const VIEWS_OTHER = [{ value: 'steps', label: 'Steps' }, { value: 'tools', label: 'Tools and files' }] as const;
const LOGS_KEY = 'ai-obs-chat-show-logs';
const READ_BY = { agent: 'CAIVA agent', agentless: 'Agentless scan' } as const;
const READS = { agent: "CAIVA's agent reads it every 5 minutes", agentless: "CAIVA's agentless scan reads it at each scan and rescan" } as const;
const LIVE_MS = 10 * 60_000;
const STEPS_PAGE = 20;

/** Steps as a tree: children under their parent span, in time order. */
function tree(steps: Step[]): { s: Step; depth: number }[] {
  const ids = new Set(steps.map((s) => s.span_id));
  const kids = new Map<string | null, Step[]>();
  for (const s of steps) {
    const p = s.parent_span_id && ids.has(s.parent_span_id) ? s.parent_span_id : null;
    kids.set(p, [...(kids.get(p) ?? []), s]);
  }
  const out: { s: Step; depth: number }[] = [];
  const walk = (p: string | null, depth: number) => {
    for (const s of kids.get(p) ?? []) { out.push({ s, depth }); walk(s.span_id, depth + 1); }
  };
  walk(null, 0);
  return out;
}

const RIBBON = [{ value: 'duration', label: 'Duration' }, { value: 'cost', label: 'Cost' }, { value: 'tokens', label: 'Tokens' }] as const;
type RibbonMetric = (typeof RIBBON)[number]['value'];
const ribbonValue = (r: SessionDetail['ribbon'][number], m: RibbonMetric) => (m === 'duration' ? r.duration_ms : m === 'cost' ? r.cost_usd ?? 0 : r.tokens);

function Ribbon({ d, metric, onPick }: { d: SessionDetail; metric: RibbonMetric; onPick: (idx: number) => void }) {
  const max = Math.max(0, ...d.ribbon.map((r) => ribbonValue(r, metric))) || 1;
  return (
    <div className="flex h-12 items-end gap-0.5 overflow-x-auto px-4 py-2" role="list" aria-label={`Turns by ${metric}`} data-obs-ribbon={metric}>
      {d.ribbon.map((r) => (
        <button key={String(r.turn_id)} type="button" role="listitem" onClick={() => onPick(r.idx)}
          title={`Turn ${r.idx}: ${ms(r.duration_ms)}, ${compact(r.tokens)} tokens, ${usd(r.cost_usd)}${r.status === 'error' ? ', failed' : ''}`}
          className={`w-2.5 shrink-0 rounded-sm ${focusRing}`}
          style={{ height: `${Math.max(12, (ribbonValue(r, metric) / max) * 100)}%`, background: r.status === 'error' ? T.danger : T.base, opacity: 0.85 }} />
      ))}
    </div>
  );
}

function StepRow({ s, depth, total }: { s: Step; depth: number; total: number }) {
  const left = total ? (s.offset_ms / total) * 100 : 0;
  const width = total ? Math.max(0.8, (s.duration_ms / total) * 100) : 100;
  return (
    <tr className="border-t" style={{ borderColor: T.line }} data-step={s.kind}>
      <td className={`${TD} min-w-[260px]`}>
        <span className="flex items-center gap-1.5" style={{ paddingLeft: depth * 16 }}>
          <span className="h-2 w-2 shrink-0 rounded-sm" style={{ background: KIND_COLOR[s.kind] }} aria-hidden />
          <span className="text-[10.5px] font-semibold uppercase" style={{ color: T.muted }}>{KIND_LABEL[s.kind]}</span>
          <span className="truncate font-semibold" title={s.name}>{s.tool_name ?? s.model ?? s.agent_name ?? s.name}</span>
          {s.status === 'error' && <span className="text-[11px] font-semibold" style={{ color: T.danger }}>{s.error_type ?? 'failed'}</span>}
        </span>
      </td>
      <td className={`${TD} w-[34%] min-w-[160px]`}>
        <div className="relative h-2.5 rounded" style={{ background: T.track }} aria-hidden>
          <div className="absolute top-0 h-full rounded" style={{ left: `${left}%`, width: `${Math.min(width, 100 - left)}%`, background: KIND_COLOR[s.kind] }} />
        </div>
      </td>
      <td className={`${TD} text-right tabular-nums`}>{ms(s.duration_ms)}</td>
      <td className={`${TD} text-right tabular-nums`}>{s.tokens_in != null || s.tokens_out != null ? `${compact(s.tokens_in ?? 0)} / ${compact(s.tokens_out ?? 0)}` : '—'}</td>
      <td className={`${TD} text-right tabular-nums`} title={s.cost_source === 'priced' ? 'Priced from the model price list' : s.cost_source === 'sent' ? 'Sent by the tool' : undefined}>{usd(s.cost_usd)}</td>
    </tr>
  );
}

const ROLE = { prompt: 'Prompt', reply: 'Reply', tool_input: 'Tool input', tool_output: 'Tool output' } as const;

function Content({ turn }: { turn: Turn }) {
  const q = useQuery({ queryKey: QK.content(turn.id), queryFn: () => getContent(turn.id) });
  if (q.isLoading) return <Loading what="the captured text" />;
  if (q.isError || !q.data) return <Failed message="Could not load the captured text." />;
  const c = q.data;
  if (c.status !== 'available') {
    const msg = { restricted: 'Only administrators read captured text.', not_captured: 'Text capture is off, so no prompt or reply text was kept for this turn.',
      deleted: `The captured text was deleted${c.deleted_by ? ` by ${c.deleted_by}` : ''}${c.deleted_at ? ` on ${when(c.deleted_at)}` : ''}.` }[c.status];
    return <p className="px-4 py-2 text-[12px]" style={{ color: T.muted }}>{msg}</p>;
  }
  return (
    <div className="flex flex-col gap-2 px-4 py-2">
      {c.items.map((p, i) => (
        <div key={i} className="rounded-lg border px-3 py-2" style={{ borderColor: T.border, background: p.role === 'reply' ? T.soft : '#fff' }}>
          <p className="mb-1 text-[10.5px] font-semibold uppercase tracking-[.04em]" style={{ color: T.muted }}>
            {ROLE[p.role]}{p.secrets_masked ? ` · ${p.secrets_masked} secret(s) masked` : ''}{p.pii_masked ? ' · personal data masked' : ''}{p.truncated ? ' · cut at 64 KB' : ''}
          </p>
          <pre className="max-h-[320px] overflow-auto whitespace-pre-wrap break-words text-[12px]" style={{ color: T.text }}>{p.text}</pre>
        </div>
      ))}
    </div>
  );
}

function TurnBlock({ t, open, toggle, canEdit, sessionId }: { t: Turn; open: boolean; toggle: () => void; canEdit: boolean; sessionId: string }) {
  const qc = useQueryClient();
  const [text, setText] = useState(false);
  const rows = useMemo(() => tree(t.steps ?? []), [t.steps]);
  const total = Math.max(t.duration_ms, ...(t.steps ?? []).map((s) => s.offset_ms + s.duration_ms));
  const queue = useMutation({
    mutationFn: () => reviewTurn(Number(t.id), { action: t.review_status ? 'clear' : 'queue' }),
    onSuccess: () => qc.invalidateQueries({ queryKey: QK.session(sessionId) }),
    onError: (e) => alertDialog(errText(e)),
  });
  const telemetry = typeof t.id === 'number';
  return (
    <section id={`turn-${t.idx}`} className="border-t" style={{ borderColor: T.border }} data-turn={t.idx}>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 px-4 py-2">
        <button type="button" onClick={toggle} aria-expanded={open} className={`flex items-center gap-1 text-[13px] font-bold ${focusRing}`} style={{ color: T.text }}>
          {open ? <ChevronDown size={14} aria-hidden /> : <ChevronRight size={14} aria-hidden />} Turn {t.idx}
        </button>
        <span className="text-[12px]" style={{ color: T.muted }}>{when(t.started_at)}</span>
        <StatusDot status={t.status} />
        <span className="text-[12px] tabular-nums" style={{ color: T.ink2 }}>{ms(t.duration_ms)} · {t.spans} steps · {t.tool_calls} tools · {compact((t.tokens_in ?? 0) + (t.tokens_out ?? 0))} tokens · {usd(t.cost_usd)}</span>
        {t.prompt_length != null && <span className="text-[12px] tabular-nums" style={{ color: T.muted }} title="Length of the user's prompt (sent even when its text is not)">prompt {t.prompt_length.toLocaleString()} chars</span>}
        {t.model && <span className="text-[12px] font-semibold" style={{ color: T.ink2 }}>{t.model}</span>}
        {t.rule_hits > 0 && <span className="text-[11.5px] font-semibold" style={{ color: '#9A3412' }}>{t.rule_hits} rule hit{t.rule_hits > 1 ? 's' : ''}</span>}
        {t.evaluation && <span className="text-[11.5px] font-semibold" style={{ color: t.evaluation.passed === false ? T.danger : T.success }}>
          Evaluation {t.evaluation.passed === false ? 'failed' : t.evaluation.passed ? 'passed' : 'incomplete'}</span>}
        {t.review?.label && <span className="text-[11.5px]" style={{ color: T.muted }}>Reviewed: {t.review.label}</span>}
        <span className="ml-auto flex gap-2">
          {telemetry && t.has_content && <button type="button" className={btn} style={{ borderColor: T.border }} onClick={() => setText((v) => !v)}>{text ? 'Hide text' : 'Show text'}</button>}
          {telemetry && canEdit && <button type="button" className={btn} style={{ borderColor: T.border }} disabled={queue.isPending} onClick={() => queue.mutate()}>
            <ListChecks size={13} className="mr-1 inline" aria-hidden />{t.review_status === 'queued' ? 'Remove from review' : t.review_status ? 'Clear review' : 'Send to review'}</button>}
          {!telemetry && t.gateway_request_id && <Link href={`/ai/gateway?tab=requests&req=${t.gateway_request_id}`} className={btn} style={{ borderColor: T.border, color: T.base }}>Open in the gateway log</Link>}
        </span>
      </div>
      {text && <Content turn={t} />}
      {open && (rows.length ? (
        <table className={`w-full ${DENSE}`}>
          <thead><tr><th className={TH}>Step</th><th className={TH}>Timeline</th><th className={`${TH} text-right`}>Duration</th><th className={`${TH} text-right`}>Tokens in / out</th><th className={`${TH} text-right`}>Cost</th></tr></thead>
          <tbody>{rows.map(({ s, depth }) => <StepRow key={s.span_id} s={s} depth={depth} total={total} />)}</tbody>
        </table>
      ) : <p className="px-4 pb-2 text-[12px]" style={{ color: T.muted }}>No steps were sent for this turn.</p>)}
    </section>
  );
}

/** Turns as a small table: prompt number and one value; a click opens the turn. */
function TurnList({ title, sub, col, rows, value, onPick, empty }: {
  title: string; sub: string; col: string; rows: Turn[]; value: (t: Turn) => string; onPick: (idx: number) => void; empty: string;
}) {
  return (
    <Box title={title} sub={sub}>
      {rows.length ? (
        <table className={`w-full table-fixed ${DENSE}`}>
          <colgroup><col /><col style={{ width: 120 }} /></colgroup>
          <thead><tr><th scope="col" className={TH}>Prompt</th><th scope="col" className={`${TH} text-right`}>{col}</th></tr></thead>
          <tbody>{rows.map((t) => (
            <tr key={String(t.id)} className="border-t" style={{ borderColor: T.line }}>
              <td className={TD}><button type="button" onClick={() => onPick(t.idx)} className={`font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>Prompt {t.idx}</button>
                <span className="ml-2 text-[11.5px]" style={{ color: T.muted }}>{shortWhen(t.started_at)}</span></td>
              <td className={`${TD} text-right tabular-nums`}>{value(t)}</td>
            </tr>))}</tbody>
        </table>
      ) : <Empty title={empty} />}
    </Box>
  );
}

function ToolsView({ d, onPick }: { d: SessionDetail; onPick: (idx: number) => void }) {
  return (
    <div className="flex flex-col gap-3">
      <Box title="Tool hotspots" sub="The tools the AI used most, with their total time and failures">
        {d.hotspots.tools.length ? (
          <table className={`w-full table-fixed ${DENSE}`} data-obs-tools>
            <colgroup><col /><col style={{ width: 110 }} /><col style={{ width: 130 }} /><col style={{ width: 110 }} /></colgroup>
            <thead><tr><th scope="col" className={TH}>Tool</th><th scope="col" className={`${TH} text-right`}>Calls</th>
              <th scope="col" className={`${TH} text-right`} title="All calls of the tool added up">Total time</th><th scope="col" className={`${TH} text-right`}>Errors</th></tr></thead>
            <tbody>{d.hotspots.tools.map((r) => (
              <tr key={r.tool} className="border-t" style={{ borderColor: T.line }}>
                <td className={`${TD} font-semibold [overflow-wrap:anywhere]`}>{r.tool}</td>
                <td className={`${TD} text-right tabular-nums`}>{r.calls.toLocaleString()}</td>
                <td className={`${TD} text-right tabular-nums`}>{ms(r.total_ms)}</td>
                <td className={`${TD} text-right tabular-nums`} style={{ color: r.errors ? T.danger : T.faint }}>{r.errors || '—'}</td>
              </tr>))}</tbody>
          </table>
        ) : <Empty title="No tool calls" />}
      </Box>
      <div className="grid gap-3 lg:grid-cols-2">
        <TurnList title="Cost hotspots" sub="The most expensive prompts" col="Cost" rows={d.hotspots.cost} value={(t) => usd(t.cost_usd)} onPick={onPick} empty="No priced prompts" />
        <TurnList title="Slowest prompts" sub="By active time" col="Active time" rows={d.hotspots.slowest} value={(t) => ms(t.duration_ms)} onPick={onPick} empty="No prompts" />
      </div>
      {d.session.origin && <ActivityBox a={d.session.activity} />}
    </div>
  );
}

function StepsView({ d, sid, page, setPage, open, setOpen, onPick }: {
  d: SessionDetail; sid: string; page: number; setPage: (p: number) => void; open: Record<number, boolean>;
  setOpen: (f: (o: Record<number, boolean>) => Record<number, boolean>) => void; onPick: (idx: number) => void;
}) {
  const [ribbon, setRibbon] = useState<RibbonMetric>('duration');
  const pages = Math.ceil(d.turns.length / STEPS_PAGE);
  const rows = d.turns.slice(page * STEPS_PAGE, (page + 1) * STEPS_PAGE);
  const few = d.turns.length <= 3;
  const pager = pages > 1 && (
    <span className="flex items-center gap-1.5 text-[12px] tabular-nums" style={{ color: T.muted }}>
      Turns {page * STEPS_PAGE + 1}–{page * STEPS_PAGE + rows.length} of {d.turns.length}
      <button type="button" className={`${btn} !px-2 !py-1`} style={{ borderColor: T.border }} disabled={page === 0} onClick={() => setPage(page - 1)} aria-label="Earlier turns"><ChevronLeft size={13} aria-hidden /></button>
      <button type="button" className={`${btn} !px-2 !py-1`} style={{ borderColor: T.border }} disabled={page >= pages - 1} onClick={() => setPage(page + 1)} aria-label="Later turns"><ChevronRight size={13} aria-hidden /></button>
    </span>
  );
  return (
    <div className="flex flex-col gap-3">
      <Box title="Turns" sub={`Each bar is a turn, its height the ${RIBBON.find((o) => o.value === ribbon)?.label.toLowerCase()}; red = failed. Click to open it.`}
        right={<Segmented label="Bar height" value={ribbon} options={RIBBON} onChange={setRibbon} />}>
        <Ribbon d={d} metric={ribbon} onPick={onPick} />
      </Box>
      <Box title="Steps" sub="Each turn with its steps: the agent, its model calls and its tools" right={pager || undefined}>
        {rows.length ? rows.map((t) => (
          <TurnBlock key={String(t.id)} t={t} sessionId={sid} canEdit={d.can_read_content} open={open[t.idx] ?? few}
            toggle={() => setOpen((o) => ({ ...o, [t.idx]: !(o[t.idx] ?? few) }))} />
        )) : <Empty title="No turns left in this session" />}
      </Box>
    </div>
  );
}

/** The model most of the session's turns used. */
const mainModel = (d: SessionDetail) => {
  const n = new Map<string, number>();
  d.turns.forEach((t) => { if (t.model) n.set(t.model, (n.get(t.model) ?? 0) + 1); });
  return Array.from(n).sort((a, b) => b[1] - a[1])[0]?.[0] ?? d.source?.models[0] ?? null;
};

/** Where the session ran, readably: a Claude worktree folder (…/<repo>/.claude/worktrees/<name>) is "<repo> · worktree",
 *  its automatic claude/<name> branch left out; any other folder is its last part, with its branch. */
function projectWords(project?: string | null, branch?: string | null): string | null {
  const parts = (project ?? '').replace(/[\\/]+$/, '').split(/[\\/]/).filter(Boolean);
  const wt = parts.lastIndexOf('worktrees');
  const name = wt >= 0 && parts[wt - 1] === '.claude' ? parts[wt + 1] : undefined;
  const auto = !!branch && (branch === `claude/${name ?? parts[parts.length - 1]}`);
  // only the worktree's own name sent (no path): the repo is not known, so say it is a worktree
  const folder = name ? `${parts[wt - 2] ?? 'project'} · worktree` : auto ? `${parts[parts.length - 1]} · worktree` : parts[parts.length - 1];
  if (!folder) return branch ? `branch ${branch}` : null;
  return branch && !auto ? `${folder} on ${branch}` : folder;
}

/** The session at a glance: app and title, where and who, model, when (in words), then five key numbers. */
function Header({ d, sid }: { d: SessionDetail; sid: string }) {
  const router = useRouter();
  const qc = useQueryClient();
  const s = d.session;
  const del = useMutation({
    mutationFn: (level: 'content' | 'session') => deleteSession(sid, level),
    onSuccess: (_r, level) => { qc.invalidateQueries({ queryKey: ['ai-obs'] }); if (level === 'session') router.push('/ai/observability?tab=sessions'); },
    onError: (e) => alertDialog(errText(e, 'delete')),
  });
  const ask = async (level: 'content' | 'session') => {
    const msg = level === 'content'
      ? 'Delete the captured prompt, reply and tool text of this session? Its counts, tokens and cost stay. This cannot be undone.'
      : 'Delete this whole session with its turns and steps? Rule hits stay as evidence. This cannot be undone.';
    if (await confirmDialog({ message: msg, danger: true, confirmLabel: 'Delete' })) del.mutate(level);
  };
  const last = utc(s.last_activity);
  const live = !!last && Date.now() - last.getTime() < LIVE_MS;
  const app = s.source ?? 'The AI program';
  const user = s.host_user ?? s.user;
  const model = mainModel(d);
  const where = projectWords(s.project, s.git_branch);
  const readBy = s.origin ? [`Read by the ${READ_BY[s.origin]} (${READS[s.origin]})`, s.file_path && `from ${s.file_path}`,
    d.source?.last_seen && `last read ${when(d.source.last_seen)}`].filter(Boolean).join(', ') : undefined;
  return (
    <section className="flex flex-col gap-2 rounded-xl border bg-white px-4 py-2.5" style={{ borderColor: T.border }} data-obs-session-head>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="flex min-w-0 flex-1 items-center gap-2.5">
          <SourceMark catalogueKey={d.source?.catalogue_key} name={s.source ?? 'AI'} size={28} />
          <div className="min-w-0">
            <h1 className="m-0 flex min-w-0 items-center gap-2 font-bold leading-tight" style={{ color: T.text, fontSize: 16 }}>
              <span className="truncate" title={s.title ?? undefined}>{s.title || s.source || 'Session'}</span>
              {live && <span className="inline-flex shrink-0 items-center gap-1 rounded-full px-2 py-[1px] text-[11px] font-semibold" style={{ background: '#ECFDF5', color: T.success }}
                title="Active in the last 10 minutes"><span className="h-1.5 w-1.5 rounded-full" style={{ background: T.success }} aria-hidden />Live</span>}
            </h1>
            <p className="m-0 mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[12px]" style={{ color: T.muted }} data-obs-session-meta>
              <span className="font-semibold" style={{ color: T.ink2 }}>{s.source ?? 'AI'}{s.app_version ? ` ${s.app_version}` : ''}</span>
              <ItemLinks aiItemRef={s.ai_item_ref} hostId={s.host_asset_id} hostName={d.source?.host_asset_name ?? s.host_name} />
              {user && <span title={s.host_user ? 'The account on the PC whose files hold this session' : 'Salted hash of the user'}>· {user}</span>}
              {model && <span className="font-mono text-[11.5px]">· {model}</span>}
              {where && <span title={[s.project, s.git_branch].filter(Boolean).join(' on ')}>· {where}</span>}
              <span className="tabular-nums">· started {dayTime(s.started_at)}, last active {dayTime(s.last_activity)}</span>
              {s.origin ? <span title={readBy}>· read by the {READ_BY[s.origin]}</span>
                : <span>· sent {s.kind === 'gateway' ? 'through the CAIVA AI gateway' : 'over OpenTelemetry'}</span>}
            </p>
          </div>
        </div>
        {d.can_read_content && s.kind === 'telemetry' && (
          <div className="flex flex-wrap items-center gap-1.5">
            <SessionActions d={d} sid={sid} />
            <button type="button" className={btn} style={{ borderColor: T.border }} disabled={del.isPending || s.content_deleted} onClick={() => ask('content')}>Delete captured text</button>
            <button type="button" className={btn} style={{ borderColor: '#FECACA', color: T.danger }} disabled={del.isPending} onClick={() => ask('session')}>Delete session</button>
          </div>
        )}
      </div>
    </section>
  );
}

/** The session with only the turns the toolbar's filter keeps (the Steps view). */
const filtered = (d: SessionDetail, f: ChatFilter): SessionDetail =>
  ({ ...d, turns: d.turns.filter((t) => (f.only === 'errors' ? t.status === 'error' : f.only === 'rule_hits' ? t.rule_hits > 0 : true)) });

/** Each turn's prompt number: a machine-begun turn belongs to the person's prompt before it. */
function promptNumbers(turns: Turn[]): Map<number, number> {
  const out = new Map<number, number>();
  let n = 0;
  [...turns].sort((a, b) => a.idx - b.idx).forEach((t) => { if (t.by_person !== false) n += 1; if (n) out.set(t.idx, n); });
  return out;
}

/** The first turn to load so that turn `idx` (1-based, whole session) is in view: the start of its page of 20. */
const chatStart = (idx: number) => Math.floor((idx - 1) / CHAT_PAGE) * CHAT_PAGE;

export default function SessionPage() {
  const { id } = useParams<{ id: string }>();
  const sid = decodeURIComponent(id);
  const search = useSearchParams();
  const q = useQuery({ queryKey: QK.session(sid), queryFn: () => getSession(sid) });
  const d = q.data;
  const local = !!d?.session.origin;
  const [view, setView] = useState<View | null>(null);
  const [shown, setShownState] = useState<Shown>({ expand: false, logs: false });
  // "Show all logs" is remembered on this browser (read after mount: the server render has no localStorage)
  useEffect(() => { if (window.localStorage.getItem(LOGS_KEY) === '1') setShownState((s) => ({ ...s, logs: true })); }, []);
  const setShown = useCallback((s: Shown) => { setShownState(s); window.localStorage.setItem(LOGS_KEY, s.logs ? '1' : '0'); }, []);
  const [info, setInfo] = useState<ChatInfo | null>(null);
  const [infoClosed, setInfoClosed] = useState(false);
  const shownView: View = view ?? (local ? 'chat' : 'steps');
  // ?turn=N opens the chat at that turn; else the whole chat, newest first
  const turnParam = Number(search.get('turn')) || null;
  const [chat, setChat] = useState<ChatFilter>(() => (turnParam ? { start: chatStart(turnParam) } : {}));
  const numbers = useMemo(() => promptNumbers(d?.turns ?? []), [d?.turns]);
  const promptOf = useCallback((idx: number) => numbers.get(idx) ?? null, [numbers]);
  const [target, setTarget] = useState<number | null>(turnParam);
  const [stepsPage, setStepsPage] = useState(0);
  const [open, setOpen] = useState<Record<number, boolean>>({});
  const [stepTarget, setStepTarget] = useState<number | null>(null);
  const clearTarget = useCallback(() => setTarget(null), []);

  // a turn opened from the ribbon or a hotspot: its page of the Steps view, then scroll to it once shown
  const pickStep = (idx: number) => {
    const at = d ? d.turns.findIndex((t) => t.idx === idx) : -1;
    setView('steps');
    if (at >= 0) setStepsPage(Math.floor(at / STEPS_PAGE));
    setOpen((o) => ({ ...o, [idx]: true }));
    setStepTarget(idx);
  };
  useEffect(() => {
    if (stepTarget == null) return;
    document.getElementById(`turn-${stepTarget}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    setStepTarget(null);
  }, [stepTarget, stepsPage, shownView]);
  // a turn's number: scrolled to if the chat has it loaded, else the whole chat loaded from the part that holds it
  const jump = (idx: number) => {
    if (!local) { pickStep(idx); return; }
    setView('chat');
    if (!document.getElementById(`prompt-${idx}`)) setChat({ start: chatStart(idx) });
    setTarget(idx);
    document.querySelector('[data-obs-views]')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  };
  const allHits = () => { setView(local ? 'chat' : 'steps'); setChat({ only: 'rule_hits' }); document.querySelector('[data-obs-views]')?.scrollIntoView({ behavior: 'smooth', block: 'start' }); };

  const hits = (d?.rule_hit_groups ?? []).reduce((n, g) => n + g.count, 0) || (d?.rule_hits.length ?? 0);
  return (
    <div className="flex min-h-0 w-full max-w-[1240px] flex-col gap-3 overflow-y-auto pr-1" data-obs-session={sid}>
      <div className="flex min-h-[24px] flex-wrap items-center justify-between gap-2" data-obs-back-row>
        <Link href="/ai/observability?tab=sessions" className={`inline-flex w-fit items-center gap-1 text-[12.5px] font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>
          <ArrowLeft size={14} aria-hidden /> Sessions
        </Link>
        {info && !infoClosed && shownView === 'chat' && (
          <span className="inline-flex items-center gap-1 rounded-full py-[2px] pl-2.5 pr-1 text-[11.5px] font-semibold tabular-nums" style={{ background: '#FDECEC', color: '#991B1B' }}
            aria-live="polite" data-chat-count>
            {info.text}
            <button type="button" onClick={() => setInfoClosed(true)} aria-label="Hide this note"
              className={`flex h-4 w-4 items-center justify-center rounded-full hover:bg-[#FBD5D5] ${focusRing}`}><X size={11} aria-hidden /></button>
          </span>
        )}
      </div>
      {q.isLoading ? <Loading what="the session" /> : q.isError || !d ? <Failed message="Could not load this session. It may have been deleted." onRetry={() => q.refetch()} /> : (
        <>
          <Header d={d} sid={sid} />
          <SessionCards d={d} sid={sid} hits={hits} onJump={jump} onAllHits={allHits} promptOf={promptOf} />
          <SessionToolbar views={local ? VIEWS_LOCAL : VIEWS_OTHER} view={shownView} setView={setView} f={chat} setF={setChat}
            canSearch={d.can_read_content} shown={shown} setShown={setShown} />
          {shownView === 'chat' && local ? (
            <section className="flex min-w-0 flex-col overflow-hidden rounded-xl border bg-white" style={{ borderColor: T.border }} aria-label="Conversation" data-tile data-tile-title="Conversation">
              <ChatView sid={sid} f={chat} shown={shown} canSearch={d.can_read_content} target={target} onTargetShown={clearTarget} onJump={jump}
                promptOf={promptOf} prompts={d.cards.turns} onInfo={setInfo} app={d.session.source} />
            </section>
          ) : shownView === 'tools' ? <ToolsView d={d} onPick={jump} /> : (
            <StepsView d={filtered(d, chat)} sid={sid} page={stepsPage} setPage={setStepsPage} open={open} setOpen={setOpen} onPick={pickStep} />
          )}
        </>
      )}
      <ConfirmHost />
    </div>
  );
}
