'use client';

/** One session (plan §8.27): cards (with the cache's share of the prompt), a ribbon of its turns, the conversation
 *  with each turn's span tree (agent > model calls and tools), tool, cost and latency hotspots, and the rule hits
 *  with their findings. Administrators read the captured (masked) text, every read audited, and delete it. */
import { useMemo, useState } from 'react';
import Link from 'next/link';
import { useParams, useRouter } from 'next/navigation';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowLeft, ChevronDown, ChevronRight, ListChecks, Ticket } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import { ConfirmHost, alertDialog, confirmDialog } from '../../../../helpdesk/_confirm';
import {
  QK, RULE_LABEL, deleteSession, errText, getContent, getSession, reviewTurn, ticketFor, type RuleHit, type SessionDetail, type Step, type Turn,
} from '../../_api';
import {
  Box, DENSE, Empty, Failed, ItemLinks, KIND_COLOR, KIND_LABEL, KpiTile, Loading, Segmented, SevChip, SourceMark, StatusDot, TD, TH, btn,
  compact, ms, pct, usd, when,
} from '../../_ui';
import { SessionActions } from '../../_session_actions';
import { ActivityBox, ChatView } from './_chat';

const VIEWS = [{ value: 'chat', label: 'Chat' }, { value: 'steps', label: 'Steps' }] as const;
const READ_BY = { agent: 'the CAIVA agent', agentless: 'the agentless scan' } as const;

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

function Hits({ hits }: { hits: RuleHit[] }) {
  const qc = useQueryClient();
  const ticket = useMutation({
    mutationFn: (id: number) => ticketFor(id),
    onSuccess: async (r) => { qc.invalidateQueries({ queryKey: ['ai-obs'] }); await alertDialog(r?.created === false ? 'This finding already has a Help Desk ticket.' : 'Help Desk ticket created.', 'Help Desk'); },
    onError: (e) => alertDialog(errText(e, 'create a ticket for')),
  });
  return (
    <table className={`w-full ${DENSE}`}>
      <thead><tr><th className={TH}>Rule</th><th className={TH}>Severity</th><th className={TH}>Detail</th><th className={TH}>Finding</th><th className={TH} /></tr></thead>
      <tbody>{hits.map((h) => (
        <tr key={h.id} className="border-t" style={{ borderColor: T.line }}>
          <td className={`${TD} font-semibold`}>{RULE_LABEL[h.rule]}</td>
          <td className={TD}><SevChip severity={h.severity} /></td>
          <td className={`${TD} max-w-[420px]`}>{h.detail}</td>
          <td className={TD}>{h.finding_id ? <Link href={`/vulnerabilities/${h.finding_id}`} className="font-semibold hover:underline" style={{ color: T.base }}>{h.finding_status ?? 'open'}</Link>
            : <span style={{ color: T.faint }}>{h.host_asset_id ? '—' : 'no host: no finding'}</span>}</td>
          <td className={`${TD} text-right`}>{h.finding_id && (
            <button type="button" className={btn} style={{ borderColor: T.border }} disabled={ticket.isPending} onClick={() => ticket.mutate(h.finding_id as number)}>
              <Ticket size={13} className="mr-1 inline" aria-hidden />Help Desk ticket</button>)}</td>
        </tr>))}</tbody>
    </table>
  );
}

