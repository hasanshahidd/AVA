'use client';

/** Session detail header actions: send every turn of the session to a review queue, and evaluate the session now
 *  with an online eval job's judge and scorers (or one scorer), within the job's daily cost cap. The run is queued;
 *  the page refreshes the turns' scores until every turn sent is scored. */
import { useEffect, useState } from 'react';
import Link from 'next/link';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Gauge, ListChecks } from 'lucide-react';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { T, focusRing, utc } from '@/lib/interactive/tokens';
import { alertDialog } from '../../helpdesk/_confirm';
import { QK, errText, evaluateSession, getJobs, getQueues, sessionToReview, type SessionDetail } from './_api';
import { Empty, Failed, Loading, btn, input, label, primary, usd } from './_ui';

const POLL_MS = 3000;
const POLL_FOR_MS = 3 * 60 * 1000;
const TEXT_OFF = 'Text capture was off for this session, so there is no prompt or reply for a judge to read. Turn on keeping chat text in AI Observability > Settings to evaluate new sessions.';

function ReviewPanel({ sid, onClose }: { sid: string; onClose: () => void }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: QK.queues, queryFn: getQueues });
  const [queue, setQueue] = useState('');
  const picked = queue || String(q.data?.queues[0]?.id ?? '');
  const send = useMutation({
    mutationFn: () => sessionToReview(sid, Number(picked)),
    onSuccess: async (r) => {
      qc.invalidateQueries({ queryKey: ['ai-obs'] });
      onClose();
      await alertDialog(`${r.queued} turn${r.queued === 1 ? '' : 's'} added to ${r.queue}${r.skipped ? `; ${r.skipped} already in review were left as they are` : ''}.`, 'Review queue');
    },
  });
  return (
    <RightSlidePanel isOpen onClose={onClose} title="Send the session to review" subtitle="Every turn not in review yet joins the queue">
      {q.isLoading ? <Loading what="the review queues" /> : q.isError || !q.data ? <Failed message="Could not load the review queues." onRetry={() => q.refetch()} /> : (
        <form className="flex flex-col gap-3" onSubmit={(e) => { e.preventDefault(); send.mutate(); }}>
          {send.isError && <Failed message={errText(send.error, 'send turns to review')} />}
          <label className={label}>Queue
            <select value={picked} onChange={(e) => setQueue(e.target.value)} className={`${input} ${focusRing}`} style={{ borderColor: T.border }}>
              {q.data.queues.map((x) => <option key={x.id} value={String(x.id)}>{x.name} ({x.queued} to review)</option>)}
            </select>
          </label>
          <p className="text-[12px]" style={{ color: T.muted }}>Turns already queued or reviewed, in any queue, are skipped. Queues are managed in Review &amp; discovery.</p>
          <button type="submit" className={`${primary} w-fit`} style={{ background: T.base }} disabled={send.isPending || !picked}>Send to review</button>
        </form>
      )}
    </RightSlidePanel>
  );
}

