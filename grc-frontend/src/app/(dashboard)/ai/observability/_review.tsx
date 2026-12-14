'use client';

/** Human review (LLM Evaluations > Human review, plan §8.27 O6): turns worth a look (errors, slow, expensive, rule hits,
 *  failed online evaluation), named review queues (each with its score configs, an optional dataset reviewed turns go to
 *  and an hourly auto-feed), "add to an evaluation dataset" (needs captured text), and, once a scoring job exists, the
 *  online evaluation quality over time and the jobs that score new turns with a judge within a daily cost cap. */
import { useRef, useState } from 'react';
import Link from 'next/link';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Play, Plus } from 'lucide-react';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { T, focusRing } from '@/lib/interactive/tokens';
import { alertDialog, confirmDialog } from '../../helpdesk/_confirm';
import { KEYS as EVAL_KEYS, api as evalApi } from '../evaluations/_api';
import {
  FEED_LABEL, QK, deleteJob, deleteQueue, errText, getDiscovery, getJobs, getQueues, getReview, reviewTurn, runJob, saveJob, saveQueue, turnToDataset,
  type EvalJob, type FeedKind, type Filters, type Range, type ReviewQueue, type ReviewQueues, type ReviewRow, type ScoreConfig, type ScoreValue, type Turn,
} from './_api';
import { QualityTrend } from './_quality';
import { StillReading, useReadingNote } from './_reading';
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

const field = `${input} ${focusRing}`;
const LABEL_OPTS = [{ value: 'good', label: 'Good' }, { value: 'bad', label: 'Bad' }, { value: 'unsure', label: 'Unsure' }] as const;

/** The queue's score configs as inputs: the label (good / bad / unsure), the 0-10 score, and scorers as a number
 *  (0-1), pass / fail or a label. */
function ReviewForm({ turn, configs, onDone }: { turn: Turn; configs: ScoreConfig[]; onDone: () => void }) {
  const [vals, setVals] = useState<Record<string, ScoreValue | ''>>(() => ({ label: 'good' }));
  const [note, setNote] = useState('');
  const set = (k: string, v: ScoreValue | '') => setVals((x) => ({ ...x, [k]: v }));
  const save = useMutation({
    mutationFn: () => {
      const scores: Record<string, ScoreValue> = {};
      configs.filter((c) => c.key !== 'label' && c.key !== 'score' && vals[c.key] !== '' && vals[c.key] != null).forEach((c) => { scores[c.key] = vals[c.key] as ScoreValue; });
      const has = (k: string) => configs.some((c) => c.key === k);
      return reviewTurn(Number(turn.id), { action: 'done', label: has('label') ? String(vals.label) : null,
        score: has('score') && vals.score !== '' && vals.score != null ? Number(vals.score) : null, scores, note: note || null });
    },
    onSuccess: async (r) => { onDone(); if (r.dataset_note) await alertDialog(r.dataset_note, 'Review saved'); },
    onError: (e) => alertDialog(errText(e)),
  });
  return (
    <form className="flex flex-wrap items-center gap-2" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
      {configs.map((c) => {
        const v = vals[c.key] ?? '';
        if (c.key === 'label') return <Segmented key={c.key} label="Label" value={String(v) as 'good' | 'bad' | 'unsure'} options={LABEL_OPTS} onChange={(x) => set('label', x)} />;
        if (c.score_type === 'boolean') return (
          <span key={c.key} className="inline-flex items-center gap-1 text-[12px]" style={{ color: T.ink2 }}>{c.name}
            <Segmented label={c.name} value={(v === true ? 'pass' : v === false ? 'fail' : '') as 'pass' | 'fail'}
              options={[{ value: 'pass', label: 'Pass' }, { value: 'fail', label: 'Fail' }] as const} onChange={(x) => set(c.key, x === 'pass')} /></span>);
        if (c.score_type === 'category') return (
          <select key={c.key} value={String(v)} onChange={(e) => set(c.key, e.target.value)} aria-label={c.name} className={`${field} !py-0.5`} style={{ borderColor: T.border }}>
            <option value="">{c.name}…</option>{(c.categories ?? []).map((x) => <option key={x} value={x}>{x}</option>)}
          </select>);
        const max = c.max ?? 1;
        return <input key={c.key} type="number" min={c.min ?? 0} max={max} step={max > 1 ? 1 : 0.05} value={String(v)} onChange={(e) => set(c.key, e.target.value === '' ? '' : Number(e.target.value))}
          placeholder={c.key === 'score' ? '0-10' : `${c.name} 0-1`} aria-label={c.name} title={c.name} className={`${field} ${c.key === 'score' ? 'w-16' : 'w-28'} !py-0.5`} style={{ borderColor: T.border }} />;
      })}
      <input value={note} onChange={(e) => setNote(e.target.value)} maxLength={1000} placeholder="Note" aria-label="Note" className={`${field} w-40 !py-0.5`} style={{ borderColor: T.border }} />
      <button type="submit" className={`${btn} !py-0.5`} style={{ borderColor: T.base, color: T.base }} disabled={save.isPending}>Save</button>
    </form>
  );
}

