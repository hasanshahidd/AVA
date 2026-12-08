'use client';

/** Review & discovery (plan §8.27 O6): turns worth a look (errors, slow, expensive, rule hits, failed online
 *  evaluation), the review queue with a label and score, "add to an evaluation dataset" (needs captured text), and
 *  the online evaluation jobs that score new turns with the LLM Evaluations scorers within a daily cost cap. */
import { useState } from 'react';
import Link from 'next/link';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Play, Plus } from 'lucide-react';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { T, focusRing } from '@/lib/interactive/tokens';
import { alertDialog, confirmDialog } from '../../helpdesk/_confirm';
import { KEYS as EVAL_KEYS, api as evalApi } from '../evaluations/_api';
import {
  QK, deleteJob, errText, getDiscovery, getJobs, getReview, reviewTurn, runJob, saveJob, turnToDataset, type EvalJob, type Range, type Turn,
} from './_api';
import { Box, DENSE, Empty, Failed, Loading, Segmented, TD, TH, btn, input, label, ms, primary, usd, when } from './_ui';

const REASON_C: Record<string, string> = { error: T.danger, slow: T.warning, expensive: '#7C3AED', rule: '#9A3412', evaluation: T.danger };

function DatasetPanel({ turn, onClose }: { turn: Turn | null; onClose: () => void }) {
  const ds = useQuery({ queryKey: EVAL_KEYS.datasets, queryFn: evalApi.datasets, enabled: !!turn });
  const [target, setTarget] = useState<string>('new');
  const [name, setName] = useState('Live traffic');
  const add = useMutation({
    mutationFn: () => turnToDataset(Number(turn!.id), target === 'new' ? { new_name: name.trim() } : { dataset_id: Number(target) }),
    onSuccess: async (r) => { onClose(); await alertDialog(`Added to ${r.dataset_name} (version ${r.version}, ${r.items} cases).`, 'Evaluation dataset'); },
  });
  const mine = (ds.data?.datasets ?? []).filter((d) => !d.builtin);
  return (
    <RightSlidePanel isOpen={!!turn} onClose={onClose} title="Add to an evaluation dataset" subtitle={turn ? `Turn ${turn.id}: its prompt becomes the input, its reply the expected output` : undefined}>
      <form className="flex flex-col gap-3" onSubmit={(e) => { e.preventDefault(); add.mutate(); }}>
        {add.isError && <Failed message={errText(add.error, 'add')} />}
        <label className={label}>Dataset
          <select value={target} onChange={(e) => setTarget(e.target.value)} className={`${input} ${focusRing}`} style={{ borderColor: T.border }}>
            <option value="new">A new dataset</option>
            {mine.map((d) => <option key={d.id} value={String(d.id)}>{d.name}</option>)}
          </select>
        </label>
        {target === 'new' && <label className={label}>Name<input value={name} onChange={(e) => setName(e.target.value)} maxLength={160} required className={`${input} ${focusRing}`} style={{ borderColor: T.border }} /></label>}
        <p className="text-[12px]" style={{ color: T.muted }}>The text is the captured, masked text. Datasets are used by LLM Evaluations experiments and by the eval jobs below.</p>
        <button type="submit" className={`${primary} w-fit`} style={{ background: T.base }} disabled={add.isPending || (target === 'new' && !name.trim())}>Add the turn</button>
      </form>
    </RightSlidePanel>
  );
}

function ReviewForm({ turn, onDone }: { turn: Turn; onDone: () => void }) {
  const [lbl, setLbl] = useState<'good' | 'bad' | 'unsure'>('good');
  const [score, setScore] = useState('');
  const [note, setNote] = useState('');
  const save = useMutation({
    mutationFn: () => reviewTurn(Number(turn.id), { action: 'done', label: lbl, score: score === '' ? null : Number(score), note: note || null }),
    onSuccess: onDone, onError: (e) => alertDialog(errText(e)),
  });
  return (
    <form className="flex flex-wrap items-center gap-2" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
      <Segmented label="Label" value={lbl} options={[{ value: 'good', label: 'Good' }, { value: 'bad', label: 'Bad' }, { value: 'unsure', label: 'Unsure' }] as const} onChange={setLbl} />
      <input type="number" min={0} max={10} step={1} value={score} onChange={(e) => setScore(e.target.value)} placeholder="0-10" aria-label="Score"
        className={`${input} ${focusRing} w-16 !py-0.5`} style={{ borderColor: T.border }} />
      <input value={note} onChange={(e) => setNote(e.target.value)} maxLength={1000} placeholder="Note" aria-label="Note" className={`${input} ${focusRing} w-48 !py-0.5`} style={{ borderColor: T.border }} />
      <button type="submit" className={`${btn} !py-0.5`} style={{ borderColor: T.base, color: T.base }} disabled={save.isPending}>Save</button>
    </form>
  );
}

