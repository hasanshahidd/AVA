'use client';

/** The session's key numbers as one row of equal cards: prompts, active time, tokens, cost, rule hits, tool calls,
 *  background tasks and files. A card opens a side panel with its detail; a prompt number there jumps to it. Private. */
import { useMemo, useState, type ReactNode } from 'react';
import Link from 'next/link';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertTriangle, Bot, Info, OctagonAlert, Terminal, Ticket } from 'lucide-react';
import { SEV, T, focusRing, sevOf } from '@/lib/interactive/tokens';
import { alertDialog } from '../../../../helpdesk/_confirm';
import { QK, RULE_LABEL, errText, getBackground, ticketFor, type BackgroundTask, type SessionDetail, type Turn } from '../../_api';
import { DENSE, Empty, Loading, TD, TH, btn, compact, ms, shortWhen, usd } from '../../_ui';
import { ActivityBox } from './_chat';
import { Shell } from './_drawer';

type Key = 'prompts' | 'time' | 'tokens' | 'cost' | 'hits' | 'tools' | 'background' | 'files';
type Jump = (idx: number) => void;

const median = (xs: number[]) => {
  if (!xs.length) return null;
  const v = [...xs].sort((a, b) => a - b);
  const m = Math.floor(v.length / 2);
  return v.length % 2 ? v[m] : Math.round((v[m - 1] + v[m]) / 2);
};
const tokensOf = (t: Turn) => (t.tokens_in ?? 0) + (t.tokens_out ?? 0);

function Card({ label, value, sub, bad, onOpen }: { label: string; value: string; sub?: string; bad?: boolean; onOpen: () => void }) {
  return (
    <button type="button" onClick={onOpen} aria-haspopup="dialog"
      className={`flex min-w-0 flex-col items-start rounded-xl border bg-white px-3 py-2 text-left transition-colors hover:border-[#93C5FD] hover:bg-[#F8FBFF] ${focusRing}`}
      style={{ borderColor: bad ? '#FECACA' : T.border }} data-session-card={label}>
      <span className="text-[10.5px] font-semibold uppercase tracking-[.05em]" style={{ color: T.muted }}>{label}</span>
      <span className="text-[18px] font-bold tabular-nums leading-tight" style={{ color: bad ? T.danger : T.text }}>{value}</span>
      {sub && <span className="w-full truncate text-[11px] tabular-nums" style={{ color: T.muted }} title={sub}>{sub}</span>}
    </button>
  );
}