/** A reviewed turn's values: label, 0-10 score, then each scorer's value. */
function ReviewResult({ t, configs }: { t: ReviewRow; configs: ScoreConfig[] }) {
  const r = t.review;
  const name = (k: string) => configs.find((c) => c.key === k)?.name ?? k;
  const extra = Object.entries(r?.scores ?? {}).map(([k, v]) => `${name(k)} ${v === true ? 'pass' : v === false ? 'fail' : String(v)}`);
  return (
    <span className="text-[12px]"><b>{r?.label}</b>{r?.score != null ? `${r?.label ? ' · ' : ''}${r.score}/10` : ''}{extra.length ? `${r?.label || r?.score != null ? ' · ' : ''}${extra.join(' · ')}` : ''}{r?.note ? ` · ${r.note}` : ''}
      <span className="block text-[11px]" style={{ color: T.muted }}>{r?.by} · {when(r?.at)}</span></span>
  );
}

type QueueForm = { name: string; score_configs: string[]; dataset_id: string; auto_feed: FeedKind[] };

function QueuePanel({ queue, meta, onClose, onSaved }: { queue: ReviewQueue | null; meta: ReviewQueues; onClose: () => void; onSaved: (id: number | null) => void }) {
  const ds = useQuery({ queryKey: EVAL_KEYS.datasets, queryFn: evalApi.datasets });
  const [f, setF] = useState<QueueForm>(() => queue ? { name: queue.name, score_configs: queue.score_configs, dataset_id: queue.dataset_id ? String(queue.dataset_id) : '', auto_feed: queue.auto_feed }
    : { name: '', score_configs: ['label'], dataset_id: '', auto_feed: [] });
  const toggle = <K extends 'score_configs' | 'auto_feed'>(k: K, v: QueueForm[K][number], on: boolean) =>
    setF((x) => ({ ...x, [k]: on ? [...x[k], v] : (x[k] as string[]).filter((y) => y !== v) }));
  const save = useMutation({
    mutationFn: () => saveQueue(queue?.id ?? null, { ...f, name: f.name.trim(), dataset_id: f.dataset_id ? Number(f.dataset_id) : null }),
    onSuccess: (r) => onSaved(r.id),
  });
  const del = useMutation({ mutationFn: () => deleteQueue(queue!.id), onSuccess: () => onSaved(null) });
  const review = meta.configs.filter((c) => c.key === 'label' || c.key === 'score');
  const scorers = meta.configs.filter((c) => c.key !== 'label' && c.key !== 'score');
  const kind = (c: ScoreConfig) => (c.score_type === 'boolean' ? 'pass / fail' : c.score_type === 'category' ? (c.categories ?? []).join(', ') : c.key === 'score' ? '0 to 10' : '0 to 1');
  const box = (c: ScoreConfig) => (
    <label key={c.key} className="flex min-w-0 items-center gap-1.5 text-[12.5px]"><input type="checkbox" className={focusRing} checked={f.score_configs.includes(c.key)} onChange={(e) => toggle('score_configs', c.key, e.target.checked)} />
      <span className="truncate">{c.name}</span><span className="shrink-0 text-[11px]" style={{ color: T.muted }}>{kind(c)}</span></label>);
  return (
    <RightSlidePanel isOpen onClose={onClose} title={queue ? `Edit ${queue.name}` : 'New review queue'} subtitle="What reviewers fill in, where reviewed turns go and what feeds the queue">
      <form className="flex flex-col gap-3" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
        {(save.isError || del.isError) && <Failed message={errText(save.error ?? del.error, 'save the queue')} />}
        <label className={label}>Name<input className={field} style={{ borderColor: T.border }} value={f.name} maxLength={120} required disabled={queue?.general}
          onChange={(e) => setF((x) => ({ ...x, name: e.target.value }))} /></label>
        <fieldset><legend className="mb-1 text-[12px] font-semibold">Scores the reviewer fills in</legend>
          <div className="grid gap-x-4 gap-y-1 sm:grid-cols-2">{review.map(box)}</div>
          {scorers.length > 0 && <><p className="mb-1 mt-2 text-[11.5px] font-semibold" style={{ color: T.muted }}>LLM Evaluations scorers</p>
            <div className="grid gap-x-4 gap-y-1 sm:grid-cols-2">{scorers.map(box)}</div></>}
        </fieldset>
        <label className={label}>Add reviewed turns to a dataset
          <select className={field} style={{ borderColor: T.border }} value={f.dataset_id} onChange={(e) => setF((x) => ({ ...x, dataset_id: e.target.value }))}>
            <option value="">No dataset</option>
            {(ds.data?.datasets ?? []).filter((d) => !d.builtin).map((d) => <option key={d.id} value={String(d.id)}>{d.name}</option>)}
          </select></label>
        <p className="-mt-2 text-[12px]" style={{ color: T.muted }}>Needs captured text. A turn reviewed as healthy keeps its reply as the expected answer; any other keeps its prompt only.</p>
        <fieldset><legend className="mb-1 text-[12px] font-semibold">Feed the queue every hour with the last day&apos;s turns that are</legend>
          <div className="flex flex-wrap gap-x-4 gap-y-1">{meta.feed_kinds.map((k) => (
            <label key={k} className="flex items-center gap-1.5 text-[12.5px]"><input type="checkbox" className={focusRing} checked={f.auto_feed.includes(k)} onChange={(e) => toggle('auto_feed', k, e.target.checked)} /> {FEED_LABEL[k]}</label>))}</div>
        </fieldset>
        <div className="flex items-center gap-2">
          <button type="submit" className={`${primary} w-fit`} style={{ background: T.base }} disabled={save.isPending || !f.name.trim() || !f.score_configs.length}>{queue ? 'Save' : 'Create queue'}</button>
          {queue && !queue.general && <button type="button" className={btn} style={{ borderColor: T.border, color: T.danger }} disabled={del.isPending}
            onClick={async () => { if (await confirmDialog({ message: `Delete the queue ${queue.name}? Its turns move to General.`, danger: true, confirmLabel: 'Delete' })) del.mutate(); }}>Delete queue</button>}
        </div>
      </form>
    </RightSlidePanel>
  );
}

