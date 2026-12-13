'use client';

/** One session (plan §8.27): a compact header saying where the session comes from, six key numbers, the rule hits
 *  grouped per rule (each prompt number jumps to it in the chat), then three views: the conversation (local sessions),
 *  each turn's steps (agent > model calls and tools), and the tools, costly / slow turns and files it touched.
 *  Administrators read the captured (masked) text, every read audited, and delete it. */
import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react';
import Link from 'next/link';
import { useParams, useRouter, useSearchParams } from 'next/navigation';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertTriangle, ArrowLeft, ChevronDown, ChevronLeft, ChevronRight, Info, ListChecks, OctagonAlert, Ticket } from 'lucide-react';
import { SEV, T, focusRing, sevOf, utc } from '@/lib/interactive/tokens';
import { ConfirmHost, alertDialog, confirmDialog } from '../../../../helpdesk/_confirm';
import {
  CHAT_PAGE, QK, RULE_LABEL, deleteSession, errText, getContent, getSession, reviewTurn, ticketFor, type RuleHitGroup, type SessionDetail, type Step, type Turn,
} from '../../_api';
import {
  Box, DENSE, Empty, Failed, ItemLinks, KIND_COLOR, KIND_LABEL, KpiTile, Loading, Segmented, SourceMark, StatusDot, TD, TH, btn,
  compact, ms, pct, shortWhen, usd, when,
} from '../../_ui';
import { SessionActions } from '../../_session_actions';
import { ActivityBox, ChatView, chatFilterFromUrl, chatRange, type ChatFilter } from './_chat';

type View = 'chat' | 'steps' | 'tools';
const VIEWS_LOCAL = [{ value: 'chat', label: 'Chat' }, { value: 'steps', label: 'Steps' }, { value: 'tools', label: 'Tools and files' }] as const;
const VIEWS_OTHER = [{ value: 'steps', label: 'Steps' }, { value: 'tools', label: 'Tools and files' }] as const;
const READ_BY = { agent: 'CAIVA agent', agentless: 'Agentless scan' } as const;
const READS = { agent: "CAIVA's agent reads it every 5 minutes", agentless: "CAIVA's agentless scan reads it at each scan and rescan" } as const;
const LIVE_MS = 10 * 60_000;
const STEPS_PAGE = 20;
const GROUPS_SHOWN = 5;
const NUMS_SHOWN = 3;
const RULE_HITS_HELP = 'Prompts, answers or tool steps that broke an AI rule, e.g. a password or personal data sent to the AI. Masked and raised as a finding.';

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

const SEV_ICON = { critical: OctagonAlert, high: AlertTriangle, medium: AlertTriangle, low: Info, info: Info } as const;