function EvaluatePanel({ sid, onClose, onQueued }: { sid: string; onClose: () => void; onQueued: (turns: number) => void }) {
  const q = useQuery({ queryKey: QK.jobs, queryFn: getJobs });
  const [job, setJob] = useState('');
  const [scorer, setScorer] = useState('');
  const jobs = q.data?.jobs ?? [];
  const picked = jobs.find((j) => String(j.id) === (job || String(jobs[0]?.id ?? '')));
  const run = useMutation({
    mutationFn: () => evaluateSession(sid, picked!.id, scorer || null),
    onSuccess: (r) => { onQueued(r.turns); onClose(); },
  });
  return (
    <RightSlidePanel isOpen onClose={onClose} title="Evaluate the session" subtitle="Scores its turns that have captured text now, with an online eval job's judge">
      {q.isLoading ? <Loading what="the eval jobs" /> : q.isError || !q.data ? <Failed message="Could not load the eval jobs." onRetry={() => q.refetch()} /> : !jobs.length ? (
        <Empty title="No eval jobs">To score this PC&apos;s conversations, start a test in <Link href="/ai/evaluations/new?source=observability" className="font-semibold hover:underline" style={{ color: T.base }}>LLM evaluations → New test → Real usage: AI Observability</Link> and pick the PC.</Empty>
      ) : (
        <form className="flex flex-col gap-3" onSubmit={(e) => { e.preventDefault(); run.mutate(); }}>
          {run.isError && <Failed message={errText(run.error, 'evaluate this session')} />}
          <label className={label}>Eval job
            <select value={String(picked?.id ?? '')} onChange={(e) => setJob(e.target.value)} className={`${input} ${focusRing}`} style={{ borderColor: T.border }}>
              {jobs.map((j) => <option key={j.id} value={String(j.id)}>{j.name} · {j.judge_model}</option>)}
            </select>
          </label>
          <label className={label}>Scorers
            <select value={scorer} onChange={(e) => setScorer(e.target.value)} className={`${input} ${focusRing}`} style={{ borderColor: T.border }}>
              <option value="">The job&apos;s scorers ({picked?.scorers.length ?? 0})</option>
              {q.data.scorers.map((s) => <option key={s.key} value={s.key}>Only {s.name}</option>)}
            </select>
          </label>
          {picked && <p className="text-[12px]" style={{ color: T.muted }}>Up to {picked.max_turns_per_run} turns. Spent today {usd(picked.spent_today_usd)} of {usd(picked.max_usd_per_day)}; the run stops at the cap, and all jobs together stop at the AI evaluations cost limit.</p>}
          <p className="rounded-md border px-2.5 py-1.5 text-[12px]" style={{ borderColor: '#FDE68A', background: '#FFFBEB', color: '#92400E' }} role="note">
            The captured prompts and replies of this session are sent to the judge model&apos;s provider.</p>
          <button type="submit" className={`${primary} w-fit`} style={{ background: T.base }} disabled={run.isPending || !picked}>Evaluate</button>
        </form>
      )}
    </RightSlidePanel>
  );
}

export function SessionActions({ d, sid }: { d: SessionDetail; sid: string }) {
  const qc = useQueryClient();
  const [panel, setPanel] = useState<'review' | 'evaluate' | null>(null);
  const [pending, setPending] = useState<{ since: number; turns: number } | null>(null);
  const hasText = d.turns.some((t) => t.has_content);
  const scored = pending ? d.turns.filter((t) => t.evaluation && (utc(t.evaluation.at)?.getTime() ?? 0) >= pending.since).length : 0;
  const done = !!pending && scored >= pending.turns;
  useEffect(() => {
    if (!pending || done) return undefined;
    const tick = setInterval(() => {
      if (Date.now() - pending.since > POLL_FOR_MS) { clearInterval(tick); return; }
      qc.invalidateQueries({ queryKey: QK.session(sid) });
    }, POLL_MS);
    return () => clearInterval(tick);
  }, [pending, done, qc, sid]);
  return (
    <>
      {pending && (
        <span className="self-center text-[12px] tabular-nums" style={{ color: done ? T.success : T.muted }} role="status" data-obs-evaluating>
          {done ? `Evaluated ${scored} turn${scored === 1 ? '' : 's'}` : `Evaluating: ${scored} of ${pending.turns} turns scored`}
        </span>
      )}
      <button type="button" className={btn} style={{ borderColor: T.border }} onClick={() => setPanel('review')}>
        <ListChecks size={13} className="mr-1 inline" aria-hidden />Send to review</button>
      <span title={hasText ? undefined : TEXT_OFF} className="inline-flex">
        <button type="button" className={btn} style={{ borderColor: T.border }} disabled={!hasText || (!!pending && !done)} onClick={() => setPanel('evaluate')}>
          <Gauge size={13} className="mr-1 inline" aria-hidden />Evaluate session</button>
      </span>
      {panel === 'review' && <ReviewPanel sid={sid} onClose={() => setPanel(null)} />}
      {panel === 'evaluate' && <EvaluatePanel sid={sid} onClose={() => setPanel(null)} onQueued={(turns) => setPending({ since: Date.now() - 5000, turns })} />}
    </>
  );
}