function Queue({ queueId, setQueueId, toDataset }: { queueId: number | null; setQueueId: (id: number | null) => void; toDataset: (t: Turn) => void }) {
  const qc = useQueryClient();
  const [status, setStatus] = useState<'queued' | 'reviewed'>('queued');
  const [edit, setEdit] = useState<{ queue: ReviewQueue | null; n: number } | null>(null);
  const meta = useQuery({ queryKey: QK.queues, queryFn: getQueues });
  const current = meta.data?.queues.find((x) => x.id === queueId) ?? meta.data?.queues[0];
  const q = useQuery({ queryKey: QK.review(status, current?.id), queryFn: () => getReview(status, current?.id), enabled: !!current });
  const done = () => { qc.invalidateQueries({ queryKey: ['ai-obs', 'review'] }); qc.invalidateQueries({ queryKey: QK.queues }); };
  const canEdit = !!meta.data?.can_edit;
  return (
    <Box title="Review queues" sub={current ? `${current.queued} to review, ${current.reviewed} reviewed${current.auto_feed.length ? ` · fed hourly with ${current.auto_feed.map((k) => FEED_LABEL[k].toLowerCase()).join(', ')}` : ''}` : 'Turns sent for a human look, from a session or from the list above'}
      right={(
        <div className="flex flex-wrap items-center gap-2">
          <select value={String(current?.id ?? '')} onChange={(e) => setQueueId(Number(e.target.value))} aria-label="Review queue" data-obs-queue-picker
            className={`rounded-md border bg-white px-2 py-1 text-[12.5px] ${focusRing}`} style={{ borderColor: T.border }}>
            {(meta.data?.queues ?? []).map((x) => <option key={x.id} value={String(x.id)}>{x.name} ({x.queued})</option>)}
          </select>
          {canEdit && current && <button type="button" className={btn} style={{ borderColor: T.border }} onClick={() => setEdit({ queue: current, n: Date.now() })}>Edit</button>}
          {canEdit && <button type="button" className={btn} style={{ borderColor: T.border }} onClick={() => setEdit({ queue: null, n: Date.now() })}><Plus size={12} className="mr-0.5 inline" aria-hidden />New queue</button>}
          <Segmented label="Status" value={status} options={[{ value: 'queued', label: 'To review' }, { value: 'reviewed', label: 'Reviewed' }] as const} onChange={setStatus} />
        </div>
      )}>
      {meta.isLoading || q.isLoading ? <Loading what="the review queue" /> : meta.isError || q.isError || !q.data ? <Failed message="Could not load the review queue." onRetry={() => { meta.refetch(); q.refetch(); }} /> : q.data.rows.length === 0 ? (
        <Empty title={status === 'queued' ? 'Nothing to review' : 'Nothing reviewed yet'}>{status === 'queued' ? 'Send a turn or a whole session to review, or let the queue feed itself from Discovery.' : ''}</Empty>
      ) : (
        <div className="overflow-x-auto">
          <table className={`w-full ${DENSE}`}>
            <thead><tr><th className={TH}>Turn</th><th className={TH}>Source</th><th className={`${TH} text-right`}>Duration</th><th className={`${TH} text-right`}>Cost</th><th className={TH}>{status === 'queued' ? 'Review' : 'Result'}</th><th className={TH} /></tr></thead>
            <tbody>{q.data.rows.map((t) => (
              <tr key={String(t.id)} className="border-t" style={{ borderColor: T.line }}>
                <td className={TD}><Link href={`/ai/observability/sessions/${t.session_id}`} className="font-semibold hover:underline" style={{ color: T.base }}>{when(t.started_at)}</Link>
                  <span className="block text-[11px]" style={{ color: T.muted }}>{t.model ?? ''}</span></td>
                <td className={TD}>{t.source ?? '—'}</td>
                <td className={`${TD} text-right tabular-nums`}>{ms(t.duration_ms)}</td>
                <td className={`${TD} text-right tabular-nums`}>{usd(t.cost_usd)}</td>
                <td className={TD}>{status === 'queued' ? (q.data.can_edit ? <ReviewForm turn={t} configs={q.data.configs} onDone={done} /> : 'Waiting') : <ReviewResult t={t} configs={q.data.configs} />}</td>
                <td className={`${TD} text-right`}>{q.data.can_edit && t.has_content && !current?.dataset_id && <button type="button" className={btn} style={{ borderColor: T.border }} onClick={() => toDataset(t)}>Add to dataset</button>}</td>
              </tr>))}</tbody>
          </table>
        </div>
      )}
      {edit && meta.data && <QueuePanel key={edit.n} queue={edit.queue} meta={meta.data} onClose={() => setEdit(null)}
        onSaved={(id) => { setEdit(null); setQueueId(id); done(); }} />}
    </Box>
  );
}