export default function SessionPage() {
  const { id } = useParams<{ id: string }>();
  const sid = decodeURIComponent(id);
  const router = useRouter();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: QK.session(sid), queryFn: () => getSession(sid) });
  const [open, setOpen] = useState<Record<number, boolean>>({});
  const [ribbon, setRibbon] = useState<RibbonMetric>('duration');
  const [view, setView] = useState<'chat' | 'steps'>('chat');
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
  const d = q.data;
  const pick = (idx: number) => { setOpen((o) => ({ ...o, [idx]: true })); document.getElementById(`turn-${idx}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' }); };
  return (
    <div className="flex min-h-0 flex-col gap-3 overflow-y-auto pr-1" data-obs-session={sid}>
      <Link href="/ai/observability?tab=sessions" className={`inline-flex w-fit items-center gap-1 text-[12.5px] font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>
        <ArrowLeft size={14} aria-hidden /> Sessions
      </Link>
      {q.isLoading ? <Loading what="the session" /> : q.isError || !d ? <Failed message="Could not load this session. It may have been deleted." onRetry={() => q.refetch()} /> : (
        <>
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="flex min-w-0 items-center gap-3">
              <SourceMark catalogueKey={d.source?.catalogue_key} name={d.session.source ?? 'AI'} size={36} />
              <div className="min-w-0">
                <h1 className="truncate text-[19px] font-bold" style={{ color: T.text }}>{d.session.source ?? 'Session'}</h1>
                <p className="flex flex-wrap items-center gap-x-3 text-[12px]" style={{ color: T.muted }}>
                  <span>{when(d.session.started_at)} to {when(d.session.last_activity)}</span>
                  {d.session.host_user ? <span title="The account on the host whose files hold this session">user <b className="font-semibold" style={{ color: T.ink2 }}>{d.session.host_user}</b></span>
                    : d.session.user && <span className="font-mono" title="Salted hash of the user">user {d.session.user}</span>}
                  {d.session.session_key && <span className="font-mono">{d.session.session_key}</span>}
                  <ItemLinks aiItemRef={d.session.ai_item_ref} hostId={d.session.host_asset_id} hostName={d.source?.host_asset_name ?? d.session.host_name} />
                </p>
                {d.session.origin && (
                  <dl className="m-0 mt-1 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-[12px]" data-obs-local={d.session.origin}>
                    {d.session.project && <><dt style={{ color: T.muted }}>Project folder</dt><dd className="m-0 font-mono" style={{ color: T.ink2, overflowWrap: 'anywhere' }}>{d.session.project}</dd></>}
                    {d.session.git_branch && <><dt style={{ color: T.muted }}>Git branch</dt><dd className="m-0 font-mono" style={{ color: T.ink2 }}>{d.session.git_branch}</dd></>}
                    {d.session.file_path && <><dt style={{ color: T.muted }}>Session file</dt><dd className="m-0 font-mono" style={{ color: T.ink2, overflowWrap: 'anywhere' }}>{d.session.file_path}</dd></>}
                    <dt style={{ color: T.muted }}>Read by</dt>
                    <dd className="m-0" style={{ color: T.ink2 }}>{READ_BY[d.session.origin]}{d.session.app_version ? ` · program version ${d.session.app_version}` : ''}</dd>
                  </dl>
                )}
              </div>
            </div>
            {d.can_read_content && d.session.kind === 'telemetry' && (
              <div className="flex flex-wrap gap-2">
                <SessionActions d={d} sid={sid} />
                <button type="button" className={btn} style={{ borderColor: T.border }} disabled={del.isPending || d.session.content_deleted} onClick={() => ask('content')}>Delete captured text</button>
                <button type="button" className={btn} style={{ borderColor: T.danger, color: T.danger }} disabled={del.isPending} onClick={() => ask('session')}>Delete session</button>
              </div>
            )}
          </div>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 xl:grid-cols-7">
            {[
              { label: 'Turns', value: compact(d.cards.turns), sub: `${d.cards.errors} with errors (${pct(d.cards.error_rate, 0)})` },
              { label: 'Duration', value: ms(d.cards.duration_total_ms), sub: `avg ${ms(d.cards.duration_avg_ms)} per turn` },
              { label: 'Slowest turn', value: ms(d.cards.duration_max_ms), sub: 'longest single turn' },
              { label: 'Tokens in', value: compact(d.cards.tokens_in), sub: d.session.from_metrics ? 'from metrics' : 'prompt' },
              { label: 'Tokens out', value: compact(d.cards.tokens_out), sub: 'reply' },
              { label: 'Cache impact', value: d.cards.cache_share == null ? '—' : pct(d.cards.cache_share, 0),
                sub: `${compact(d.cards.cache_read)} prompt tokens read from cache`, hint: 'Share of the prompt served from the provider\'s prompt cache (cheaper and faster)' },
              { label: 'Cost', value: usd(d.cards.cost_usd), sub: d.session.from_metrics ? 'from metrics' : 'sent or priced' },
            ].map((k) => <KpiTile key={k.label} k={k} />)}
          </div>
          <Box title="Turns" sub={`Each bar is a turn, its height the ${RIBBON.find((o) => o.value === ribbon)?.label.toLowerCase()}; red = failed. Click to open it.`}
            right={<Segmented label="Bar height" value={ribbon} options={RIBBON} onChange={setRibbon} />}>
            <Ribbon d={d} metric={ribbon} onPick={pick} />
          </Box>
          <div className="grid gap-3 xl:grid-cols-3">
            <Box title="Tool hotspots" sub="Most used tools">
              {d.hotspots.tools.length ? (
                <table className={`w-full ${DENSE}`}><thead><tr><th className={TH}>Tool</th><th className={`${TH} text-right`}>Calls</th><th className={`${TH} text-right`}>Time</th><th className={`${TH} text-right`}>Errors</th></tr></thead>
                  <tbody>{d.hotspots.tools.map((r) => (
                    <tr key={r.tool} className="border-t" style={{ borderColor: T.line }}><td className={`${TD} font-semibold`}>{r.tool}</td><td className={`${TD} text-right tabular-nums`}>{r.calls}</td>
                      <td className={`${TD} text-right tabular-nums`}>{ms(r.total_ms)}</td><td className={`${TD} text-right tabular-nums`} style={{ color: r.errors ? T.danger : undefined }}>{r.errors}</td></tr>))}</tbody></table>
              ) : <Empty title="No tool calls" />}
            </Box>
            <Box title="Cost hotspots" sub="Most expensive turns">
              {d.hotspots.cost.length ? <ul>{d.hotspots.cost.map((t) => (
                <li key={String(t.id)}><button type="button" onClick={() => pick(t.idx)} className={`flex w-full justify-between border-t px-4 py-1.5 text-[12px] hover:bg-[#F8FAFC] ${focusRing}`} style={{ borderColor: T.line }}>
                  <span className="font-semibold">Turn {t.idx}</span><span className="tabular-nums">{usd(t.cost_usd)}</span></button></li>))}</ul>
                : <Empty title="No priced turns" />}
            </Box>
            <Box title="Slowest turns">
              <ul>{d.hotspots.slowest.map((t) => (
                <li key={String(t.id)}><button type="button" onClick={() => pick(t.idx)} className={`flex w-full justify-between border-t px-4 py-1.5 text-[12px] hover:bg-[#F8FAFC] ${focusRing}`} style={{ borderColor: T.line }}>
                  <span className="font-semibold">Turn {t.idx}</span><span className="tabular-nums">{ms(t.duration_ms)}</span></button></li>))}</ul>
            </Box>
          </div>
          {d.rule_hits.length > 0 && <Box title="Rule hits" sub="What was not allowed, and the finding it raised on the AI item or host"><Hits hits={d.rule_hits} /></Box>}
          {d.session.origin && <ActivityBox a={d.session.activity} />}
          <Box title="Conversation" sub={d.session.origin && view === 'chat' ? 'The prompts and answers as they happened; open a tool call to see what it asked and got back'
            : 'Each turn with its steps: the agent, its model calls and its tools'}
            right={d.session.origin ? <Segmented label="View" value={view} options={VIEWS} onChange={setView} /> : undefined}>
            {d.session.origin && view === 'chat' ? <ChatView sid={sid} /> : d.turns.length ? d.turns.map((t) => (
              <TurnBlock key={String(t.id)} t={t} sessionId={sid} canEdit={d.can_read_content} open={open[t.idx] ?? d.turns.length <= 3}
                toggle={() => setOpen((o) => ({ ...o, [t.idx]: !(o[t.idx] ?? d.turns.length <= 3) }))} />
            )) : <Empty title="No turns left in this session" />}
          </Box>
        </>
      )}
      <ConfirmHost />
    </div>
  );
}
