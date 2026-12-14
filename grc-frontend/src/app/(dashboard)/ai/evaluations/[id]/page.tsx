'use client';

/** One test's results: a summary (result, pass rate, each scorer's average against its pass mark, failed answers,
 *  cost, what was tested: the model, or for real usage the source and the models that answered), the model's earlier
 *  tests when it has two or more, then the answers. An AI Observability test lists its conversations (one row each,
 *  a row opens that conversation's prompts); other tests list every question and answer as a chat with its scores,
 *  failed answers first, and admins mark failed answers good or bad with a reason. Gateway answers link back to their
 *  AI gateway request. Cancel, resume, run again, export (PDF / JSON evidence), delete. */
import { useEffect, useRef, useState, type ReactNode } from 'react';
import Link from 'next/link';
import { useParams, useRouter } from 'next/navigation';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { Ban, Download, PencilLine, Play, RotateCw, Trash2 } from 'lucide-react';
import { OneWindow } from '@/components/interactive/OneWindow';
import { BrandLogo } from '@/components/ui/BrandLogo';
import { focusRing, T } from '@/lib/interactive/tokens';
import { ConfirmHost, confirmDialog } from '../../../helpdesk/_confirm';
import { ACTIVE, api, download, errText, KEYS, pct, score, usd, when, type ExperimentFull, type ResultQuery } from '../_api';
import { Box, BTN, EvalHeader, Failed, GateChip, INPUT, Loading, Progress, StatusChip } from '../_ui';
import { kindLabel, modelsText, SourceMark, sourceText } from '../_real';
import { Item, mark } from '../_answer';
import { ConversationTable } from '../_conversations';

// a deploy restarts the server for ~20-30 s: keep retrying (and keep what is on screen) before showing an error
const RESTART_RETRIES = 10;
const RESTART_RETRY_MS = 3000;

const PAGE = 50;
const SHOW = [['all', 'All answers'], ['failed', 'Failed only'], ['error', 'Errors'], ['reviewed', 'Marked by a person']] as const;

function Stat({ label, children, sub }: { label: string; children: ReactNode; sub?: ReactNode }) {
  return (
    <div className="min-w-0 rounded-lg border bg-white px-3 py-2" style={{ borderColor: T.border }}>
      <div className="text-[10.5px] font-semibold uppercase tracking-[.04em]" style={{ color: T.muted }}>{label}</div>
      <div className="mt-0.5 text-[16px] font-bold leading-tight" style={{ color: T.text }}>{children}</div>
      {sub && <div className="mt-0.5 text-[11px]" style={{ color: T.muted }}>{sub}</div>}
    </div>
  );
}


/** Each scorer's average against its pass mark. */
function ScorerSummary({ e }: { e: ExperimentFull }) {
  return (
    <ul className="m-0 grid list-none gap-2 p-0 sm:grid-cols-2 xl:grid-cols-3" data-ai-eval-metrics="">
      {e.scorers.map((s) => {
        const m = e.summary[s.key];
        const color = !m || m.pass == null ? T.faint : m.pass ? T.success : T.danger;
        return (
          <li key={s.key} className="rounded-lg border bg-white px-3 py-2" style={{ borderColor: T.border }}>
            <div className="flex items-center justify-between gap-2 text-[12.5px]">
              <b style={{ color: T.text }}>{s.name}</b>
              <span className="font-semibold tabular-nums" style={{ color }}>{m?.score_type && m.score_type !== 'numeric' && m.mean != null ? `${Math.round(m.mean * 100)}%` : score(m?.mean)}</span>
            </div>
            <div className="relative mt-1 h-1.5 rounded-full" style={{ background: T.track }} aria-hidden>
              {m?.mean != null && <div className="h-full rounded-full" style={{ width: `${m.mean * 100}%`, background: color }} />}
              <div className="absolute -top-0.5 h-2.5 w-[2px]" style={{ left: `calc(${s.threshold * 100}% - 1px)`, background: T.text }} />
            </div>
            <div className="mt-1 text-[11px]" style={{ color: T.muted }}>
              Pass mark {mark(s)} · {m ? <>{m.passed} passed · <span style={{ color: m.failed ? T.danger : undefined }}>{m.failed} failed</span>{m.errors ? ` · ${m.errors} not scored` : ''}</> : 'not scored yet'}
            </div>
          </li>
        );
      })}
    </ul>
  );
}