function Discovery({ range, filters, kind, setKind, queue, toDataset }: { range: Range; filters: Filters; kind: FeedKind | ''; setKind: (k: FeedKind | '') => void; queue: ReviewQueue | undefined; toDataset: (t: Turn) => void }) {
  const qc = useQueryClient();
  const [rng, setRng] = useState<Range>(range === '1h' || range === '24h' ? '7d' : range);
  const q = useQuery({ queryKey: QK.discovery(rng, kind, filters), queryFn: () => getDiscovery(rng, kind || null, filters) });
  const note = useReadingNote(filters);
  const send = useMutation({ mutationFn: (id: number) => reviewTurn(id, { action: 'queue', queue_id: queue?.id ?? null }), onSuccess: () => qc.invalidateQueries({ queryKey: ['ai-obs'] }),
    onError: (e) => alertDialog(errText(e)) });
  const d = q.data;
  return (
    <Box title="Turns worth a look" sub={d ? `Failed, slower than ${ms(d.thresholds.slow_ms)}, ${d.thresholds.expensive_usd != null ? `costing ${usd(d.thresholds.expensive_usd)} or more, ` : ''}with rule hits or a failed evaluation · ${d.total} found` : undefined}
      right={(
        <div className="flex flex-wrap items-center gap-2">
          <select value={kind} onChange={(e) => setKind(e.target.value as FeedKind | '')} aria-label="Reason" data-obs-discovery-kind
            className={`rounded-md border bg-white px-2 py-1 text-[12.5px] ${focusRing}`} style={{ borderColor: T.border }}>
            <option value="">Every reason</option>
            {(Object.keys(FEED_LABEL) as FeedKind[]).map((k) => <option key={k} value={k}>{FEED_LABEL[k]}</option>)}
          </select>
          <Segmented label="Range" value={rng} options={[{ value: '24h', label: '24 h' }, { value: '7d', label: '7 days' }, { value: '30d', label: '30 days' }] as const} onChange={setRng} />
        </div>
      )}>
      {q.isLoading ? <Loading what="turns" /> : q.isError || !d ? <Failed message="Could not load the turns." onRetry={() => q.refetch()} /> : d.rows.length === 0 && note && !kind ? <StillReading note={note} /> : d.rows.length === 0 ? (
        <Empty title="Nothing unhealthy">{kind ? `No turns with this reason (${FEED_LABEL[kind].toLowerCase()}) in this range.` : 'No failed, slow, expensive or rule-breaking turns in this range.'}</Empty>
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
                    : <button type="button" className={btn} style={{ borderColor: T.border }} disabled={send.isPending} title={queue ? `Adds it to the ${queue.name} queue` : undefined}
                      onClick={() => send.mutate(Number(t.id))}>Send to review</button>}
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
        <Empty title="No eval jobs">Pick a judge model and scorers to score a share of new answers every hour.</Empty>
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

/** Live scoring needs a judge (an AI model connection) and a scoring job: until a job exists only this note shows,
 *  naming what is missing, instead of an empty quality chart and job table. */
function ScoringOff() {
  const q = useQuery({ queryKey: QK.jobs, queryFn: getJobs });
  const [open, setOpen] = useState(0);
  if (q.isLoading || q.isError || !q.data) return null;
  const noJudge = q.data.connections.length === 0;
  const link = 'font-semibold hover:underline';
  return (
    <Box title="Automatic scoring is off" sub="An AI judge can score a share of new answers every hour, within a daily cost cap" data-obs-scoring-off="">
      <p className="px-4 py-3 text-[12.5px]" style={{ color: T.ink2 }}>
        {noJudge ? <>No judge is set up: connect a model to act as the judge in{' '}
          <Link href="/ai/gateway?tab=providers" className={link} style={{ color: T.base }}>AI gateway → Providers</Link>, then create a scoring job here.</>
          : <>No scoring job yet: pick a judge model and the <Link href="/ai/evaluations/scorers" className={link} style={{ color: T.base }}>scorers</Link> to use.</>}
        {' '}Only answers whose text was kept can be scored.
        {!noJudge && q.data.can_edit && <button type="button" className={`${primary} ml-2`} style={{ background: T.base }} onClick={() => setOpen(Date.now())}>
          <Plus size={14} aria-hidden /> Set up scoring</button>}
      </p>
      {open > 0 && <JobPanel key={open} job={null} open onClose={() => setOpen(0)} />}
    </Box>
  );
}

export function ReviewTab({ range, filters }: { range: Range; filters: Filters }) {
  const [turn, setTurn] = useState<Turn | null>(null);
  const [queueId, setQueueId] = useState<number | null>(null);
  const [kind, setKind] = useState<FeedKind | ''>('');
  const disc = useRef<HTMLDivElement>(null);
  const queues = useQuery({ queryKey: QK.queues, queryFn: getQueues });
  const jobs = useQuery({ queryKey: QK.jobs, queryFn: getJobs });
  const queue = queues.data?.queues.find((x) => x.id === queueId) ?? queues.data?.queues[0];
  const showFailing = () => { setKind('evaluation'); disc.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }); };
  return (
    <div className="flex flex-col gap-3">
      <div ref={disc} className="scroll-mt-2"><Discovery range={range} filters={filters} kind={kind} setKind={setKind} queue={queue} toDataset={setTurn} /></div>
      <Queue queueId={queueId} setQueueId={setQueueId} toDataset={setTurn} />
      {jobs.data?.jobs.length ? <><QualityTrend showFailing={showFailing} /><Jobs /></> : <ScoringOff />}
      <DatasetPanel turn={turn} onClose={() => setTurn(null)} />
    </div>
  );
}
