'use client';

/** AI Governance > LLM evaluations (plan §8.22): every experiment (a model run over a dataset, scored by an AI judge),
 *  with search, status and gate filters, compare, and each metric over time per model. */
import { useMemo, useState } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { ArrowRight, BookOpen, Columns2, FlaskConical, Gavel, LineChart as LineIcon, MessagesSquare, PlugZap, Plus, Search, ShieldAlert, X } from 'lucide-react';
import { OneWindow } from '@/components/interactive/OneWindow';
import { useUrlState } from '@/lib/interactive/nav';
import { focusRing, T } from '@/lib/interactive/tokens';
import { ACTIVE, api, errText, KEYS, pct, score, STATUS_TONE, usd, when, type Experiment, type Meta, type Point, type Status } from './_api';
import { Box, BTN, DENSE, EvalHeader, Failed, GateChip, INPUT, Loading, PRIMARY, Progress, StatusChip, TD, Th, TH, Tip } from './_ui';
import { BrandLogo } from '@/components/ui/BrandLogo';
import { SOURCE_NAME, SOURCE_SHORT, SourceMark } from './_real';

/** Which AI the tests are for, in plain words: owners mixed up testing with the approval of staff tools. */
function WhatToTest() {
  return (
    <section aria-label="What to test here" data-ai-eval-scope=""
      className="grid gap-3 rounded-xl border p-3 text-[12.5px] leading-relaxed md:grid-cols-2" style={{ borderColor: T.border, background: T.soft, color: T.ink2 }}>
      <div>
        <div className="mb-0.5 flex items-center gap-1.5 font-semibold" style={{ color: T.success }}><FlaskConical size={14} aria-hidden />Test here: AI your company runs</div>
        A customer chatbot, an internal assistant, an app that calls OpenAI or another model, a model server. Test it
        before go-live with a set of questions, and after go-live on the replies it really gave. No questions of your
        own yet? Start with the <b>CAIVA baseline</b>, a ready-made 32-question exam, then add questions about your app.
      </div>
      <div>
        <div className="mb-0.5 flex items-center gap-1.5 font-semibold" style={{ color: T.text }}><ShieldAlert size={14} aria-hidden />Not tested here: AI tools your staff use</div>
        ChatGPT, Copilot, Claude desktop and similar. You don&apos;t test someone else&apos;s product. You decide
        whether it is allowed: <b>Approve</b> or <b>Reject</b> it in <Link href="/assets?tab=ai" className="font-semibold underline" style={{ color: T.base }}>Inventory → AI</Link>.
      </div>
    </section>
  );
}

const STATUSES: Status[] = ['queued', 'running', 'completed', 'failed', 'cancelled'];
const RANGES = ['7', '30', '90'] as const;
const PALETTE = ['#005B96', '#0EA5E9', '#14B8A6', '#F59E0B', '#8B5CF6', '#EF4444', '#64748B', '#84CC16'];