function Queue({ toDataset }: { toDataset: (t: Turn) => void }) {
  const qc = useQueryClient();
  const [status, setStatus] = useState<'queued' | 'reviewed'>('queued');
  const q = useQuery({ queryKey: QK.review(status), queryFn: () => getReview(status) });
  const done = () => qc.invalidateQueries({ queryKey: ['ai-obs', 'review'] });
  return (
    <Box title="Review queue" sub="Turns sent for a human look, from a session or from the list below"
      right={<Segmented label="Queue" value={status} options={[{ value: 'queued', label: 'To review' }, { value: 'reviewed', label: 'Reviewed' }] as const} onChange={setStatus} />}>
      {q.isLoading ? <Loading what="the review queue" /> : q.isError || !q.data ? <Failed message="Could not load the review queue." onRetry={() => q.refetch()} /> : q.data.rows.length === 0 ? (
        <Empty title={status === 'queued' ? 'Nothing to review' : 'Nothing reviewed yet'}>{status === 'queued' ? 'Send a turn to review from a session or from the turns worth a look.' : ''}</Empty>
      ) : (
        <table className={`w-full ${DENSE}`}>
          <thead><tr><th className={TH}>Turn</th><th className={TH}>Source</th><th className={`${TH} text-right`}>Duration</th><th className={`${TH} text-right`}>Cost</th><th className={TH}>{status === 'queued' ? 'Review' : 'Result'}</th><th className={TH} /></tr></thead>
          <tbody>{q.data.rows.map((t) => (
            <tr key={String(t.id)} className="border-t" style={{ borderColor: T.line }}>
              <td className={TD}><Link href={`/ai/observability/sessions/${t.session_id}`} className="font-semibold hover:underline" style={{ color: T.base }}>{when(t.started_at)}</Link>
                <span className="block text-[11px]" style={{ color: T.muted }}>{t.model ?? ''}</span></td>
              <td className={TD}>{t.source ?? '—'}</td>
              <td className={`${TD} text-right tabular-nums`}>{ms(t.duration_ms)}</td>
              <td className={`${TD} text-right tabular-nums`}>{usd(t.cost_usd)}</td>
              <td className={TD}>{status === 'queued' ? (q.data.can_edit ? <ReviewForm turn={t} onDone={done} /> : 'Waiting') : (
                <span className="text-[12px]"><b>{t.review?.label}</b>{t.review?.score != null ? ` · ${t.review.score}/10` : ''}{t.review?.note ? ` · ${t.review.note}` : ''}
                  <span className="block text-[11px]" style={{ color: T.muted }}>{t.review?.by} · {when(t.review?.at)}</span></span>)}</td>
              <td className={`${TD} text-right`}>{q.data.can_edit && t.has_content && <button type="button" className={btn} style={{ borderColor: T.border }} onClick={() => toDataset(t)}>Add to dataset</button>}</td>
            </tr>))}</tbody>
        </table>
      )}
    </Box>
  );
}

