'use client';

// One run: status, trigger data and the step-by-step trace (each node, the edge it took, its output or error).
import React from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { CheckCircle2, Clock, FlaskConical, Lightbulb, Loader2, RotateCcw, SkipForward, Square, X, XCircle } from 'lucide-react';
import { useToast } from '@/components/ui';
import { STATUS_TONE, workflowsApi, wfError, type RunDetail as RunDetailT } from '@/lib/workflowsApi';
import { btnRow, fmtWhen } from '../../reports/shared';

export function StatusChip({ status }: { status: string }) {
  return (
    <span className="inline-flex items-center rounded-full px-2 py-0.5 text-[11px] font-semibold capitalize"
      style={{ color: STATUS_TONE[status] ?? 'var(--color-muted)', background: 'var(--color-subtle)' }}>
      {status}
    </span>
  );
}

const fmtDur = (ms: number) => (ms < 1000 ? `${Math.max(0, Math.round(ms))} ms` : ms < 60000 ? `${(ms / 1000).toFixed(1)} s`
  : ms < 3600000 ? `${Math.round(ms / 60000)} min` : ms < 86400000 ? `${(ms / 3600000).toFixed(1)} h` : `${(ms / 86400000).toFixed(1)} d`);
const ts = (iso: string | null) => (iso ? Date.parse(iso.endsWith('Z') || iso.includes('+') ? iso : `${iso}Z`) : NaN);

/** Each step as a bar on a shared time axis: where the run spent its time (a 2-day wait vs a 1 s action). */
function Timeline({ steps }: { steps: RunDetailT['steps'] }) {
  const now = Date.now();
  const spans = steps.map((s) => {
    const a = ts(s.started_at);
    const b = s.finished_at ? ts(s.finished_at) : now;
    return { s, a, b: Number.isFinite(b) ? Math.max(b, a) : a };
  }).filter((x) => Number.isFinite(x.a));
  if (!spans.length) return <p className="text-sm text-[var(--color-muted)]">No steps yet.</p>;
  const t0 = Math.min(...spans.map((x) => x.a));
  const total = Math.max(1, Math.max(...spans.map((x) => x.b)) - t0);
  const COLOR: Record<string, string> = { completed: 'var(--color-success)', failed: 'var(--color-danger)', waiting: 'var(--color-warning)' };
  return (
    <div>
      <div className="mb-1 flex justify-between text-[11px] text-[var(--color-muted)]"><span>start</span><span>{fmtDur(total)}</span></div>
      <ol className="space-y-1.5">
        {spans.map(({ s, a, b }) => {
          const left = ((a - t0) / total) * 100;
          const width = Math.max(0.8, ((b - a) / total) * 100);
          return (
            <li key={s.id} className="grid grid-cols-[140px_1fr_64px] items-center gap-2 text-xs" title={`${s.label || s.node_id}: ${s.status}, ${fmtDur(b - a)}`}>
              <span className="truncate text-[var(--color-text)]">{s.label || s.node_id}</span>
              <span className="relative h-3 rounded bg-[var(--color-subtle)]">
                <span className="absolute top-0 h-3 rounded" style={{ left: `${left}%`, width: `${Math.min(width, 100 - left)}%`,
                  background: COLOR[s.status] ?? 'var(--color-muted)', opacity: s.status === 'waiting' ? 0.6 : 1 }} />
              </span>
              <span className="text-right tabular-nums text-[var(--color-muted)]">{s.status === 'waiting' ? 'waiting' : fmtDur(b - a)}</span>
            </li>
          );
        })}
      </ol>
      <p className="mt-2 text-[11px] text-[var(--color-muted)]">Green finished · red failed · amber still waiting. Hover a bar for details.</p>
    </div>
  );
}

const STEP_ICON: Record<string, React.ReactNode> = {
  completed: <CheckCircle2 size={15} style={{ color: 'var(--color-success)' }} />,
  failed: <XCircle size={15} style={{ color: 'var(--color-danger)' }} />,
  waiting: <Clock size={15} style={{ color: 'var(--color-warning)' }} />,
};