/** The model's earlier completed tests (shown only when there are 2 or more). */
function ModelHistory({ model }: { model: string }) {
  const q = useQuery({ queryKey: [...KEYS.perf, 365, model], queryFn: () => api.perf(365, model) });
  const pts = (q.data?.points ?? []).filter((p) => p.pass_rate != null);
  if (pts.length < 2) return null;
  const data = pts.map((p) => ({ t: new Date(/(Z|[+-]\d\d:?\d\d)$/i.test(p.completed_at ?? '') ? p.completed_at! : `${p.completed_at}Z`).getTime(), v: p.pass_rate, name: p.name }));
  return (
    <Box title={`${model}: pass rate over its tests`} sub={`${pts.length} completed tests of this model in the last year.`} data-ai-eval-history="">
      <div className="h-[160px] w-full px-2 pt-2">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={data} margin={{ top: 6, right: 16, bottom: 0, left: -8 }}>
            <CartesianGrid strokeDasharray="3 3" stroke={T.border} />
            <XAxis dataKey="t" type="number" scale="time" domain={['dataMin', 'dataMax']} tick={{ fontSize: 11, fill: T.muted }}
              tickFormatter={(t: number) => new Date(t).toLocaleDateString(undefined, { day: '2-digit', month: 'short' })} />
            <YAxis domain={[0, 1]} tick={{ fontSize: 11, fill: T.muted }} tickFormatter={(v: number) => `${Math.round(v * 100)}%`} width={44} />
            <Tooltip labelFormatter={(t) => new Date(Number(t)).toLocaleString()} formatter={(v) => (typeof v === 'number' ? `${(v * 100).toFixed(1)}%` : String(v))} />
            <Line dataKey="v" name="Pass rate" stroke={T.base} strokeWidth={2} dot={{ r: 3 }} isAnimationActive={false} />
          </LineChart>
        </ResponsiveContainer>
      </div>
    </Box>
  );
}