function Discovery({ range, toDataset }: { range: Range; toDataset: (t: Turn) => void }) {
  const qc = useQueryClient();
  const [rng, setRng] = useState<Range>(range === '1h' || range === '24h' ? '7d' : range);
  const q = useQuery({ queryKey: QK.discovery(rng), queryFn: () => getDiscovery(rng) });
  const queue = useMutation({ mutationFn: (id: number) => reviewTurn(id, { action: 'queue' }), onSuccess: () => qc.invalidateQueries({ queryKey: ['ai-obs'] }),
    onError: (e) => alertDialog(errText(e)) });
  const d = q.data;
  return (
    <Box title="Turns worth a look" sub={d ? `Failed, slower than ${ms(d.thresholds.slow_ms)}, ${d.thresholds.expensive_usd != null ? `costing ${usd(d.thresholds.expensive_usd)} or more, ` : ''}with rule hits or a failed evaluation · ${d.total} found` : undefined}
      right={<Segmented label="Range" value={rng} options={[{ value: '24h', label: '24 h' }, { value: '7d', label: '7 days' }, { value: '30d', label: '30 days' }] as const} onChange={setRng} />}>
      {q.isLoading ? <Loading what="turns" /> : q.isError || !d ? <Failed message="Could not load the turns." onRetry={() => q.refetch()} /> : d.rows.length === 0 ? (
        <Empty title="Nothing unhealthy">No failed, slow, expensive or rule-breaking turns in this range.</Empty>
      ) : (
        <div className="overflow-x-auto">
          <table className={`w-full ${DENSE}`}>
            <thead><tr><th className={TH}>Turn</th><th className={TH}>Source</th><th className={TH}>Why</th><th className={`${TH} text-right`}>Duration</th><th className={`${TH} text-right`}>Cost</th><th className={TH} /></tr></thead>
            <tbody>{d.rows.map((t) => (
              <tr key={String(t.id)} className="border-t" style={{ borderColor: T.line }} data-discovery={t.id}>
                <td className={TD}><Link href={`/ai/observability/sessions/${t.session_id}`} className="font-semibold hover:underline" style={{ color: T.base }}>{when(t.started_at)}</Link>
                  <span className="block text-[11px]" style={{ color: T.muted }}>{t.model ?? ''}</span></td>
                <td className={TD}>{t.source ?? '—'}</td>
                <td className={TD}><span className="flex flex-wrap gap-1">{t.reasons.map((r) => (
                  <span key={r.kind} className="rounded px-1.5 py-0.5 text-[11px] font-semibold" style={{ color: REASON_C[r.kind] ?? T.ink2, background: T.track }}>{r.label}</span>))}</span></td>
                <td className={`${TD} text-right tabular-nums`}>{ms(t.duration_ms)}</td>
                <td className={`${TD} text-right tabular-nums`}>{usd(t.cost_usd)}</td>
                <td className={`${TD} whitespace-nowrap text-right`}>
                  {t.review_status ? <span className="text-[11.5px]" style={{ color: T.muted }}>{t.review_status === 'queued' ? 'In review' : 'Reviewed'}</span>
                    : <button type="button" className={btn} style={{ borderColor: T.border }} disabled={queue.isPending} onClick={() => queue.mutate(Number(t.id))}>Send to review</button>}
                  {t.has_content && <button type="button" className={`${btn} ml-1`} style={{ borderColor: T.border }} onClick={() => toDataset(t)}>Add to dataset</button>}
                </td>
              </tr>))}</tbody>
          </table>
        </div>
      )}
    </Box>
  );
}

type JobForm = { name: string; judge_connection_id: string; judge_model: string; scorers: string[]; sample_pct: number; max_turns_per_run: number; max_usd_per_day: number; enabled: boolean };