/** Rule hits summed per rule: how many, on which prompts (each jumps to it), and the findings they raised. */
function RuleGroups({ d, onJump, onAllHits }: { d: SessionDetail; onJump: (idx: number) => void; onAllHits: (() => void) | null }) {
  const qc = useQueryClient();
  const [all, setAll] = useState(false);
  const ticket = useMutation({
    mutationFn: (id: number) => ticketFor(id),
    onSuccess: async (r) => { qc.invalidateQueries({ queryKey: ['ai-obs'] }); await alertDialog(r?.created === false ? 'This finding already has a Help Desk ticket.' : 'Help Desk ticket created.', 'Help Desk'); },
    onError: (e) => alertDialog(errText(e, 'create a ticket for')),
  });
  const groups: RuleHitGroup[] = d.rule_hit_groups ?? [];
  const byVuln = useMemo(() => new Map(d.rule_hits.filter((h) => h.vuln_id).map((h) => [h.vuln_id as string, h])), [d.rule_hits]);
  if (!groups.length) return null;
  const total = groups.reduce((n, g) => n + g.count, 0);
  const shown = all ? groups : groups.slice(0, GROUPS_SHOWN);
  const num = `rounded px-1 font-semibold tabular-nums hover:underline ${focusRing}`;
  return (
    <Box title={`Rule hits (${total.toLocaleString()})`} sub="Prompts, answers or tool steps that broke an AI rule: masked, and raised as a finding on the AI item or host">
      <table className={`w-full table-fixed ${DENSE}`} data-obs-rule-groups>
        <colgroup><col /><col style={{ width: 84 }} /><col style={{ width: 230 }} /><col style={{ width: 230 }} /></colgroup>
        <thead><tr><th scope="col" className={TH}>Rule</th><th scope="col" className={`${TH} text-right`}>Hits</th><th scope="col" className={TH}>On prompts</th><th scope="col" className={TH}>Finding</th></tr></thead>
        <tbody>{shown.map((g) => {
          const sev = sevOf(g.severity);
          const Icon = SEV_ICON[sev];
          const rest = g.turns.length - NUMS_SHOWN;
          const finds = g.findings.map((v) => ({ v, h: byVuln.get(v) }));
          const first = finds.find((x) => x.h?.finding_id)?.h;
          return (
            <tr key={`${g.rule}:${g.severity}`} className="border-t align-top" style={{ borderColor: T.line }} data-obs-rule={g.rule}>
              <td className={TD}>
                <span className="flex min-w-0 items-start gap-2">
                  <Icon size={15} className="mt-[1px] shrink-0" style={{ color: SEV[sev].c }} aria-label={SEV[sev].label} />
                  <span className="min-w-0">
                    <span className="block font-semibold" style={{ color: T.text }}>{RULE_LABEL[g.rule] ?? g.rule}</span>
                    <span className="block truncate text-[11.5px]" style={{ color: T.muted }} title={g.detail}>{SEV[sev].label} · {g.detail}</span>
                  </span>
                </span>
              </td>
              <td className={`${TD} text-right font-semibold tabular-nums`} style={{ color: T.danger }}>{g.count.toLocaleString()} hit{g.count === 1 ? '' : 's'}</td>
              <td className={TD}>
                {g.turns.length ? (
                  <span className="flex flex-wrap items-center gap-x-0.5 gap-y-0.5">
                    <span style={{ color: T.muted }}>prompts</span>
                    {g.turns.slice(0, NUMS_SHOWN).map((n) => (
                      <button key={n} type="button" onClick={() => onJump(n)} className={num} style={{ color: T.base }} aria-label={`Go to prompt ${n}`}>{n}</button>
                    ))}
                    {rest > 0 && (onAllHits
                      ? <button type="button" onClick={onAllHits} className={num} style={{ color: T.base }} title="Show only the prompts with rule hits">+{rest}</button>
                      : <span style={{ color: T.muted }}>+{rest}</span>)}
                  </span>
                ) : <span style={{ color: T.faint }}>not tied to a prompt</span>}
              </td>
              <td className={TD}>
                {first?.finding_id ? (
                  <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
                    <Link href={`/vulnerabilities/${first.finding_id}`} className="font-semibold hover:underline" style={{ color: T.base }} title={first.vuln_id ?? undefined}>
                      Finding ({first.finding_status ?? 'open'})</Link>
                    {finds.length > 1 && <span style={{ color: T.muted }} title={g.findings.join('\n')}>+{finds.length - 1}</span>}
                    <button type="button" className={`${btn} inline-flex items-center !px-1.5 !py-0.5 !text-[11.5px]`} style={{ borderColor: T.border }}
                      disabled={ticket.isPending} onClick={() => ticket.mutate(first.finding_id as number)} aria-label="Create a Help Desk ticket for this finding">
                      <Ticket size={12} className="mr-1" aria-hidden />Ticket</button>
                  </span>
                ) : <span style={{ color: T.faint }}>{d.session.host_asset_id ? '—' : 'no host: no finding'}</span>}
              </td>
            </tr>
          );
        })}</tbody>
      </table>
      {groups.length > GROUPS_SHOWN && (
        <button type="button" onClick={() => setAll((v) => !v)} aria-expanded={all}
          className={`m-2 ml-3 w-fit cursor-pointer border-0 bg-transparent p-0 text-[12px] font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>
          {all ? 'Show fewer' : `Show all ${groups.length} rules`}
        </button>
      )}
    </Box>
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

function Def({ k, children, title }: { k: string; children: ReactNode; title?: string }) {
  return (
    <div className="flex min-w-0 flex-col">
      <dt className="text-[10.5px] font-semibold uppercase tracking-[.04em]" style={{ color: T.muted }}>{k}</dt>
      <dd className="m-0 min-w-0 truncate text-[12.5px]" style={{ color: T.text }} title={title}>{children ?? <span style={{ color: T.faint }}>—</span>}</dd>
    </div>
  );
}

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
  return (
    <section className="flex flex-col gap-2.5 rounded-xl border bg-white px-4 py-3" style={{ borderColor: T.border }} data-obs-session-head>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex min-w-0 items-center gap-3">
          <SourceMark catalogueKey={d.source?.catalogue_key} name={s.source ?? 'AI'} size={32} />
          <div className="min-w-0">
            <h1 className="m-0 flex items-center gap-2 font-bold leading-tight" style={{ color: T.text, fontSize: 17 }}>
              <span className="truncate" title={s.title ? `${s.title} (${s.source ?? 'AI'})` : undefined}>{s.title || s.source || 'Session'}</span>
              {s.title && <span className="shrink-0 text-[12px] font-semibold" style={{ color: T.ink2 }}>{s.source}</span>}
              {s.app_version && <span className="shrink-0 text-[12px] font-normal" style={{ color: T.muted }} title={`The ${app} version that wrote this session`}>v{s.app_version}</span>}
              {live && <span className="inline-flex shrink-0 items-center gap-1 rounded-full px-2 py-[1px] text-[11px] font-semibold" style={{ background: '#ECFDF5', color: T.success }}
                title="Active in the last 10 minutes"><span className="h-1.5 w-1.5 rounded-full" style={{ background: T.success }} aria-hidden />Live</span>}
            </h1>
            <p className="m-0 mt-0.5 flex flex-wrap items-center gap-x-3 text-[12px] tabular-nums" style={{ color: T.muted }}>
              <span>{shortWhen(s.started_at)} – {shortWhen(s.last_activity)}</span>
              <ItemLinks aiItemRef={s.ai_item_ref} hostId={s.host_asset_id} hostName={d.source?.host_asset_name ?? s.host_name} />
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
      <dl className="m-0 grid gap-x-5 gap-y-2" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))' }}>
        <Def k="User" title={s.host_user ? 'The account on the host whose files hold this session' : s.user ? 'Salted hash of the user' : undefined}>{user}</Def>
        {s.origin ? (
          <>
            <Def k="Project" title={s.project ?? undefined}>{s.project && <span className="font-mono text-[12px]">{s.project.replace(/[\\/]+$/, '').split(/[\\/]/).pop()}</span>}</Def>
            <Def k="Branch" title={s.git_branch ?? undefined}>{s.git_branch && <span className="font-mono text-[12px]">{s.git_branch}</span>}</Def>
            <Def k="Read from" title={s.file_path ?? undefined}>{s.file_path && <span className="font-mono text-[12px]">{s.file_path}</span>}</Def>
            <Def k="Read by" title={[READ_BY[s.origin], s.app_version && `${app} ${s.app_version}`, d.source?.last_seen && `last read ${when(d.source.last_seen)}`].filter(Boolean).join(' · ')}>
              {READ_BY[s.origin]}{d.source?.last_seen ? ` · ${shortWhen(d.source.last_seen)}` : ''}
            </Def>
          </>
        ) : (
          <>
            <Def k="Sent by" title="Sent to CAIVA over OpenTelemetry or through the CAIVA AI gateway">{s.kind === 'gateway' ? 'CAIVA AI gateway' : 'OpenTelemetry'}</Def>
            <Def k="Session" title={s.session_key ?? undefined}>{s.session_key && <span className="font-mono text-[12px]">{s.session_key}</span>}</Def>
          </>
        )}
      </dl>
      {s.origin && (
        <p className="m-0 text-[12px]" style={{ color: T.ink2 }}>
          <b className="font-semibold">Where this comes from:</b> {app} writes every prompt, answer and tool step to this file on the PC; {READS[s.origin]}.
        </p>
      )}
    </section>
  );
}

const median = (xs: number[]) => {
  if (!xs.length) return null;
  const v = [...xs].sort((a, b) => a - b);
  const m = Math.floor(v.length / 2);
  return v.length % 2 ? v[m] : Math.round((v[m - 1] + v[m]) / 2);
};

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
  const shownView: View = view ?? (local ? 'chat' : 'steps');
  // ?turn=N opens the chat at that turn; else ?range= (the sessions list) or ?from=&to= (an app's sessions) pick the range
  const turnParam = Number(search.get('turn')) || null;
  const [chat, setChat] = useState<ChatFilter>(() => (turnParam ? { ...chatRange('all'), start: chatStart(turnParam) }
    : chatFilterFromUrl(search.get('range'), search.get('from'), search.get('to'))));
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
    if (!document.getElementById(`prompt-${idx}`)) setChat({ ...chatRange('all'), start: chatStart(idx) });
    setTarget(idx);
    document.querySelector('[data-obs-views]')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  };
  const allHits = local ? () => { setView('chat'); setChat({ ...chatRange('all'), only: 'rule_hits' }); document.querySelector('[data-obs-views]')?.scrollIntoView({ behavior: 'smooth', block: 'start' }); } : null;

  const hits = (d?.rule_hit_groups ?? []).reduce((n, g) => n + g.count, 0) || (d?.rule_hits.length ?? 0);
  const durations = useMemo(() => (d?.ribbon ?? []).map((r) => r.duration_ms), [d?.ribbon]);
  return (
    <div className="flex min-h-0 flex-col gap-3 overflow-y-auto pr-1" data-obs-session={sid}>
      <Link href="/ai/observability?tab=sessions" className={`inline-flex w-fit items-center gap-1 text-[12.5px] font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>
        <ArrowLeft size={14} aria-hidden /> Sessions
      </Link>
      {q.isLoading ? <Loading what="the session" /> : q.isError || !d ? <Failed message="Could not load this session. It may have been deleted." onRetry={() => q.refetch()} /> : (
        <>
          <Header d={d} sid={sid} />
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 xl:grid-cols-6" data-obs-metrics>
            {[
              { label: 'Prompts', value: compact(d.cards.turns), sub: `${d.cards.errors} with errors (${pct(d.cards.error_rate, 0)})`, hint: 'Messages the user typed' },
              { label: 'Active time', value: ms(d.cards.duration_total_ms), sub: 'busy answering; pauses over 15 min not counted', hint: 'Time the AI was busy answering; pauses over 15 minutes are not counted' },
              { label: 'Median answer', value: ms(median(durations)), sub: `slowest ${ms(d.cards.duration_max_ms)}`, hint: 'Half of the prompts were answered faster than this' },
              { label: 'Tokens out', value: compact(d.cards.tokens_out), sub: `${compact(d.cards.tokens_in)} in · ${compact(d.cards.cache_read)} cached`,
                hint: `Tokens the AI wrote. In: new prompt tokens; cached: read from the prompt cache (cheaper)${d.cards.cache_share != null ? `, ${pct(d.cards.cache_share, 0)} of the prompt` : ''}` },
              { label: 'Cost', value: usd(d.cards.cost_usd), sub: d.session.from_metrics ? 'from metrics' : 'at list price', hint: "At the vendor's list price (a subscription may cost the company less)" },
              { label: 'Rule hits', value: compact(hits), bad: hits > 0, sub: hits ? `${(d.rule_hit_groups ?? []).length || '—'} rule${(d.rule_hit_groups ?? []).length === 1 ? '' : 's'} broken` : 'none', hint: RULE_HITS_HELP },
            ].map((k) => <KpiTile key={k.label} k={k} />)}
          </div>
          <RuleGroups d={d} onJump={jump} onAllHits={allHits} />
          <div className="flex scroll-mt-2 flex-wrap items-center gap-3" data-obs-views>
            <Segmented label="View" value={shownView} options={local ? VIEWS_LOCAL : VIEWS_OTHER} onChange={(v) => setView(v)} />
            <span className="text-[12px]" style={{ color: T.muted }}>
              {shownView === 'chat' ? 'The prompts and answers as they happened; open a tool to see what it asked and got back.'
                : shownView === 'steps' ? 'Each turn broken into its steps, with their timing, tokens and cost.' : 'Which tools the AI used, its costliest and slowest prompts, and what it touched.'}
            </span>
          </div>
          {shownView === 'chat' && local ? (
            <Box title="Conversation" sub="Like a chat: newest at the bottom, older turns load on top. Prompts on the right; the AI's steps and answer on the left, in the order they happened">
              <ChatView sid={sid} f={chat} setF={setChat} canSearch={d.can_read_content} target={target} onTargetShown={clearTarget} onJump={jump} />
            </Box>
          ) : shownView === 'tools' ? <ToolsView d={d} onPick={jump} /> : (
            <StepsView d={d} sid={sid} page={stepsPage} setPage={setStepsPage} open={open} setOpen={setOpen} onPick={pickStep} />
          )}
        </>
      )}
      <ConfirmHost />
    </div>
  );
}