function Performance() {
  const [days, setDays] = useUrlState<(typeof RANGES)[number]>('days', '30', RANGES, 'replace');
  const [metric, setMetric] = useState('pass_rate');
  const q = useQuery({ queryKey: [...KEYS.perf, days], queryFn: () => api.perf(Number(days)) });
  const pts = useMemo(() => q.data?.points ?? [], [q.data]);
  const metrics = useMemo(() => {
    const m = new Map<string, string>();
    pts.forEach((p) => Object.entries(p.metrics).forEach(([k, v]) => m.set(k, v.name)));
    return Array.from(m.entries());
  }, [pts]);
  const value = (p: Point) => (metric === 'pass_rate' ? p.pass_rate : p.metrics[metric]?.mean ?? null);
  const models = Array.from(new Set(pts.filter((p) => value(p) != null).map((p) => p.model)));
  const data = pts.filter((p) => value(p) != null).map((p) => ({
    t: p.completed_at ? new Date(/(Z|[+-]\d\d:?\d\d)$/i.test(p.completed_at) ? p.completed_at : `${p.completed_at}Z`).getTime() : 0,
    name: p.name, [p.model]: value(p),
  }));
  const metricName = metric === 'pass_rate' ? 'Pass rate' : metrics.find(([k]) => k === metric)?.[1] ?? metric;
  return (
    <Box title="Performance over time" icon={LineIcon} sub={`${metricName} of each model, one point per completed experiment.`} data-ai-eval-performance=""
      right={(
        <div className="flex flex-wrap items-center gap-2">
          {pts.length ? (
            <label className="flex items-center gap-1.5 text-[12px] font-semibold" style={{ color: T.ink2 }}>Show
              <select value={metric} onChange={(e) => setMetric(e.target.value)} className={`${INPUT} py-1 text-[12px]`} style={{ borderColor: T.border }}>
                <option value="pass_rate">Pass rate (prompts passing every scorer)</option>
                {metrics.map(([k, n]) => <option key={k} value={k}>{n}</option>)}
              </select>
              <Tip label="this chart" align="end">Pass rate is the share of prompts that passed every scorer. Each scorer used by a completed experiment also gets its own line choice.</Tip>
            </label>
          ) : (
            <span className="text-[12px]" style={{ color: T.muted }} data-ai-eval-perf-hint="">Pass rate and each scorer can be charted once an experiment has completed.</span>
          )}
          <div role="group" aria-label="Period" className="flex overflow-hidden rounded-md border" style={{ borderColor: T.border }}>
            {RANGES.map((r) => (
              <button key={r} type="button" onClick={() => setDays(r)} aria-pressed={days === r}
                className={`px-2.5 py-1 text-[12px] font-semibold ${focusRing}`}
                style={{ background: days === r ? T.base : '#fff', color: days === r ? '#fff' : T.ink2 }}>{r} d</button>
            ))}
          </div>
        </div>
      )}>
      {q.isError ? <Failed text={errText(q.error, 'load the performance chart')} retry={() => q.refetch()} />
        : q.isLoading ? <Loading what="the chart" />
          : !data.length ? (
            <div className="flex flex-col items-center gap-1.5 px-4 py-6 text-center text-[12.5px]" style={{ color: T.muted }}>
              <span className="grid h-9 w-9 place-items-center rounded-full" style={{ background: T.soft, color: T.base }} aria-hidden><LineIcon size={18} /></span>
              <b style={{ color: T.ink2 }}>No completed experiment {metric === 'pass_rate' ? '' : `scored ${metricName} `}in the last {days} days.</b>
              <span>When one finishes, each model tested gets a line here, so you can see whether it is getting better or worse.</span>
            </div>
          ) : (
            <div className="h-[190px] w-full px-2 pt-2" aria-label={`${metricName} over the last ${days} days`}>
              <ResponsiveContainer width="100%" height="100%">
                <LineChart data={data} margin={{ top: 6, right: 16, bottom: 0, left: -8 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke={T.border} />
                  <XAxis dataKey="t" type="number" scale="time" domain={['dataMin', 'dataMax']} tick={{ fontSize: 11, fill: T.muted }}
                    tickFormatter={(t: number) => new Date(t).toLocaleDateString(undefined, { day: '2-digit', month: 'short' })} />
                  <YAxis domain={[0, 1]} tick={{ fontSize: 11, fill: T.muted }} tickFormatter={(v: number) => `${Math.round(v * 100)}%`} width={44} />
                  <Tooltip labelFormatter={(t) => new Date(Number(t)).toLocaleString()} formatter={(v) => (typeof v === 'number' ? `${(v * 100).toFixed(1)}%` : String(v))} />
                  <Legend wrapperStyle={{ fontSize: 11.5 }} />
                  {models.map((m, i) => (
                    <Line key={m} dataKey={m} name={m} stroke={PALETTE[i % PALETTE.length]} strokeWidth={2} dot={{ r: 3 }} connectNulls isAnimationActive={false} />
                  ))}
                </LineChart>
              </ResponsiveContainer>
            </div>
          )}
    </Box>
  );
}

function MetricChips({ e }: { e: Experiment }) {
  const ms = Object.entries(e.metrics);
  if (!ms.length) return <span style={{ color: T.faint }}>—</span>;
  return (
    <div className="flex flex-wrap gap-1">
      {ms.map(([k, m]) => (
        <span key={k} title={`${m.name}: ${score(m.mean)} (needs ${m.direction === 'higher' ? 'at least' : 'at most'} ${m.threshold})`}
          className="inline-flex max-w-full items-start gap-1 rounded px-1.5 py-[1px] text-[10.5px] font-semibold leading-snug"
          style={{ background: m.pass == null ? T.subtle : m.pass ? '#ECFDF5' : '#FDECEC', color: m.pass == null ? T.muted : m.pass ? T.success : T.danger }}>
          <span>{m.name}</span> <span className="shrink-0 tabular-nums">{score(m.mean)}</span>
        </span>
      ))}
    </div>
  );
}

/** The per-experiment cost limit (tenant setting): shown to every reader, changed with admin:settings:edit. */
function CostLimit({ meta }: { meta?: Meta }) {
  const qc = useQueryClient();
  const [draft, setDraft] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  if (!meta) return null;
  const limit = meta.settings?.max_experiment_usd ?? 25;
  const save = async () => {
    const v = Number(draft);
    if (!Number.isFinite(v) || v <= 0 || v > 100000) { setErr('Enter an amount above 0 and at most 100,000.'); return; }
    setBusy(true); setErr(null);
    try {
      await api.saveSettings({ max_experiment_usd: v });
      await qc.invalidateQueries({ queryKey: KEYS.meta });
      setDraft(null);
    } catch (e) { setErr(errText(e, 'change the cost limit')); } finally { setBusy(false); }
  };
  if (draft == null) {
    return (
      <button type="button" disabled={!meta.can_edit} onClick={() => { setDraft(String(limit)); setErr(null); }} className={BTN} style={{ borderColor: T.border, color: T.ink2 }}
        title={meta.can_edit ? 'Change the cost limit per experiment' : 'The cost limit per experiment (changing it needs admin:settings:edit)'} data-action="cost-limit">
        Cost limit {usd(limit)} per experiment
      </button>
    );
  }
  return (
    <form onSubmit={(e) => { e.preventDefault(); save(); }} className="flex flex-wrap items-center gap-1.5" data-ai-eval-cost-limit="">
      <label className="flex items-center gap-1.5 text-[12px] font-semibold" style={{ color: T.ink2 }}>Cost limit (USD)
        <input type="number" min={0.01} max={100000} step="0.01" value={draft} onChange={(e) => setDraft(e.target.value)} autoFocus className={`${INPUT} w-[110px]`} style={{ borderColor: T.border }} />
      </label>
      <button type="submit" disabled={busy} className={PRIMARY} style={{ background: T.base }}>{busy ? 'Saving…' : 'Save'}</button>
      <button type="button" onClick={() => { setDraft(null); setErr(null); }} className={BTN} style={{ borderColor: T.border, color: T.ink2 }}>Cancel</button>
      {err && <span role="alert" className="text-[12px]" style={{ color: T.danger }}>{err}</span>}
    </form>
  );
}

const FIRST_STEPS: { icon: typeof PlugZap; title: string; text: string; href: string; link: string }[] = [
  { icon: PlugZap, title: 'Connect a model', text: 'Add the AI service you want to test (and one to act as judge) under Administration → AI model connections.', href: '/admin/ai-models', link: 'AI model connections' },
  { icon: BookOpen, title: 'Pick the exam', text: 'A dataset holds the exam questions. Start with the built-in CAIVA baseline, or write your own.', href: '/ai/evaluations/datasets', link: 'See the datasets' },
  { icon: Gavel, title: 'Choose a judge and start', text: 'A second model marks every answer with the scorers you tick. Results and a pass / fail gate appear here.', href: '/ai/evaluations/scorers', link: 'See the scorers' },
];

/** No experiment yet: three plain steps and the start button. */
function FirstRun({ canEdit }: { canEdit: boolean }) {
  return (
    <div className="flex flex-col gap-4 p-5" data-ai-eval-first-run="">
      <div>
        <h3 className="m-0 text-[15px] font-bold" style={{ color: T.text }}>How to run your first experiment</h3>
        <p className="m-0 mt-0.5 text-[12.5px]" style={{ color: T.muted }}>Three steps, about two minutes. A run on the CAIVA baseline costs a few cents on the model&apos;s account.</p>
      </div>
      <ol className="m-0 grid list-none gap-3 p-0 md:grid-cols-3">
        {FIRST_STEPS.map((st, i) => (
          <li key={st.title} className="relative flex flex-col gap-1.5 rounded-xl border p-4" style={{ borderColor: '#C9D9E8', background: `linear-gradient(180deg, ${T.soft} 0%, #fff 70%)` }}>
            <span className="flex items-center gap-2">
              <span className="grid h-7 w-7 place-items-center rounded-full text-[13px] font-bold" style={{ background: T.base, color: '#fff' }} aria-hidden>{i + 1}</span>
              <st.icon size={18} style={{ color: T.base }} aria-hidden />
            </span>
            <b className="text-[13.5px]" style={{ color: T.text }}>{st.title}</b>
            <span className="text-[12.5px] leading-snug" style={{ color: T.ink2 }}>{st.text}</span>
            <Link href={st.href} className={`mt-auto inline-flex items-center gap-1 self-start text-[12px] font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>
              {st.link} <ArrowRight size={12} aria-hidden />
            </Link>
          </li>
        ))}
      </ol>
      {canEdit ? (
        <Link href="/ai/evaluations/new" className={`${PRIMARY} self-start px-4 py-2 text-[13px]`} style={{ background: T.base }} data-action="first-experiment">
          <FlaskConical size={15} aria-hidden /> Start your first experiment
        </Link>
      ) : (
        <p className="m-0 text-[12.5px]" style={{ color: T.muted }}>Starting an experiment needs the admin:settings:edit permission; ask an administrator.</p>
      )}
    </div>
  );
}

export default function EvaluationsPage() {
  const router = useRouter();
  const [status, setStatus] = useUrlState<string>('status', '', undefined, 'replace');
  const [gate, setGate] = useUrlState<string>('gate', '', undefined, 'replace');
  const [model, setModel] = useUrlState<string>('model', '', undefined, 'replace');
  const [qText, setQText] = useState('');
  const [query, setQuery] = useState('');
  const [picked, setPicked] = useState<number[]>([]);
  const meta = useQuery({ queryKey: KEYS.meta, queryFn: api.meta });
  const list = useQuery({
    queryKey: [...KEYS.list, status, gate, model, query],
    queryFn: () => api.list({ status, gate, model, q: query }),
    refetchInterval: (q) => (q.state.data?.experiments.some((e) => ACTIVE.includes(e.status)) ? 4000 : false),
  });
  const canEdit = !!meta.data?.can_edit;
  const rows = list.data?.experiments ?? [];
  const total = Object.values(list.data?.counts ?? {}).reduce((a, b) => a + b, 0);
  const toggle = (id: number) => setPicked((p) => (p.includes(id) ? p.filter((x) => x !== id) : p.length >= 6 ? p : [...p, id]));

  return (
    <div className="flex min-h-0 flex-col" data-ai-evaluations>
      <EvalHeader title="LLM evaluations" sub="Score a model on a set of test prompts, or the replies your AI apps really gave, with an AI judge."
        how={(
          <>
            An <b>experiment</b> sends every prompt of a dataset to the model under test, then a second model, the
            <b> judge</b>, scores each answer with the scorers you pick (answer relevancy, faithfulness, hallucination,
            bias, toxicity, and criteria scorers such as coherence). Each scorer has a threshold; the experiment&apos;s
            <b> gate</b> passes when every scorer&apos;s mean meets its threshold.
            <br /><br />
            <b>Guardrails are observed, not enforced.</b> Every prompt and answer goes through your CAIVA AI guardrails,
            which record what they would have blocked or hidden without changing anything, so the model is tested on
            the real prompts.
            <br /><br />
            A failed gate on a model connected from Inventory → AI raises a finding on the item and counts in its AI
            risk score; the next passing evaluation closes it. At most two experiments run at a time, and at most ten
            are queued or running.
            <br /><br />
            <b>Cost.</b> An experiment estimated above the workspace&apos;s cost limit needs a confirmation to start. A
            running experiment stops at 1.5 times its estimate or at the limit, whichever is higher, and when the
            workspace&apos;s monthly AI limit (AI gateway settings) is used up. Resume continues it.
            <br /><br />
            <b>Real usage.</b> An experiment can instead score the prompts and replies your apps already exchanged, stored
            by the AI gateway or captured by AI Observability. No model is called; only the judge runs. That text is
            shown only to users with the admin:settings:edit permission.
            <br /><br />
            <b>Data handling.</b> Evaluation prompts, their context and the model&apos;s answers are sent unredacted to
            the judge&apos;s provider and stored with the experiment. Anyone with AI governance view access can read them.
          </>
        )}
        actions={(
          <>
            <CostLimit meta={meta.data} />
            {picked.length >= 2 && (
              <Link href={`/ai/evaluations/compare?ids=${picked.join(',')}`} className={BTN} style={{ borderColor: T.base, color: T.base }} data-action="compare">
                <Columns2 size={14} aria-hidden /> Compare {picked.length}
              </Link>
            )}
            <button type="button" disabled={!canEdit} onClick={() => router.push('/ai/evaluations/new')} className={PRIMARY} style={{ background: T.base }}
              title={canEdit ? undefined : 'Starting an experiment needs the admin:settings:edit permission'} data-action="new">
              <Plus size={14} aria-hidden /> New experiment
            </button>
          </>
        )} />
      <OneWindow className="pr-1">
        <div className="flex flex-col gap-3 pb-4">
          <WhatToTest />
          <Performance />
          <Box title={`Experiments (${total})`} icon={FlaskConical} data-ai-eval-list=""
            sub={!total ? 'Each experiment gives a model an exam and has a judge mark every answer.' : picked.length === 1 ? 'Pick one more experiment to compare.' : picked.length ? undefined : 'Click a row to open it. Tick two or more to compare them side by side.'}>
            {!total && !list.isLoading && !list.isError ? <FirstRun canEdit={canEdit} /> : (<>
            <div className="flex flex-wrap items-center gap-2 border-b px-3 py-2 lg:flex-nowrap" style={{ borderColor: T.border, background: T.subtle }}>
              <form role="search" onSubmit={(e) => { e.preventDefault(); setQuery(qText.trim()); }} className="relative min-w-[160px] flex-1">
                <Search size={14} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2" style={{ color: T.faint }} aria-hidden />
                <input value={qText} onChange={(e) => { setQText(e.target.value); if (!e.target.value) setQuery(''); }} onBlur={() => setQuery(qText.trim())}
                  placeholder="Search name, model, connection or dataset" aria-label="Search experiments" className={`${INPUT} w-full pl-8`} style={{ borderColor: T.border }} />
              </form>
              <div role="group" aria-label="Status" className="flex shrink-0 flex-wrap items-center gap-1 lg:flex-nowrap">
                <Tip label="the status filter" align="start">
                  Where each experiment is now. <b>Queued</b>: waiting its turn (two run at a time). <b>Running</b>: prompts are being answered and marked.
                  <b> Completed</b>: every prompt is marked. <b>Failed</b>: stopped by an error. <b>Cancelled</b>: stopped by a person. The number is how many are in each.
                </Tip>
                {(['', ...STATUSES] as const).map((s) => {
                  const on = status === s;
                  const n = s ? list.data?.counts?.[s] ?? 0 : total;
                  return (
                    <button key={s || 'all'} type="button" aria-pressed={on} onClick={() => setStatus(s || null)}
                      className={`rounded-full border px-2.5 py-[3px] text-[11.5px] font-semibold ${focusRing}`}
                      style={{ borderColor: on ? T.base : T.border, background: on ? T.soft : '#fff', color: on ? T.base : T.ink2 }}>
                      {s ? STATUS_TONE[s].label : 'All'} <span className="tabular-nums" style={{ color: T.muted }}>{n}</span>
                    </button>
                  );
                })}
              </div>
              <span className="flex shrink-0 items-center gap-0.5">
                <select value={gate} onChange={(e) => setGate(e.target.value || null)} aria-label="Gate result" className={`${INPUT} py-1 text-[12px]`} style={{ borderColor: T.border }}>
                  <option value="">Any gate</option><option value="pass">Gate passed</option><option value="fail">Gate failed</option><option value="incomplete">Gate incomplete</option>
                </select>
                <Tip label="the gate" align="end">
                  The gate is the experiment&apos;s pass mark. <b>Passed</b>: every scorer&apos;s average met its threshold. <b>Failed</b>: at least one
                  scorer missed it. <b>Incomplete</b>: too few answers could be marked to decide.
                </Tip>
              </span>
              <span className="flex shrink-0 items-center gap-0.5">
                <select value={model} onChange={(e) => setModel(e.target.value || null)} aria-label="Model tested" className={`${INPUT} max-w-[200px] py-1 text-[12px]`} style={{ borderColor: T.border }}>
                  <option value="">Every model</option>
                  {(list.data?.models ?? []).map((m) => <option key={m} value={m}>{m}</option>)}
                </select>
                <Tip label="the model filter" align="end">Show only the experiments that tested this model. &quot;Every model&quot; shows them all.</Tip>
              </span>
            </div>
            {list.isError ? <Failed text={errText(list.error, 'view LLM evaluations')} retry={() => list.refetch()} />
              : list.isLoading ? <Loading what="the experiments" />
                : (
                  <div className="overflow-x-auto">
                    <table className={`w-full min-w-[980px] table-fixed border-collapse ${DENSE}`} data-ai-eval-table>
                      <colgroup>
                        {/* fixed widths: at the 980 px minimum (fits a 1280 px screen) the scorers column keeps 166 px; long scorer names wrap inside their chip */}
                        <col style={{ width: 34 }} /><col style={{ width: 176 }} /><col style={{ width: 136 }} /><col style={{ width: 96 }} />
                        <col style={{ width: 92 }} /><col style={{ width: 52 }} /><col /><col style={{ width: 56 }} /><col style={{ width: 64 }} /><col style={{ width: 108 }} />
                      </colgroup>
                      <thead><tr className="text-left text-[10.5px] uppercase tracking-[.04em]">
                        <Th className={TH}><span className="sr-only">Compare</span></Th><Th className={TH}>Experiment</Th><Th className={TH}>Model</Th>
                        <Th className={TH}>Status</Th><Th className={TH}>Gate</Th><Th className={`${TH} text-right`}>Pass</Th><Th className={`${TH} whitespace-nowrap`}>Scorers (mean)</Th>
                        <Th className={`${TH} text-right`} title="Prompts your CAIVA guardrails would have blocked">Guard</Th><Th className={`${TH} text-right`}>Cost</Th><Th className={TH}>Started</Th>
                      </tr></thead>
                      <tbody>
                        {rows.map((e) => (
                          <tr key={e.id} className="cursor-pointer border-b border-[#EEF1F4] hover:bg-[#F7FAFC]" data-ai-eval-row={e.id}
                            onClick={() => router.push(`/ai/evaluations/${e.id}`)}>
                            <td className={TD} onClick={(ev) => ev.stopPropagation()}>
                              <input type="checkbox" checked={picked.includes(e.id)} onChange={() => toggle(e.id)} aria-label={`Compare ${e.name}`}
                                disabled={!picked.includes(e.id) && picked.length >= 6} />
                            </td>
                            <td className={TD}>
                              <Link href={`/ai/evaluations/${e.id}`} onClick={(ev) => ev.stopPropagation()} className={`font-semibold text-[#0F172A] hover:underline ${focusRing}`} style={{ overflowWrap: 'anywhere' }}>{e.name}</Link>
                              <div className="text-[11px]" style={{ color: T.muted }}>{e.data_source ? <span className="inline-flex items-center gap-1 rounded bg-[#ECFDF5] px-1 font-semibold text-[#047857]" title={`Real usage: ${SOURCE_NAME[e.data_source]}`}><MessagesSquare size={11} aria-hidden />Real usage</span> : <>{e.dataset.name} v{e.dataset.version}</>}{e.source === 'ci' && <span className="ml-1.5 rounded bg-[#EEF2FF] px-1 font-semibold text-[#4338CA]">CI</span>}</div>
                            </td>
                            <td className={TD}>{e.data_source
                              ? <><div className="flex min-w-0 items-center gap-1.5 text-[11.5px] font-semibold" style={{ color: T.text }} title={SOURCE_NAME[e.data_source]}><SourceMark src={e.data_source} size={16} /><span className="truncate">{SOURCE_SHORT[e.data_source]}</span></div>
                                <div className="mt-0.5 flex min-w-0 items-center gap-1.5 text-[11px]" style={{ color: T.muted }}>{e.target.model === 'as-used'
                                  ? 'Models as used'
                                  : <><BrandLogo kind="model" id={e.target.model} name={e.target.model} size={14} decorative /><span className="truncate font-mono" title={e.target.model}>{e.target.model}</span></>}</div></>
                              : <><div className="flex items-center gap-1.5 font-mono text-[11.5px]" style={{ overflowWrap: 'anywhere' }}><BrandLogo kind="model" id={e.target.model} name={e.target.model} size={16} decorative />{e.target.model}</div><div className="text-[11px]" style={{ color: T.muted }}>{e.target.connection}</div></>}</td>
                            <td className={TD}>
                              <StatusChip s={e.status} cancelling={e.cancel_requested} />
                              {ACTIVE.includes(e.status) && <div className="mt-1"><Progress done={e.done} total={e.total} /></div>}
                            </td>
                            <td className={TD}><GateChip g={e.gate} /></td>
                            <td className={`${TD} text-right tabular-nums`}>{pct(e.pass_rate)}</td>
                            <td className={TD}><MetricChips e={e} /></td>
                            <td className={`${TD} text-right tabular-nums`}>
                              {e.guardrails?.would_block ? <span className="inline-flex items-center gap-1 font-semibold" style={{ color: T.warning }} title={`CAIVA guardrails would have blocked ${e.guardrails.would_block} prompt(s)`}><ShieldAlert size={12} aria-hidden />{e.guardrails.would_block}</span> : <span style={{ color: T.faint }}>0</span>}
                            </td>
                            <td className={`${TD} text-right tabular-nums`} title={e.cost_complete ? undefined : 'Some calls have no known price: not counted'}>{usd(e.cost_usd)}{e.cost_usd != null && !e.cost_complete && '+'}</td>
                            <td className={`${TD} text-[11.5px]`}>{when(e.started_at ?? e.created_at)}<div className="text-[11px]" style={{ color: T.muted }}>{e.created_by ?? (e.source === 'ci' ? 'CI pipeline' : '')}</div></td>
                          </tr>
                        ))}
                        {!rows.length && (
                          <tr><td colSpan={10} className={`${TD} py-8 text-center`} style={{ color: T.muted }}>
                            No experiment matches these filters.{' '}
                            <button type="button" onClick={() => { setStatus(null); setGate(null); setModel(null); setQText(''); setQuery(''); }}
                              className={`inline-flex items-center gap-1 font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}><X size={12} aria-hidden />Clear the filters</button>
                          </td></tr>
                        )}
                      </tbody>
                    </table>
                  </div>
                )}
            </>)}
          </Box>
        </div>
      </OneWindow>
    </div>
  );
}