/** Prompts as a table, a prompt number jumps to it (the panel closes). */
function Turns({ rows, onJump, extra }: { rows: Turn[]; onJump: Jump; extra?: { col: string; value: (t: Turn) => string } }) {
  if (!rows.length) return <Empty title="No prompts" />;
  return (
    <table className={`w-full table-fixed ${DENSE}`}>
      <colgroup><col /><col style={{ width: 84 }} /><col style={{ width: 70 }} /><col style={{ width: 70 }} />{extra && <col style={{ width: 90 }} />}</colgroup>
      <thead><tr><th scope="col" className={TH}>Prompt</th><th scope="col" className={`${TH} text-right`}>Active</th><th scope="col" className={`${TH} text-right`}>Tools</th>
        <th scope="col" className={`${TH} text-right`}>Cost</th>{extra && <th scope="col" className={`${TH} text-right`}>{extra.col}</th>}</tr></thead>
      <tbody>{rows.map((t) => (
        <tr key={String(t.id)} className="border-t" style={{ borderColor: T.line }}>
          <td className={TD}>
            <button type="button" onClick={() => onJump(t.idx)} className={`font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>#{t.idx}</button>
            <span className="ml-2 text-[11.5px]" style={{ color: T.muted }}>{shortWhen(t.started_at)}</span>
            {t.status === 'error' && <span className="ml-1.5 text-[11px] font-semibold" style={{ color: '#9A3412' }}>error</span>}
            {t.rule_hits > 0 && <span className="ml-1.5 text-[11px] font-semibold" style={{ color: T.danger }}>{t.rule_hits} hit{t.rule_hits > 1 ? 's' : ''}</span>}
          </td>
          <td className={`${TD} text-right tabular-nums`}>{ms(t.duration_ms)}</td>
          <td className={`${TD} text-right tabular-nums`}>{t.tool_calls || '—'}</td>
          <td className={`${TD} text-right tabular-nums`}>{usd(t.cost_usd)}</td>
          {extra && <td className={`${TD} text-right tabular-nums`}>{extra.value(t)}</td>}
        </tr>))}</tbody>
    </table>
  );
}

function Facts({ rows }: { rows: [string, ReactNode][] }) {
  return (
    <dl className="m-0 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 px-4 py-3 text-[12.5px]">
      {rows.map(([k, v]) => (
        <div key={k} className="contents"><dt style={{ color: T.muted }}>{k}</dt><dd className="m-0 font-semibold tabular-nums" style={{ color: T.text }}>{v}</dd></div>
      ))}
    </dl>
  );
}

const Para = ({ children }: { children: ReactNode }) => <p className="m-0 px-4 pt-3 text-[12.5px]" style={{ color: T.ink2 }}>{children}</p>;
const Head = ({ children }: { children: ReactNode }) => <p className="m-0 px-4 pb-1 pt-3 text-[11px] font-bold uppercase tracking-[.05em]" style={{ color: T.muted }}>{children}</p>;

const SEV_ICON = { critical: OctagonAlert, high: AlertTriangle, medium: AlertTriangle, low: Info, info: Info } as const;

/** Rule hits summed per rule: how many, on which prompts (each jumps to it), and the finding each raised. */
function RuleHits({ d, onJump, onAllHits }: { d: SessionDetail; onJump: Jump; onAllHits: (() => void) | null }) {
  const qc = useQueryClient();
  const ticket = useMutation({
    mutationFn: (id: number) => ticketFor(id),
    onSuccess: async (r) => { qc.invalidateQueries({ queryKey: ['ai-obs'] }); await alertDialog(r?.created === false ? 'This finding already has a Help Desk ticket.' : 'Help Desk ticket created.', 'Help Desk'); },
    onError: (e) => alertDialog(errText(e, 'create a ticket for')),
  });
  const groups = d.rule_hit_groups ?? [];
  const byVuln = useMemo(() => new Map(d.rule_hits.filter((h) => h.vuln_id).map((h) => [h.vuln_id as string, h])), [d.rule_hits]);
  if (!groups.length) return <Empty title="No rule hits in this session">No prompt, answer or tool step broke an AI rule.</Empty>;
  const num = `rounded px-1 font-semibold tabular-nums hover:underline ${focusRing}`;
  return (
    <>
      <Para>Prompts, answers or tool steps that broke an AI rule (for example a password or personal data sent to the AI). The text is masked and each hit raises a finding on the AI item or the PC.</Para>
      {onAllHits && <p className="m-0 px-4 pt-1.5"><button type="button" onClick={onAllHits} className={`text-[12px] font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>Show only these prompts in the chat</button></p>}
      <ul className="m-0 flex list-none flex-col gap-2 p-4" data-obs-rule-groups>
        {groups.map((g) => {
          const sev = sevOf(g.severity);
          const Icon = SEV_ICON[sev];
          const first = g.findings.map((v) => byVuln.get(v)).find((h) => h?.finding_id);
          return (
            <li key={`${g.rule}:${g.severity}`} className="rounded-lg border px-3 py-2" style={{ borderColor: T.border }} data-obs-rule={g.rule}>
              <p className="m-0 flex items-start gap-2">
                <Icon size={15} className="mt-[1px] shrink-0" style={{ color: SEV[sev].c }} aria-label={SEV[sev].label} />
                <span className="min-w-0 flex-1">
                  <span className="block font-semibold" style={{ color: T.text }}>{RULE_LABEL[g.rule] ?? g.rule}</span>
                  <span className="block text-[11.5px]" style={{ color: T.muted }}>{SEV[sev].label} · {g.detail}</span>
                </span>
                <span className="shrink-0 font-semibold tabular-nums" style={{ color: T.danger }}>{g.count.toLocaleString()} hit{g.count === 1 ? '' : 's'}</span>
              </p>
              <p className="m-0 mt-1.5 flex flex-wrap items-center gap-x-0.5 gap-y-0.5 text-[12px]">
                {g.turns.length ? <><span style={{ color: T.muted }}>On prompts</span>
                  {g.turns.map((n) => <button key={n} type="button" onClick={() => onJump(n)} className={num} style={{ color: T.base }} aria-label={`Go to prompt ${n}`}>#{n}</button>)}</>
                  : <span style={{ color: T.faint }}>not tied to a prompt</span>}
              </p>
              <p className="m-0 mt-1 flex flex-wrap items-center gap-x-2 text-[12px]">
                {first?.finding_id ? (
                  <>
                    <Link href={`/vulnerabilities/${first.finding_id}`} className="font-semibold hover:underline" style={{ color: T.base }}>Finding ({first.finding_status ?? 'open'})</Link>
                    {g.findings.length > 1 && <span style={{ color: T.muted }} title={g.findings.join('\n')}>+{g.findings.length - 1} more</span>}
                    <button type="button" className={`${btn} inline-flex items-center !px-1.5 !py-0.5 !text-[11.5px]`} style={{ borderColor: T.border }}
                      disabled={ticket.isPending} onClick={() => ticket.mutate(first.finding_id as number)}><Ticket size={12} className="mr-1" aria-hidden />Help Desk ticket</button>
                  </>
                ) : <span style={{ color: T.faint }}>{d.session.host_asset_id ? 'No finding' : 'No PC linked, so no finding'}</span>}
              </p>
            </li>
          );
        })}
      </ul>
    </>
  );
}

const STATUS: Record<BackgroundTask['status'], { label: string; c: string }> = {
  running: { label: 'Running', c: T.base }, done: { label: 'Done', c: T.success }, failed: { label: 'Failed', c: T.danger },
  stopped: { label: 'Stopped', c: T.muted }, unknown: { label: 'No finish seen', c: T.muted },
};

/** Everything the AI ran in the background in this session: what, when it began and ended, and where in the chat. */
function Background({ tasks, loading, onJump }: { tasks?: BackgroundTask[]; loading: boolean; onJump: Jump }) {
  if (loading) return <Loading what="the background tasks" />;
  if (!tasks) return <Empty title="Could not load the background tasks" />;
  if (!tasks.length) return <Empty title="No background tasks">The AI ran nothing in the background in this session.</Empty>;
  const go = (n: number | null, label: string) => (n == null ? null
    : <button type="button" onClick={() => onJump(n)} className={`font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>{label} #{n}</button>);
  return (
    <>
      <Para>Commands and sub-agents the AI started without waiting for them. The chat went on meanwhile; when one finished, the app told the AI with a notice (shown in the chat as a line no person typed) and the AI picked its result up there.</Para>
      <ul className="m-0 flex list-none flex-col gap-2 p-4" data-session-background>
        {tasks.map((b) => (
          <li key={b.id} className="rounded-lg border px-3 py-2 text-[12px]" style={{ borderColor: T.border }}>
            <p className="m-0 flex items-start gap-2">
              {b.kind === 'agent' ? <Bot size={14} className="mt-[1px] shrink-0" style={{ color: T.base }} aria-label="Sub-agent" />
                : <Terminal size={14} className="mt-[1px] shrink-0" style={{ color: T.ink2 }} aria-label="Command" />}
              <span className="min-w-0 flex-1 font-semibold [overflow-wrap:anywhere]" style={{ color: T.text }}>
                {b.title ?? (b.kind === 'agent' ? 'Sub-agent' : 'Background command')}
              </span>
              <span className="shrink-0 rounded-full px-1.5 text-[11px] font-semibold" style={{ color: STATUS[b.status].c, background: T.subtle }}>{STATUS[b.status].label}</span>
            </p>
            <p className="m-0 mt-1 flex flex-wrap gap-x-2 tabular-nums" style={{ color: T.muted }}>
              <span>{b.kind === 'agent' ? 'Sub-agent' : 'Command'} · {b.name}</span>
              <span>· began {shortWhen(b.started_at)}</span>
              {b.ended_at && <span>· ended {shortWhen(b.ended_at)}</span>}
              {b.duration_ms != null && <span>· took {ms(b.duration_ms)}</span>}
            </p>
            {b.summary && <p className="m-0 mt-1 [overflow-wrap:anywhere]" style={{ color: T.ink2 }}>Result: {b.summary}</p>}
            <p className="m-0 mt-1 flex flex-wrap gap-x-3">{go(b.started_turn_idx, 'Started in prompt')}{go(b.finished_turn_idx, 'Finished in prompt')}</p>
          </li>
        ))}
      </ul>
    </>
  );
}

export function SessionCards({ d, sid, hits, onJump, onAllHits }: { d: SessionDetail; sid: string; hits: number; onJump: Jump; onAllHits: (() => void) | null }) {
  const [open, setOpen] = useState<Key | null>(null);
  const local = !!d.session.origin;
  const bg = useQuery({ queryKey: QK.background(sid), queryFn: () => getBackground(sid), enabled: local, retry: false });
  const c = d.cards;
  const s = d.session;
  const a = s.activity;
  const durations = d.turns.map((t) => t.duration_ms);
  const toolCalls = d.turns.reduce((n, t) => n + (t.tool_calls ?? 0), 0);
  const files = Object.keys(a?.files ?? {}).length;
  const newest = [...d.turns].reverse();
  const tasks = bg.data?.tasks;
  const running = tasks?.filter((t) => t.status === 'running').length ?? 0;
  const jump = (n: number) => { setOpen(null); onJump(n); };
  const all = onAllHits ? () => { setOpen(null); onAllHits(); } : null;

  const panels: Record<Key, { title: string; sub?: string; body: ReactNode }> = {
    prompts: { title: `Prompts (${c.turns.toLocaleString()})`, sub: 'Newest first. A number opens that prompt in the chat.',
      body: <Turns rows={newest} onJump={jump} /> },
    time: { title: 'Active time', sub: 'Time the AI was busy answering; pauses over 15 minutes are not counted',
      body: <>
        <Facts rows={[['Total', ms(c.duration_total_ms)], ['Median answer', ms(median(durations))], ['Slowest answer', ms(c.duration_max_ms)],
          ...(a?.reported?.api_ms != null ? [['Waiting on the model (app\'s own count)', ms(a.reported.api_ms)] as [string, ReactNode]] : [])]} />
        <Head>Slowest prompts</Head><Turns rows={d.hotspots.slowest} onJump={jump} />
      </> },
    tokens: { title: 'Tokens', sub: 'What the model read and wrote in this session',
      body: <>
        <Facts rows={[['Written by the AI (out)', compact(c.tokens_out ?? 0)], ['New prompt tokens (in)', compact(c.tokens_in ?? 0)],
          ['Read from the prompt cache (cheaper)', compact(c.cache_read)], ['Written to the prompt cache', compact(c.cache_write)]]} />
        <Head>Prompts that used the most tokens</Head>
        <Turns rows={[...d.turns].sort((x, y) => tokensOf(y) - tokensOf(x)).slice(0, 15)} onJump={jump} extra={{ col: 'Tokens', value: (t) => compact(tokensOf(t)) }} />
      </> },
    cost: { title: 'Cost', sub: s.from_metrics ? "From the app's own metrics" : "At the vendor's list price (a subscription may cost the company less)",
      body: <>
        <Facts rows={[['This session', usd(c.cost_usd)], ...(a?.reported?.cost_usd != null ? [['As the app reports it', usd(a.reported.cost_usd)] as [string, ReactNode]] : [])]} />
        <Head>Costliest prompts</Head><Turns rows={d.hotspots.cost} onJump={jump} />
      </> },
    hits: { title: `Rule hits (${hits.toLocaleString()})`, body: <RuleHits d={d} onJump={jump} onAllHits={all} /> },
    tools: { title: `Tool calls (${toolCalls.toLocaleString()})`, sub: 'The tools the AI used most, with their total time and failures',
      body: d.hotspots.tools.length ? (
        <table className={`w-full table-fixed ${DENSE}`} data-obs-tools>
          <colgroup><col /><col style={{ width: 70 }} /><col style={{ width: 90 }} /><col style={{ width: 70 }} /></colgroup>
          <thead><tr><th scope="col" className={TH}>Tool</th><th scope="col" className={`${TH} text-right`}>Calls</th><th scope="col" className={`${TH} text-right`}>Total time</th><th scope="col" className={`${TH} text-right`}>Errors</th></tr></thead>
          <tbody>{d.hotspots.tools.map((r) => (
            <tr key={r.tool} className="border-t" style={{ borderColor: T.line }}>
              <td className={`${TD} font-semibold [overflow-wrap:anywhere]`}>{r.tool}</td>
              <td className={`${TD} text-right tabular-nums`}>{r.calls.toLocaleString()}</td>
              <td className={`${TD} text-right tabular-nums`}>{ms(r.total_ms)}</td>
              <td className={`${TD} text-right tabular-nums`} style={{ color: r.errors ? T.danger : T.faint }}>{r.errors || '—'}</td>
            </tr>))}</tbody>
        </table>
      ) : <Empty title="No tool calls" /> },
    background: { title: `Background tasks${tasks ? ` (${tasks.length})` : ''}`, body: <Background tasks={tasks} loading={bg.isLoading} onJump={jump} /> },
    files: { title: 'What the AI touched', sub: 'Files, programs, websites and MCP servers from the tool calls, most used first',
      body: <div className="p-3">{a ? <ActivityBox a={a} /> : <Empty title="Nothing recorded" />}</div> },
  };

  const cards: { k: Key; label: string; value: string; sub?: string; bad?: boolean; hide?: boolean }[] = [
    { k: 'prompts', label: 'Prompts', value: compact(c.turns), sub: `${c.errors} with errors` },
    { k: 'time', label: 'Active time', value: ms(c.duration_total_ms), sub: `median ${ms(median(durations))} · slowest ${ms(c.duration_max_ms)}` },
    { k: 'tokens', label: 'Tokens', value: `${compact(c.tokens_out ?? 0)} out`, sub: `${compact(c.tokens_in ?? 0)} in · ${compact(c.cache_read)} cached` },
    { k: 'cost', label: 'Cost', value: usd(c.cost_usd), sub: s.from_metrics ? "app's metrics" : 'at list price' },
    { k: 'hits', label: 'Rule hits', value: compact(hits), sub: hits ? 'masked, findings raised' : 'none', bad: hits > 0 },
    { k: 'tools', label: 'Tool calls', value: compact(toolCalls), sub: `${d.hotspots.tools.length} different tools` },
    { k: 'background', label: 'Background', value: tasks ? compact(tasks.length) : '—', sub: tasks ? (running ? `${running} running` : 'commands and sub-agents') : undefined, hide: !local },
    { k: 'files', label: 'Files touched', value: compact(files), sub: `${Object.keys(a?.commands ?? {}).length} programs · ${Object.keys(a?.web ?? {}).length} websites`, hide: !local },
  ];
  const shown = cards.filter((x) => !x.hide);
  const p = open && panels[open];
  return (
    <>
      <div className="grid grid-cols-[repeat(auto-fill,minmax(140px,1fr))] gap-2" data-obs-metrics>
        {shown.map((x) => <Card key={x.k} label={x.label} value={x.value} sub={x.sub} bad={x.bad} onOpen={() => setOpen(x.k)} />)}
      </div>
      {p && <Shell title={p.title} sub={p.sub} onClose={() => setOpen(null)}>{p.body}</Shell>}
    </>
  );
}