export default function TestResultsPage() {
  const id = Number(useParams<{ id: string }>()?.id);
  const router = useRouter();
  const qc = useQueryClient();
  const [q, setQ] = useState<ResultQuery>({ filter: 'all', failed_first: true, offset: 0, limit: PAGE });
  const [busy, setBusy] = useState('');
  const [msg, setMsg] = useState<string | null>(null);
  const meta = useQuery({ queryKey: KEYS.meta, queryFn: api.meta });
  const exp = useQuery({
    queryKey: KEYS.exp(id), queryFn: () => api.exp(id), enabled: Number.isFinite(id),
    retry: RESTART_RETRIES, retryDelay: RESTART_RETRY_MS,
    refetchInterval: (x) => (x.state.data && ACTIVE.includes(x.state.data.status) ? 3000 : false),
  });
  const active = !!exp.data && ACTIVE.includes(exp.data.status);
  // the last answers land between the final poll and the finish: fetch the lists once more when the test stops
  const wasActive = useRef(false);
  useEffect(() => {
    if (wasActive.current && !active) qc.invalidateQueries({ queryKey: KEYS.results(id) });
    wasActive.current = active;
  }, [active, id, qc]);
  // an AI Observability test lists conversations (their own query), not single answers
  const obs = exp.data?.data_source === 'observability';
  const res = useQuery({
    queryKey: [...KEYS.results(id), q], queryFn: () => api.results(id, q),
    enabled: Number.isFinite(id) && !!exp.data && !obs, refetchInterval: active ? 3000 : false, retry: RESTART_RETRIES, retryDelay: RESTART_RETRY_MS,
  });
  const failedQ = useQuery({
    queryKey: [...KEYS.results(id), 'failed-count'], queryFn: () => api.results(id, { filter: 'failed', offset: 0, limit: 1 }),
    enabled: Number.isFinite(id), refetchInterval: active ? 3000 : false,
  });
  const canEdit = !!meta.data?.can_edit;
  const setFilter = (p: Partial<ResultQuery>) => setQ((x) => ({ ...x, ...p, offset: 0 }));

  const act = async (what: 'cancel' | 'resume' | 'rerun') => {
    setBusy(what); setMsg(null);
    try {
      const x = await api.act(id, what);
      qc.invalidateQueries({ queryKey: KEYS.list });
      if (what === 'rerun') router.push(`/ai/evaluations/${x.id}`);
      else { qc.setQueryData(KEYS.exp(id), x); qc.invalidateQueries({ queryKey: KEYS.results(id) }); }
    } catch (x) { setMsg(errText(x, `${what} this test`)); } finally { setBusy(''); }
  };
  const remove = async () => {
    const ok = await confirmDialog({ title: 'Delete this test?', danger: true, confirmLabel: 'Delete',
      message: `"${exp.data?.name}" and every answer and score are deleted.` });
    if (!ok) return;
    setBusy('delete');
    try { await api.remove(id); qc.invalidateQueries({ queryKey: KEYS.list }); router.push('/ai/evaluations?results=1'); }
    catch (x) { setMsg(errText(x, 'delete this test')); setBusy(''); }
  };
  const exportAs = async (format: 'json' | 'pdf') => {
    setBusy(format); setMsg(null);
    try { await download(id, format, exp.data?.name ?? 'test'); }
    catch (x) { setMsg(errText(x, 'export this test')); } finally { setBusy(''); }
  };

  if (!Number.isFinite(id)) return <Failed text="This is not a test address." />;
  if (exp.isError && !exp.data) return <Failed text={errText(exp.error, 'view this test')} retry={() => exp.refetch()} />;
  if (!exp.data) return <Loading what="the test" />;
  const e = exp.data;
  const real = !!e.data_source;
  const results = res.data?.results ?? [];
  const origins = res.data?.origins;
  const resumable = e.status === 'failed' || e.status === 'cancelled' || (e.status === 'completed' && e.errors > 0);
  const failed = failedQ.data?.total ?? 0;
  const total = res.data?.total ?? 0;

  return (
    <div className="flex min-h-0 flex-col" data-ai-eval-experiment={e.id}>
      <EvalHeader title={e.name}
        sub={<>{kindLabel(e)}{e.source === 'ci' ? ' · started by a CI pipeline' : e.created_by ? ` · started by ${e.created_by}` : ''} · {when(e.started_at ?? e.created_at)}</>}
        actions={(
          <>
            <button type="button" onClick={() => exportAs('pdf')} disabled={!!busy || active} className={BTN} style={{ borderColor: T.border, color: T.ink2 }} data-action="export-pdf"
              title="Evidence PDF"><Download size={14} aria-hidden /> {busy === 'pdf' ? 'Exporting…' : 'PDF'}</button>
            <button type="button" onClick={() => exportAs('json')} disabled={!!busy || active} className={BTN} style={{ borderColor: T.border, color: T.ink2 }} data-action="export-json">
              <Download size={14} aria-hidden /> {busy === 'json' ? 'Exporting…' : 'JSON'}</button>
            {canEdit && active && (
              <button type="button" onClick={() => act('cancel')} disabled={!!busy || e.cancel_requested} className={BTN} style={{ borderColor: T.danger, color: T.danger }} data-action="cancel">
                <Ban size={14} aria-hidden /> {e.cancel_requested ? 'Cancelling…' : 'Cancel'}</button>
            )}
            {canEdit && resumable && (
              <button type="button" onClick={() => act('resume')} disabled={!!busy} className={BTN} style={{ borderColor: T.base, color: T.base }} data-action="resume"
                title="Score the answers still missing, and the ones that hit an error, again"><Play size={14} aria-hidden /> Resume</button>
            )}
            {canEdit && !active && (
              <>
                <button type="button" onClick={() => act('rerun')} disabled={!!busy} className={BTN} style={{ borderColor: T.base, color: T.base }} data-action="rerun"><RotateCw size={14} aria-hidden /> Run again</button>
                <Link href={`/ai/evaluations/new?from=${e.id}`} className={BTN} style={{ borderColor: T.border, color: T.ink2 }} data-action="edit-copy"><PencilLine size={14} aria-hidden /> Change and run</Link>
                <button type="button" onClick={remove} disabled={!!busy} className={BTN} style={{ borderColor: T.border, color: T.danger }} data-action="delete" aria-label="Delete test"><Trash2 size={14} aria-hidden /></button>
              </>
            )}
          </>
        )} />
      <OneWindow className="pr-1">
        <div className="flex flex-col gap-3 pb-4">
          {msg && <p role="alert" className="m-0 text-[12.5px] font-semibold" style={{ color: T.danger }}>{msg}</p>}
          {e.error && <p role="status" className="m-0 rounded-md border px-3 py-2 text-[12.5px]" style={{ borderColor: '#FECACA', background: '#FEF2F2', color: T.danger }}>{e.error}</p>}

          {active && (
            <div role="status" aria-live="polite" className="flex flex-col gap-2 rounded-md border px-4 py-3" style={{ borderColor: T.border, background: T.track }} data-ai-eval-coming="">
              <span className="text-[13px] font-semibold" style={{ color: T.text }}>
                {e.status === 'queued' ? 'Waiting for a free slot (two tests run at a time)…'
                  : e.done === 0 ? 'Results are coming: getting the scorers ready…'
                    : `Results are coming: ${e.done} of ${e.total} answers scored, several at a time.`}
              </span>
              {e.done === 0
                ? <div className="h-2 w-full overflow-hidden rounded-full" style={{ background: '#fff' }}><div className="h-full w-1/3 animate-pulse rounded-full" style={{ background: T.base }} /></div>
                : <Progress done={e.done} total={e.total} />}
              <span className="text-[11.5px]" style={{ color: T.muted }}>The test runs on the server: this page fills in by itself, and you can leave it and come back.</span>
            </div>
          )}
          {real && (() => {
            const s = sourceText(e, meta.data);
            return (
              <div className="flex min-w-0 items-start gap-2 rounded-lg border bg-white px-3 py-2 text-[12.5px]" style={{ borderColor: T.border, color: T.text }} data-ai-eval-source="">
                <SourceMark src={e.data_source!} size={18} className="mt-[1px]" />
                <span className="min-w-0" style={{ overflowWrap: 'anywhere' }}>
                  <b>Source:</b> {s.main} · {s.count}
                </span>
              </div>
            );
          })()}
          <div className="grid grid-cols-2 gap-2 md:grid-cols-3 xl:grid-cols-6" data-ai-eval-summary="">
            <Stat label="Result" sub={active ? undefined : e.completed_at ? when(e.completed_at) : undefined}>
              <div className="flex flex-col gap-1"><span className="flex gap-1"><StatusChip s={e.status} cancelling={e.cancel_requested} /><GateChip g={e.gate} /></span><Progress done={e.done} total={e.total} /></div>
            </Stat>
            <Stat label="Pass rate" sub="Answers passing every scorer">{pct(e.pass_rate, 1)}</Stat>
            <Stat label="Failed answers" sub={e.errors ? `${e.errors} could not be scored` : 'Failed at least one scorer'}>
              <span style={{ color: failed ? T.danger : T.text }}>{failed}</span>
            </Stat>
            <Stat label="Cost" sub={e.cost_complete ? `${((e.tokens_in ?? 0) + (e.tokens_out ?? 0)).toLocaleString()} tokens` : 'Some calls have no known price'}>{usd(e.cost_usd)}{e.cost_usd != null && !e.cost_complete ? '+' : ''}</Stat>
            {real ? (
              <Stat label={(e.usage?.models.length ?? 0) > 1 ? 'Models used' : 'Model used'} sub="As your apps used them">
                <span className="block truncate font-mono text-[13px]" title={modelsText(e).title}>{(e.usage?.models ?? []).join(', ') || '—'}</span>
              </Stat>
            ) : (
              <Stat label="Model" sub={e.target.connection}>
                <span className="flex min-w-0 items-center gap-1.5 text-[13px]">
                  <BrandLogo kind="model" id={e.target.model} name={e.target.model} size={18} decorative /><span className="truncate font-mono">{e.target.model}</span>
                </span>
              </Stat>
            )}
            <Stat label="Judge model" sub={e.judge.connection}><span className="block truncate font-mono text-[13px]">{e.judge.model}</span></Stat>
          </div>

          <ScorerSummary e={e} />
          {!real && e.status === 'completed' && <ModelHistory model={e.target.model} />}

          {obs ? (
            <Box title="Conversations" sub="Conversations with a failed prompt come first, then the newest. Click one to read its prompts, answers and scores." data-ai-eval-results=""
              right={(
                <div className="flex flex-wrap items-center gap-2">
                  <select value={q.filter === 'failed' ? 'failed' : 'all'} onChange={(ev) => setFilter({ filter: ev.target.value })} aria-label="Show" className={`${INPUT} py-1 text-[12px]`} style={{ borderColor: T.border }}>
                    <option value="all">All conversations</option><option value="failed">With a failed prompt</option>
                  </select>
                  <select value={q.scorer ?? ''} onChange={(ev) => setFilter({ scorer: ev.target.value || undefined })} aria-label="Failed on scorer" className={`${INPUT} py-1 text-[12px]`} style={{ borderColor: T.border }}>
                    <option value="">Any scorer</option>
                    {e.scorers.map((s) => <option key={s.key} value={s.key}>Failed on {s.name}</option>)}
                  </select>
                </div>
              )}>
              <ConversationTable e={e} meta={meta.data} filter={q.filter === 'failed' ? 'failed' : 'all'} scorer={q.scorer} active={active} />
            </Box>
          ) : (
          <Box title={`Answers (${total})`} sub="Failed answers come first. Open one to read the whole question, answer and each score's reason." data-ai-eval-results=""
            right={(
              <div className="flex flex-wrap items-center gap-2">
                <select value={q.filter} onChange={(ev) => setFilter({ filter: ev.target.value })} aria-label="Show" className={`${INPUT} py-1 text-[12px]`} style={{ borderColor: T.border }}>
                  {SHOW.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
                </select>
                <select value={q.scorer ?? ''} onChange={(ev) => setFilter({ scorer: ev.target.value || undefined })} aria-label="Failed on scorer" className={`${INPUT} py-1 text-[12px]`} style={{ borderColor: T.border }}>
                  <option value="">Any scorer</option>
                  {e.scorers.map((s) => <option key={s.key} value={s.key}>Failed on {s.name}</option>)}
                </select>
                {real && origins && ([['host', 'Every PC'], ['app', 'Every app'], ['person', 'Every person']] as const).map(([k, all]) => origins[k].length > 0 && (
                  <select key={k} value={q[k] ?? ''} onChange={(ev) => setFilter({ [k]: ev.target.value || undefined })} aria-label={all.replace('Every ', '')} className={`${INPUT} max-w-[180px] py-1 text-[12px]`} style={{ borderColor: T.border }}>
                    <option value="">{all}</option>
                    {origins[k].map((v) => <option key={v} value={v}>{v}</option>)}
                  </select>
                ))}
              </div>
            )}>
            {res.isError && !res.data ? <Failed text={errText(res.error, 'load the answers')} retry={() => res.refetch()} />
              : res.isLoading ? <Loading what="the answers" />
                : (
                  <ol className="m-0 flex list-none flex-col gap-2 p-3">
                    {results.map((r) => <Item key={r.id} e={e} r={r} canEdit={canEdit} onReviewed={() => qc.invalidateQueries({ queryKey: KEYS.results(id) })} />)}
                    {!results.length && (
                      <li className="py-6 text-center text-[12.5px]" style={{ color: T.muted }}>
                        {active ? 'Answers appear here as they are scored.' : 'No answer matches these filters.'}
                      </li>
                    )}
                  </ol>
                )}
            {total > PAGE && (
              <div className="flex items-center justify-end gap-2 border-t px-3 py-2 text-[12px]" style={{ borderColor: T.border, color: T.muted }}>
                {q.offset + 1}–{Math.min(q.offset + PAGE, total)} of {total}
                <button type="button" disabled={q.offset === 0} onClick={() => setQ({ ...q, offset: Math.max(0, q.offset - PAGE) })} className={BTN} style={{ borderColor: T.border, color: T.ink2 }}>Previous</button>
                <button type="button" disabled={q.offset + PAGE >= total} onClick={() => setQ({ ...q, offset: q.offset + PAGE })} className={BTN} style={{ borderColor: T.border, color: T.ink2 }}>Next</button>
              </div>
            )}
          </Box>
          )}

          <p className="m-0 text-[11.5px]" style={{ color: T.muted }} data-ai-eval-data-handling="">
            {real ? 'Each prompt and reply, as kept (secrets masked), was sent to the judge model\'s provider and is kept with this test. Only people with the admin:settings:edit permission can read the text.'
              : 'Every question and the model\'s answer were sent to the judge model\'s provider and are kept with this test, readable by anyone with AI governance view access.'}
            {' '}Test id {e.id} (for a CI pipeline: POST /ai/evaluations/run with from_experiment_id).
          </p>
        </div>
      </OneWindow>
      <ConfirmHost />
    </div>
  );
}