export default function RunDetail({ runId, onClose }: { runId: number; onClose: () => void }) {
  const qc = useQueryClient();
  const { toast } = useToast();
  const { data: run, isLoading } = useQuery({
    queryKey: ['wf-run', runId],
    queryFn: () => workflowsApi.runDetail(runId),
    refetchInterval: (q) => (['completed', 'failed', 'cancelled'].includes(q.state.data?.status ?? '') ? false : 3000),
  });

  const [busy, setBusy] = React.useState<'retry' | 'skip' | null>(null);
  const [view, setView] = React.useState<'steps' | 'timeline'>('steps');
  const resume = async (skip: boolean) => {
    setBusy(skip ? 'skip' : 'retry');
    try {
      await workflowsApi.resumeRun(runId, skip);
      toast({ title: skip ? 'Skipped the failed step' : 'Retrying the failed step', type: 'success' });
      qc.invalidateQueries({ queryKey: ['wf-run', runId] });
      qc.invalidateQueries({ queryKey: ['wf-runs'] });
    } catch (e) {
      toast({ title: 'Could not resume the run', message: wfError(e), type: 'error' });
    } finally {
      setBusy(null);
    }
  };

  const cancel = async () => {
    try {
      await workflowsApi.cancelRun(runId);
      qc.invalidateQueries({ queryKey: ['wf-run', runId] });
      qc.invalidateQueries({ queryKey: ['wf-runs'] });
    } catch (e) {
      toast({ title: 'Could not cancel', message: wfError(e), type: 'error' });
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-[var(--color-overlay)]" onClick={onClose}>
      <aside className="h-full w-full max-w-xl overflow-y-auto bg-[var(--color-surface)] p-5 shadow-xl" onClick={(e) => e.stopPropagation()}>
        <div className="mb-4 flex items-start justify-between gap-3">
          <div>
            <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wide text-[var(--color-muted)]">
              Run #{runId}
              {run?.dry_run && (
                <span className="inline-flex items-center gap-1 rounded-full bg-[var(--color-subtle)] px-2 py-0.5 normal-case tracking-normal"
                  title="Simulation: no action really ran and nobody was notified">
                  <FlaskConical size={11} /> Simulation
                </span>
              )}
            </div>
            <h2 className="text-lg font-semibold text-[var(--color-text)]">{run?.workflow_name ?? '…'}</h2>
          </div>
          <button className={btnRow} onClick={onClose} aria-label="Close"><X size={14} /></button>
        </div>
        {isLoading || !run ? (
          <div className="flex items-center gap-2 text-sm text-[var(--color-muted)]"><Loader2 size={16} className="animate-spin" /> Loading…</div>
        ) : (
          <>
            <div className="mb-4 grid grid-cols-2 gap-2 text-sm">
              <div>Status: <StatusChip status={run.status} /></div>
              <div>Trigger: <b>{run.event_name ?? run.trigger_type}</b></div>
              <div>Started: {fmtWhen(run.created_at)}</div>
              <div>Finished: {fmtWhen(run.finished_at)}</div>
              {run.resume_at && <div className="col-span-2">Resumes: {fmtWhen(run.resume_at)}</div>}
            </div>
            {run.error && (
              <div className="mb-4 rounded-lg border border-[var(--color-danger)] bg-[var(--color-danger-soft)] p-3 text-sm text-[var(--color-danger)]">{run.error}</div>
            )}
            {run.status === 'failed' && <WhyFailed runId={run.id} />}
            {run.status === 'failed' && run.steps.some((s) => s.status === 'failed') && (
              <div className="mb-4 flex flex-wrap items-center gap-2">
                <button className={btnRow} onClick={() => resume(false)} disabled={busy !== null}
                  title="Run the failed step again, then carry on">
                  {busy === 'retry' ? <Loader2 size={12} className="animate-spin" /> : <RotateCcw size={12} />} Retry failed step
                </button>
                <button className={btnRow} onClick={() => resume(true)} disabled={busy !== null}
                  title="Leave the failed step as it is and continue with the next one">
                  {busy === 'skip' ? <Loader2 size={12} className="animate-spin" /> : <SkipForward size={12} />} Skip it and continue
                </button>
              </div>
            )}
            {['queued', 'running', 'waiting'].includes(run.status) && (
              <button className={`${btnRow} mb-4`} onClick={cancel}><Square size={12} /> Cancel run</button>
            )}
            <div className="mb-2 flex items-center gap-2">
              <h3 className="text-sm font-semibold text-[var(--color-text)]">Steps</h3>
              <div role="tablist" className="ml-auto flex rounded-lg border border-[var(--color-border)] p-0.5 text-xs">
                {(['steps', 'timeline'] as const).map((v) => (
                  <button key={v} role="tab" aria-selected={view === v} onClick={() => setView(v)}
                    className="rounded-md px-2 py-0.5 capitalize" style={view === v ? { background: 'var(--color-subtle)', fontWeight: 600 } : undefined}>
                    {v === 'steps' ? 'Details' : 'Timeline'}
                  </button>
                ))}
              </div>
            </div>
            {view === 'timeline' ? <Timeline steps={run.steps} /> : (
            <ol className="space-y-2">
              {run.steps.map((s) => (
                <li key={s.id} className="rounded-lg border border-[var(--color-border)] p-3">
                  <div className="flex items-center gap-2 text-sm">
                    {STEP_ICON[s.status]}
                    <span className="font-medium text-[var(--color-text)]">{s.label || s.node_id}</span>
                    <span className="text-xs text-[var(--color-muted)]">{s.node_type}</span>
                    {s.edge ? <span className="ml-auto rounded bg-[var(--color-subtle)] px-1.5 text-[11px]">→ {s.edge}</span> : null}
                  </div>
                  {s.error && <div className="mt-1 text-xs text-[var(--color-danger)]">{s.error}</div>}
                  {(() => {
                    const o = (s.output ?? {}) as Record<string, unknown>;
                    return s.status === 'waiting' && 'attempt' in o ? (
                      <div className="mt-1 text-xs text-[var(--color-warning)]">
                        Attempt {String(o.attempt)} of {String(o.of)} failed: {String(o.last_error)}. Retrying in {String(o.retry_in_minutes)} min.
                      </div>
                    ) : null;
                  })()}
                  {s.output != null && (
                    <pre className="mt-2 max-h-40 overflow-auto rounded bg-[var(--color-subtle)] p-2 text-[11px] text-[var(--color-text)]">
                      {JSON.stringify(s.output, null, 2)}
                    </pre>
                  )}
                </li>
              ))}
              {run.steps.length === 0 && <li className="text-sm text-[var(--color-muted)]">No steps yet.</li>}
            </ol>
            )}
            <h3 className="mb-2 mt-5 text-sm font-semibold text-[var(--color-text)]">Trigger data</h3>
            <pre className="max-h-60 overflow-auto rounded bg-[var(--color-subtle)] p-2 text-[11px] text-[var(--color-text)]">
              {JSON.stringify(run.payload, null, 2)}
            </pre>
          </>
        )}
      </aside>
    </div>
  );
}


/** "Why did this fail?" Cause and fix steps come from CAIVA's own rules; AI (if configured) only rewords them. */
function WhyFailed({ runId }: { runId: number }) {
  const [open, setOpen] = React.useState(false);
  const { data, isLoading, error } = useQuery({ queryKey: ['wf-explain', runId], queryFn: () => workflowsApi.explainRun(runId),
    enabled: open, staleTime: 5 * 60000 });
  if (!open) {
    return (
      <button className={`${btnRow} mb-3`} onClick={() => setOpen(true)} title="Explain in plain words why this run failed and what to do">
        <Lightbulb size={12} /> Explain this failure
      </button>
    );
  }
  return (
    <div className="mb-4 rounded-lg border border-[var(--color-border)] bg-[var(--color-subtle)] p-3 text-sm" aria-live="polite">
      {isLoading ? (
        <span className="flex items-center gap-2 text-[var(--color-muted)]"><Loader2 size={14} className="animate-spin" /> Looking at the failure…</span>
      ) : error || !data ? (
        <span className="text-[var(--color-danger)]">Could not explain this run: {wfError(error)}</span>
      ) : (
        <>
          <div className="flex items-center gap-2 font-semibold text-[var(--color-text)]">
            <Lightbulb size={15} /> {data.headline}
            {data.ai_used && <span className="ml-auto rounded bg-[var(--color-surface)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--color-muted)]" title="Wording by AI; the cause and the steps come from CAIVA's own checks">AI-worded</span>}
          </div>
          {data.failed_step && <div className="mt-0.5 text-xs text-[var(--color-muted)]">Failed at: {data.failed_step.label ?? data.failed_step.node_id}</div>}
          <p className="mt-2 text-[var(--color-text)]">{data.why}</p>
          <div className="mt-2 text-xs font-semibold uppercase tracking-wide text-[var(--color-muted)]">What to do</div>
          <ol className="mt-1 list-decimal space-y-0.5 pl-5 text-[var(--color-text)]">{data.steps.map((s, i) => <li key={i}>{s}</li>)}</ol>
        </>
      )}
    </div>
  );
}