function JobPanel({ job, open, onClose }: { job: EvalJob | null; open: boolean; onClose: () => void }) {
  const qc = useQueryClient();
  const meta = useQuery({ queryKey: QK.jobs, queryFn: getJobs, enabled: open });
  const [f, setF] = useState<JobForm>(() => job ? { ...job, judge_connection_id: String(job.judge_connection_id) }
    : { name: '', judge_connection_id: '', judge_model: '', scorers: [], sample_pct: 20, max_turns_per_run: 20, max_usd_per_day: 1, enabled: true });
  const set = <K extends keyof JobForm>(k: K, v: JobForm[K]) => setF((x) => ({ ...x, [k]: v }));
  const save = useMutation({
    mutationFn: () => saveJob(job?.id ?? null, { ...f, judge_connection_id: Number(f.judge_connection_id) }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: QK.jobs }); onClose(); },
  });
  const conn = meta.data?.connections.find((c) => String(c.id) === f.judge_connection_id);
  const field = `${input} ${focusRing}`;
  return (
    <RightSlidePanel isOpen={open} onClose={onClose} title={job ? `Edit ${job.name}` : 'New online evaluation job'}
      subtitle="Scores new turns that have captured text, hourly, with the LLM Evaluations scorers and judge">
      {meta.isLoading ? <Loading what="scorers and connections" /> : (
        <form className="flex flex-col gap-3" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
          {save.isError && <Failed message={errText(save.error)} />}
          <label className={label}>Name<input className={field} style={{ borderColor: T.border }} value={f.name} maxLength={120} required onChange={(e) => set('name', e.target.value)} /></label>
          <div className="grid grid-cols-2 gap-3">
            <label className={label}>Judge connection
              <select className={field} style={{ borderColor: T.border }} value={f.judge_connection_id} required onChange={(e) => set('judge_connection_id', e.target.value)}>
                <option value="">Choose…</option>{(meta.data?.connections ?? []).map((c) => <option key={c.id} value={String(c.id)}>{c.name}</option>)}
              </select></label>
            <label className={label}>Judge model
              <input className={field} style={{ borderColor: T.border }} value={f.judge_model} required list="obs-judge-models" onChange={(e) => set('judge_model', e.target.value)} />
              <datalist id="obs-judge-models">{(conn?.models ?? []).map((m) => <option key={m} value={m} />)}</datalist></label>
          </div>
          <fieldset><legend className="mb-1 text-[12px] font-semibold">Scorers</legend>
            <div className="flex flex-wrap gap-x-4 gap-y-1">{(meta.data?.scorers ?? []).map((s) => (
              <label key={s.key} className="flex items-center gap-1.5 text-[12.5px]"><input type="checkbox" className={focusRing} checked={f.scorers.includes(s.key)}
                onChange={(e) => set('scorers', e.target.checked ? [...f.scorers, s.key] : f.scorers.filter((k) => k !== s.key))} /> {s.name}</label>))}</div>
          </fieldset>
          <div className="grid grid-cols-3 gap-3">
            <label className={label}>Sample %<input type="number" min={1} max={100} className={field} style={{ borderColor: T.border }} value={f.sample_pct} onChange={(e) => set('sample_pct', Number(e.target.value))} /></label>
            <label className={label}>Turns per run<input type="number" min={1} max={meta.data?.limits.max_turns_per_run ?? 200} className={field} style={{ borderColor: T.border }} value={f.max_turns_per_run} onChange={(e) => set('max_turns_per_run', Number(e.target.value))} /></label>
            <label className={label}>US$ per day<input type="number" min={0.01} step="0.01" max={meta.data?.limits.max_usd_per_day ?? 100} className={field} style={{ borderColor: T.border }} value={f.max_usd_per_day} onChange={(e) => set('max_usd_per_day', Number(e.target.value))} /></label>
          </div>
          <label className="flex items-center gap-2 text-[12.5px]"><input type="checkbox" className={focusRing} checked={f.enabled} onChange={(e) => set('enabled', e.target.checked)} /> Run every hour</label>
          <p className="text-[12px]" style={{ color: T.muted }}>A run stops at the daily cap; all jobs together stop at the AI evaluations cost limit (US$ {meta.data?.limits.max_usd_per_day ?? 25} a day). A judge model without a price is refused, since its spend cannot be capped: set its price in AI model connections.</p>
          <p className="rounded-md border px-2.5 py-1.5 text-[12px]" style={{ borderColor: '#FDE68A', background: '#FFFBEB', color: '#92400E' }} role="note">
            The captured prompts and replies of the scored turns are sent to the judge model&apos;s provider ({conn?.provider ?? 'the judge connection'}). Use a provider your data rules allow.</p>
          <button type="submit" className={`${primary} w-fit`} style={{ background: T.base }} disabled={save.isPending}>{job ? 'Save' : 'Create job'}</button>
        </form>
      )}
    </RightSlidePanel>
  );
}

function Jobs() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: QK.jobs, queryFn: getJobs });
  const [edit, setEdit] = useState<{ job: EvalJob | null; n: number } | null>(null);
  const run = useMutation({ mutationFn: runJob, onSuccess: () => alertDialog('The run is queued; results appear here when it finishes.', 'Eval job'), onError: (e) => alertDialog(errText(e, 'run')) });
  const del = useMutation({ mutationFn: deleteJob, onSuccess: () => qc.invalidateQueries({ queryKey: QK.jobs }), onError: (e) => alertDialog(errText(e, 'delete')) });
  return (
    <Box title="Online evaluation jobs" sub="Same scorers and judge path as LLM Evaluations, run on live turns"
      right={q.data?.can_edit ? <button type="button" className={primary} style={{ background: T.base }} onClick={() => setEdit({ job: null, n: Date.now() })}><Plus size={14} aria-hidden /> New job</button> : undefined}>
      {q.isLoading ? <Loading what="the eval jobs" /> : q.isError || !q.data ? <Failed message="Could not load the eval jobs." onRetry={() => q.refetch()} /> : q.data.jobs.length === 0 ? (
        <Empty title="No eval jobs">Turn on text capture in Connect &amp; keys, then score a share of new turns each hour against your quality scorers.</Empty>
      ) : (
        <table className={`w-full ${DENSE}`}>
          <thead><tr><th className={TH}>Job</th><th className={TH}>Judge</th><th className={TH}>Scorers</th><th className={`${TH} text-right`}>Spent today</th><th className={TH}>Last run</th><th className={TH} /></tr></thead>
          <tbody>{q.data.jobs.map((j) => (
            <tr key={j.id} className="border-t" style={{ borderColor: T.line }}>
              <td className={`${TD} font-semibold`}>{j.name}{!j.enabled && <span className="ml-1.5 text-[11px] font-normal" style={{ color: T.muted }}>paused</span>}
                <span className="block text-[11px] font-normal" style={{ color: T.muted }}>{j.sample_pct}% of new turns, up to {j.max_turns_per_run} per run</span></td>
              <td className={TD}>{j.judge_model}</td>
              <td className={`${TD} max-w-[220px] truncate`} title={j.scorers.join(', ')}>{j.scorers.join(', ')}</td>
              <td className={`${TD} text-right tabular-nums`}>{usd(j.spent_today_usd)} / {usd(j.max_usd_per_day)}</td>
              <td className={TD}>{j.last_result ? (
                <span className="text-[12px]">{when(j.last_run_at)} · {j.last_result.passed} passed, {j.last_result.failed} failed
                  {j.last_result.stopped && <span className="block text-[11px]" style={{ color: T.warning }}>{j.last_result.stopped}</span>}</span>) : <span style={{ color: T.faint }}>Not run yet</span>}</td>
              <td className={`${TD} whitespace-nowrap text-right`}>{q.data.can_edit && <>
                <button type="button" className={btn} style={{ borderColor: T.border }} disabled={run.isPending} onClick={() => run.mutate(j.id)}><Play size={12} className="mr-1 inline" aria-hidden />Run now</button>
                <button type="button" className={`${btn} ml-1`} style={{ borderColor: T.border }} onClick={() => setEdit({ job: j, n: Date.now() })}>Edit</button>
                <button type="button" className={`${btn} ml-1`} style={{ borderColor: T.border, color: T.danger }}
                  onClick={async () => { if (await confirmDialog({ message: `Delete the eval job ${j.name}? Its past results stay on the turns.`, danger: true, confirmLabel: 'Delete' })) del.mutate(j.id); }}>Delete</button>
              </>}</td>
            </tr>))}</tbody>
        </table>
      )}
      {edit && <JobPanel key={edit.n} job={edit.job} open onClose={() => setEdit(null)} />}
    </Box>
  );
}

export function ReviewTab({ range }: { range: Range }) {
  const [turn, setTurn] = useState<Turn | null>(null);
  return (
    <div className="flex flex-col gap-3">
      <Discovery range={range} toDataset={setTurn} />
      <Queue toDataset={setTurn} />
      <Jobs />
      <DatasetPanel turn={turn} onClose={() => setTurn(null)} />
    </div>
  );
}
