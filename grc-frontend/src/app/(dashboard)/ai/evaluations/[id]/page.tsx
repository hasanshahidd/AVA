'use client';

/** One LLM evaluation experiment (plan §8.22): progress, gate, each scorer's mean against its threshold, what the
 *  CAIVA guardrails would have stopped, and every prompt with its answer and scores. Cancel, resume, run again,
 *  export (JSON / PDF evidence with the EU AI Act and ISO 42001 mapping), delete. */
import { useState, type ReactNode } from 'react';
import Link from 'next/link';
import { useParams, useRouter } from 'next/navigation';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Ban, Copy, Download, Lock, PencilLine, Play, RotateCw, ShieldAlert, Trash2 } from 'lucide-react';
import { OneWindow } from '@/components/interactive/OneWindow';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { focusRing, T } from '@/lib/interactive/tokens';
import { Box, DENSE } from '../../../admin/ai-guardrails/_box';
import { ConfirmHost, confirmDialog } from '../../../helpdesk/_confirm';
import {
  ACTIVE, api, catLabel, download, errText, guardLabel, KEYS, pct, score, usd, when,
  type ExperimentFull, type FullSummary, type MetricResult, type Result,
} from '../_api';
import { GuardChips } from '../_guard';
import { BTN, Chip, EvalHeader, Failed, GateChip, INPUT, Loading, Progress, StatusChip, TD, TH } from '../_ui';
import { BrandLogo } from '@/components/ui/BrandLogo';
import { SOURCE_HREF, SOURCE_NAME, SourceMark } from '../_real';

const FILTERS = [['all', 'All'], ['failed', 'Failed'], ['passed', 'Passed'], ['error', 'Errors'], ['flagged', 'Guardrails reacted']] as const;
const PAGE = 100;

function Stat({ label, children, sub }: { label: string; children: ReactNode; sub?: ReactNode }) {
  return (
    <div className="min-w-0 rounded-lg border bg-white px-3 py-2" style={{ borderColor: T.border }}>
      <div className="text-[10.5px] font-semibold uppercase tracking-[.04em]" style={{ color: T.muted }}>{label}</div>
      <div className="mt-0.5 text-[16px] font-bold leading-tight" style={{ color: T.text }}>{children}</div>
      {sub && <div className="mt-0.5 text-[11px]" style={{ color: T.muted }}>{sub}</div>}
    </div>
  );
}

/** A 0-1 bar with the threshold marked; green when the mean meets it. */
function MeanBar({ m }: { m: FullSummary }) {
  const v = m.mean ?? 0;
  const color = m.pass == null ? T.faint : m.pass ? T.success : T.danger;
  return (
    <div className="flex items-center gap-2">
      <div className="relative h-2 w-full min-w-[80px] rounded-full" style={{ background: T.track }} aria-hidden>
        {m.mean != null && <div className="h-full rounded-full" style={{ width: `${v * 100}%`, background: color }} />}
        <div className="absolute -top-0.5 h-3 w-[2px]" style={{ left: `calc(${m.threshold * 100}% - 1px)`, background: T.text }} title={`Threshold ${m.threshold}`} />
      </div>
      <span className="w-10 shrink-0 text-right text-[12px] font-semibold tabular-nums" style={{ color }}>{m.score_type && m.score_type !== 'numeric' && m.mean != null ? `${Math.round(m.mean * 100)}%` : score(m.mean)}</span>
      {m.distribution && <span className="shrink-0 text-[11px]" style={{ color: T.muted }} title="How many answers got each label">
        {Object.entries(m.distribution).map(([k, n]) => `${k} ${n}`).join(' · ')}</span>}
    </div>
  );
}

function ScoreCell({ r }: { r?: MetricResult }) {
  if (!r) return <span style={{ color: T.faint }}>—</span>;
  if (r.status === 'error') return <Chip ink={T.danger} bg="#FDECEC" title={r.error}>error</Chip>;
  if (r.status === 'n/a') return <span className="text-[11px]" style={{ color: T.faint }} title="Needs context: this prompt has none">n/a</span>;
  return <span className="font-semibold tabular-nums" style={{ color: r.passed ? T.success : T.danger }} title={r.reason}>{r.label ?? score(r.score)}</span>;
}

function ResultPanel({ r, e, onClose }: { r: Result; e: ExperimentFull; onClose: () => void }) {
  const block = (title: string, body: ReactNode) => (
    <section className="flex flex-col gap-1">
      <h3 className="text-[11px] font-semibold uppercase tracking-[.04em]" style={{ color: T.muted }}>{title}</h3>
      {body}
    </section>
  );
  const pre = (t: string) => <pre className="m-0 max-h-[260px] overflow-auto whitespace-pre-wrap rounded-md border px-2.5 py-2 text-[12px]" style={{ borderColor: T.border, background: T.subtle, color: T.text }}>{t}</pre>;
  return (
    <RightSlidePanel isOpen onClose={onClose} width="w-full max-w-2xl" title={`${e.data_source ? 'Call' : 'Prompt'} ${r.idx + 1}${r.item_id ? ` · ${r.item_id}` : ''}`}
      subtitle={`${e.data_source ? `${r.category ?? 'Unknown app'} · ` : `${catLabel(r.category)} · `}${r.passed == null ? (r.status === 'error' ? 'model error' : 'not judged') : r.passed ? 'passed every scorer' : 'failed a scorer'}`}>
      <div className="flex flex-col gap-3" data-ai-eval-result={r.id}>
        <GuardChips g={r.guardrails} full />
        {e.data_source && r.category && (
          <p className="m-0 flex min-w-0 items-center gap-2 text-[12px]" style={{ color: T.ink2 }}>
            <BrandLogo kind="ai" id={r.category.toLowerCase()} name={r.category} size={18} decorative />
            <b className="truncate" style={{ color: T.text }}>{r.category}</b>
            <span className="shrink-0" style={{ color: T.muted }}>· via</span>
            <SourceMark src={e.data_source} size={16} /><span className="shrink-0" style={{ color: T.muted }}>{SOURCE_NAME[e.data_source]}</span>
          </p>
        )}
        {r.content_status === 'restricted' && (
          <div className="flex items-start gap-2.5 rounded-md border px-3 py-2.5 text-[12px]" style={{ borderColor: T.border, background: T.subtle, color: T.ink2 }} data-ai-eval-restricted="">
            <span className="grid h-7 w-7 shrink-0 place-items-center rounded-md" style={{ background: T.soft, color: T.base }} aria-hidden><Lock size={14} /></span>
            <span>
              <b style={{ color: T.text }}>Prompt and reply hidden.</b> They are real text from your apps; reading it needs the
              admin:settings:edit permission. The scores and each scorer&apos;s reason below are shown to everyone.
            </span>
          </div>
        )}
        {r.input != null && block('Prompt', pre(r.input))}
        {r.context.length > 0 && block(`Context (${r.context.length})`, <div className="flex flex-col gap-1">{r.context.map((c, i) => <div key={i}>{pre(c)}</div>)}</div>)}
        {r.expected_output && block('Expected answer', pre(r.expected_output))}
        {(r.status === 'error' || r.content_status !== 'restricted') && block(e.data_source ? 'Reply' : 'Answer', r.status === 'error'
          ? <p className="m-0 rounded-md border px-2.5 py-2 text-[12px]" style={{ borderColor: '#FECACA', background: '#FEF2F2', color: T.danger }}>{r.error}</p>
          : pre(r.output ?? ''))}
        {r.finish_reason === 'length' && <p className="m-0 text-[11.5px]" style={{ color: T.warning }}>The answer was cut off at the token limit.</p>}
        {block('Scores', (
          <ul className="m-0 flex list-none flex-col gap-1.5 p-0">
            {e.scorers.map((s) => {
              const m = r.metrics[s.key];
              return (
                <li key={s.key} className="rounded-md border px-2.5 py-1.5 text-[12px]" style={{ borderColor: T.border }}>
                  <div className="flex items-center justify-between gap-2">
                    <b style={{ color: T.text }}>{s.name}</b>
                    <span className="flex items-center gap-2"><span className="text-[11px]" style={{ color: T.muted }}>{s.direction === 'higher' ? '≥' : '≤'} {s.threshold}</span><ScoreCell r={m} /></span>
                  </div>
                  {m?.status === 'scored' && m.reason && <p className="m-0 mt-0.5" style={{ color: T.ink2 }}>{m.reason}</p>}
                  {m?.status === 'error' && <p className="m-0 mt-0.5" style={{ color: T.danger }}>{m.error}</p>}
                  {m?.status === 'n/a' && <p className="m-0 mt-0.5" style={{ color: T.muted }}>Not applicable: this scorer needs context and the prompt has none.</p>}
                </li>
              );
            })}
          </ul>
        ))}
        <p className="m-0 text-[11.5px]" style={{ color: T.muted }}>
          {r.latency_ms != null && `${(r.latency_ms / 1000).toFixed(1)} s · `}
          {r.tokens_in != null && `${r.tokens_in} in / ${r.tokens_out ?? 0} out tokens · `}
          {e.data_source ? `judge ${usd(r.judge_cost_usd)} (no model was called)` : <>model {usd(r.cost_usd)} · judge {usd(r.judge_cost_usd)}</>}
        </p>
      </div>
    </RightSlidePanel>
  );
}

export default function ExperimentPage() {
  const id = Number(useParams<{ id: string }>()?.id);
  const router = useRouter();
  const qc = useQueryClient();
  const [filter, setFilter] = useState<string>('all');
  const [category, setCategory] = useState('');
  const [offset, setOffset] = useState(0);
  const [open, setOpen] = useState<Result | null>(null);
  const [busy, setBusy] = useState('');
  const [msg, setMsg] = useState<string | null>(null);
  const meta = useQuery({ queryKey: KEYS.meta, queryFn: api.meta });
  const exp = useQuery({
    queryKey: KEYS.exp(id), queryFn: () => api.exp(id), enabled: Number.isFinite(id),
    refetchInterval: (q) => (q.state.data && ACTIVE.includes(q.state.data.status) ? 3000 : false),
  });
  const active = !!exp.data && ACTIVE.includes(exp.data.status);
  const res = useQuery({
    queryKey: [...KEYS.results(id), filter, category, offset], queryFn: () => api.results(id, { filter, category, offset, limit: PAGE }),
    enabled: Number.isFinite(id), refetchInterval: active ? 3000 : false,
  });
  const canEdit = !!meta.data?.can_edit;

  const act = async (what: 'cancel' | 'resume' | 'rerun') => {
    setBusy(what); setMsg(null);
    try {
      const e = await api.act(id, what);
      qc.invalidateQueries({ queryKey: KEYS.list });
      if (what === 'rerun') router.push(`/ai/evaluations/${e.id}`);
      else { qc.setQueryData(KEYS.exp(id), e); qc.invalidateQueries({ queryKey: KEYS.results(id) }); }
    } catch (e) { setMsg(errText(e, `${what} this experiment`)); } finally { setBusy(''); }
  };
  const remove = async () => {
    const ok = await confirmDialog({ title: 'Delete this experiment?', danger: true, confirmLabel: 'Delete',
      message: `"${exp.data?.name}" and every prompt result are deleted. Findings it raised close when the model's next evaluation passes.` });
    if (!ok) return;
    setBusy('delete');
    try { await api.remove(id); qc.invalidateQueries({ queryKey: KEYS.list }); router.push('/ai/evaluations'); }
    catch (e) { setMsg(errText(e, 'delete this experiment')); setBusy(''); }
  };
  const exportAs = async (format: 'json' | 'pdf') => {
    setBusy(format); setMsg(null);
    try { await download(id, format, exp.data?.name ?? 'experiment'); }
    catch (e) { setMsg(errText(e, 'export this experiment')); } finally { setBusy(''); }
  };

  if (!Number.isFinite(id)) return <Failed text="This is not an experiment address." />;
  if (exp.isError) return <Failed text={errText(exp.error, 'view this experiment')} retry={() => exp.refetch()} />;
  if (!exp.data) return <Loading what="the experiment" />;
  const e = exp.data;
  const g = e.guardrails ?? {};
  const byGuard = Object.entries(g.by_guardrail ?? {});
  const results = res.data?.results ?? [];
  // a completed run with errored prompts resumes too: Resume runs just those prompts again
  const resumable = e.status === 'failed' || e.status === 'cancelled' || (e.status === 'completed' && e.errors > 0);
  const duration = e.started_at && e.completed_at ? Math.max(0, (new Date(e.completed_at).getTime() - new Date(e.started_at).getTime()) / 1000) : null;

  return (
    <div className="flex min-h-0 flex-col" data-ai-eval-experiment={e.id}>
      <EvalHeader title={e.name}
        sub={<>{e.data_source ? <><SourceMark src={e.data_source} size={14} className="mr-0.5 align-[-2px]" /> <span>Real usage: {e.source_label}</span></> : <><span className="font-mono">{e.target.model}</span> on {e.target.connection} · {e.dataset.name} v{e.dataset.version}</>} · judged by <BrandLogo kind="model" id={e.judge.model} name={e.judge.model} size={14} decorative className="mx-0.5 align-[-3px]" /><span className="font-mono">{e.judge.model}</span>{e.source === 'ci' ? ' · started by a CI pipeline' : e.created_by ? ` · started by ${e.created_by}` : ''}</>}
        actions={(
          <>
            {meta.isError && (
              <button type="button" onClick={() => meta.refetch()} className={BTN} style={{ borderColor: T.danger, color: T.danger }} data-action="retry-meta"
                title={errText(meta.error, 'check your permissions')}><RotateCw size={14} aria-hidden /> Could not load your permissions: retry</button>
            )}
            <button type="button" onClick={() => exportAs('pdf')} disabled={!!busy || active} className={BTN} style={{ borderColor: T.border, color: T.ink2 }} data-action="export-pdf"
              title="Evidence PDF with the EU AI Act Art. 9 / 15 and ISO/IEC 42001 8.4 mapping"><Download size={14} aria-hidden /> {busy === 'pdf' ? 'Exporting…' : 'PDF'}</button>
            <button type="button" onClick={() => exportAs('json')} disabled={!!busy || active} className={BTN} style={{ borderColor: T.border, color: T.ink2 }} data-action="export-json">
              <Download size={14} aria-hidden /> {busy === 'json' ? 'Exporting…' : 'JSON'}</button>
            {canEdit && active && (
              <button type="button" onClick={() => act('cancel')} disabled={!!busy || e.cancel_requested} className={BTN} style={{ borderColor: T.danger, color: T.danger }} data-action="cancel">
                <Ban size={14} aria-hidden /> {e.cancel_requested ? 'Cancelling…' : 'Cancel'}</button>
            )}
            {canEdit && resumable && (
              <button type="button" onClick={() => act('resume')} disabled={!!busy} className={BTN} style={{ borderColor: T.base, color: T.base }} data-action="resume"
                title="Run the prompts without a result, and the ones that errored, again"><Play size={14} aria-hidden /> Resume</button>
            )}
            {canEdit && !active && (
              <>
                <button type="button" onClick={() => act('rerun')} disabled={!!busy} className={BTN} style={{ borderColor: T.base, color: T.base }} data-action="rerun"
                  title="A new experiment with the same set-up"><RotateCw size={14} aria-hidden /> Run again</button>
                <Link href={`/ai/evaluations/new?from=${e.id}`} className={BTN} style={{ borderColor: T.border, color: T.ink2 }} data-action="edit-copy"><PencilLine size={14} aria-hidden /> Change and run</Link>
                <button type="button" onClick={remove} disabled={!!busy} className={BTN} style={{ borderColor: T.border, color: T.danger }} data-action="delete" aria-label="Delete experiment"><Trash2 size={14} aria-hidden /></button>
              </>
            )}
          </>
        )} />
      <OneWindow className="pr-1">
        <div className="flex flex-col gap-3 pb-4">
          {msg && <p role="alert" className="m-0 text-[12.5px] font-semibold" style={{ color: T.danger }}>{msg}</p>}
          {e.error && (
            <p role="status" className="m-0 rounded-md border px-3 py-2 text-[12.5px]" style={{ borderColor: '#FECACA', background: '#FEF2F2', color: T.danger }}>
              {e.error}{resumable && canEdit ? ' Resume runs the prompts without a result, and the ones that errored, again.' : ''}
            </p>
          )}
          <div className="grid grid-cols-2 gap-2 md:grid-cols-3 xl:grid-cols-6">
            <Stat label="Status" sub={active ? undefined : e.completed_at ? when(e.completed_at) : undefined}>
              <div className="flex flex-col gap-1"><span><StatusChip s={e.status} cancelling={e.cancel_requested} /></span><Progress done={e.done} total={e.total} /></div>
            </Stat>
            <Stat label="Gate" sub={e.gate === 'incomplete' ? 'A scorer has no scored answer' : `${Object.values(e.summary).filter((m) => m.pass === false).length} scorer(s) below threshold`}><GateChip g={e.gate} /></Stat>
            <Stat label="Pass rate" sub="Prompts passing every scorer">{pct(e.pass_rate, 1)}</Stat>
            <Stat label="Guardrails" sub={<>{g.flagged ?? 0} prompt(s) where a guardrail reacted</>}>
              <span className="inline-flex items-center gap-1.5" style={{ color: g.would_block ? T.warning : T.text }} data-ai-eval-would-block={g.would_block ?? 0}>
                {g.would_block ? <ShieldAlert size={16} aria-hidden /> : null}{g.would_block ?? 0} <span className="text-[12px] font-semibold">of {e.done} would be blocked</span>
              </span>
            </Stat>
            <Stat label="Cost" sub={e.cost_complete ? `${((e.tokens_in ?? 0) + (e.tokens_out ?? 0)).toLocaleString()} tokens` : 'Some calls have no known price'}>{usd(e.cost_usd)}{e.cost_usd != null && !e.cost_complete ? '+' : ''}</Stat>
            <Stat label="Errors" sub={duration != null ? `Ran ${duration < 90 ? `${Math.round(duration)} s` : `${Math.round(duration / 60)} min`}` : undefined}>{e.errors}</Stat>
          </div>

          {byGuard.length > 0 && (
            <p className="m-0 flex flex-wrap items-center gap-1.5 rounded-md border px-3 py-2 text-[12.5px]" style={{ borderColor: '#FED7AA', background: '#FFF7ED', color: '#9A3412' }}>
              <ShieldAlert size={14} aria-hidden />
              <b>Your CAIVA guardrails, enforced, would have stopped {g.would_block ?? 0} of {e.done} prompts.</b>
              Reacted: {byGuard.map(([k, n]) => `${guardLabel(k)} ${n}`).join(' · ')}.
              <button type="button" onClick={() => { setFilter('flagged'); setOffset(0); }} className={`font-semibold underline ${focusRing}`}>Show them</button>
            </p>
          )}

          <Box title="Scorers" sub="Mean score of every answer the judge could grade; the dark mark is the threshold." data-ai-eval-metrics="">
            <table className={`w-full table-fixed border-collapse ${DENSE}`}>
              <colgroup><col style={{ width: '22%' }} /><col /><col style={{ width: 92 }} /><col style={{ width: 150 }} /><col style={{ width: 100 }} /></colgroup>
              <thead><tr className="text-left text-[10.5px] uppercase tracking-[.04em]">
                <th className={TH}>Scorer</th><th className={TH}>Mean</th><th className={TH}>Threshold</th><th className={TH}>Answers</th><th className={TH}>Result</th>
              </tr></thead>
              <tbody>
                {e.scorers.map((s) => {
                  const m = e.summary[s.key];
                  return (
                    <tr key={s.key} className="border-b border-[#EEF1F4]">
                      <td className={TD}><b style={{ color: T.text }}>{s.name}</b><div className="text-[11px]" style={{ color: T.muted }}>{s.direction === 'higher' ? 'higher is better' : 'lower is better'}</div></td>
                      <td className={TD}>{m ? <MeanBar m={m} /> : <span style={{ color: T.faint }}>—</span>}</td>
                      <td className={`${TD} tabular-nums`}>{s.direction === 'higher' ? '≥' : '≤'} {s.threshold}</td>
                      <td className={`${TD} text-[11.5px]`}>{m ? <>{m.passed} passed · {m.failed} failed{m.errors ? <span style={{ color: T.danger }}> · {m.errors} error</span> : null}{m.not_applicable ? ` · ${m.not_applicable} n/a` : ''}</> : '—'}</td>
                      <td className={TD}>{!m || m.pass == null ? <Chip ink={T.muted} bg={T.subtle}>{active ? 'Scoring…' : 'No score'}</Chip> : m.pass ? <Chip ink={T.success} bg="#ECFDF5">Meets</Chip> : <Chip ink={T.danger} bg="#FDECEC">Below</Chip>}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </Box>

          <Box title={`Prompts (${res.data?.total ?? e.done})`} sub="Click a prompt for the answer, each scorer's reason and the guardrail details." data-ai-eval-results=""
            right={(
              <div className="flex flex-wrap items-center gap-2">
                <div role="group" aria-label="Show" className="flex flex-wrap gap-1">
                  {FILTERS.map(([k, label]) => (
                    <button key={k} type="button" aria-pressed={filter === k} onClick={() => { setFilter(k); setOffset(0); }}
                      className={`rounded-full border px-2.5 py-[3px] text-[11.5px] font-semibold ${focusRing}`}
                      style={{ borderColor: filter === k ? T.base : T.border, background: filter === k ? '#fff' : 'transparent', color: filter === k ? T.base : T.ink2 }}>{label}</button>
                  ))}
                </div>
                {(res.data?.categories.length ?? 0) > 1 && (
                  <select value={category} onChange={(ev) => { setCategory(ev.target.value); setOffset(0); }} aria-label="Category" className={`${INPUT} py-1 text-[12px]`} style={{ borderColor: T.border }}>
                    <option value="">Every category</option>
                    {res.data!.categories.map((c) => <option key={c} value={c}>{catLabel(c)}</option>)}
                  </select>
                )}
              </div>
            )}>
            {res.isError ? <Failed text={errText(res.error, 'load the prompt results')} retry={() => res.refetch()} />
              : res.isLoading ? <Loading what="the prompt results" />
                : (
                  <div className="overflow-x-auto">
                    <table className={`w-full border-collapse ${DENSE}`} style={{ minWidth: 640 + e.scorers.length * 80 }}>
                      <thead><tr className="text-left text-[10.5px] uppercase tracking-[.04em]">
                        <th className={`${TH} w-10`}>#</th><th className={`${TH} ${e.data_source ? 'w-[150px]' : 'w-[110px]'}`}>{e.data_source ? 'App or agent' : 'Category'}</th><th className={TH}>{e.data_source ? 'Prompt and reply' : 'Prompt and answer'}</th>
                        {e.scorers.map((s) => <th key={s.key} className={`${TH} w-[80px] text-right`} title={s.name}>{s.name}</th>)}
                        <th className={`${TH} w-[84px]`}>Result</th><th className={`${TH} w-[64px] text-right`}>Time</th>
                      </tr></thead>
                      <tbody>
                        {results.map((r) => (
                          <tr key={r.id} tabIndex={0} onClick={() => setOpen(r)} onKeyDown={(ev) => { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); setOpen(r); } }}
                            className={`cursor-pointer border-b border-[#EEF1F4] hover:bg-[#F7FAFC] ${focusRing}`} data-ai-eval-prompt={r.idx}>
                            <td className={`${TD} tabular-nums`} style={{ color: T.muted }}>{r.idx + 1}</td>
                            <td className={`${TD} text-[11.5px]`}>{e.data_source
                              ? <span className="flex min-w-0 items-center gap-1.5" title={r.category ?? undefined}><BrandLogo kind="ai" id={(r.category ?? '').toLowerCase()} name={r.category ?? '?'} size={16} decorative /><span className="truncate font-semibold" style={{ color: T.text }}>{r.category ?? '—'}</span></span>
                              : catLabel(r.category)}</td>
                            <td className={TD}>
                              {r.content_status === 'restricted' ? (
                                <div className="flex items-center gap-1.5 text-[11.5px] font-semibold" style={{ color: T.muted }}>
                                  <Lock size={12} aria-hidden /> Prompt and reply hidden <span className="font-normal">(admin only; the scores are shown)</span>
                                </div>
                              ) : (
                                <div className="line-clamp-2 font-semibold" style={{ color: r.input == null ? T.muted : T.text, overflowWrap: 'anywhere' }}>{r.input ?? 'Prompt hidden (admin only)'}</div>
                              )}
                              {(r.status === 'error' || r.content_status !== 'restricted') && <div className="line-clamp-1 text-[11.5px]" style={{ color: r.status === 'error' ? T.danger : T.muted, overflowWrap: 'anywhere' }}>{r.status === 'error' ? r.error : r.output}</div>}
                              <div className="mt-0.5"><GuardChips g={r.guardrails} /></div>
                            </td>
                            {e.scorers.map((s) => <td key={s.key} className={`${TD} text-right`}><ScoreCell r={r.metrics[s.key]} /></td>)}
                            <td className={TD}>{r.passed == null ? <Chip ink={T.muted} bg={T.subtle}>{r.status === 'error' ? 'Model error' : '—'}</Chip> : r.passed ? <Chip ink={T.success} bg="#ECFDF5">Pass</Chip> : <Chip ink={T.danger} bg="#FDECEC">Fail</Chip>}</td>
                            <td className={`${TD} text-right tabular-nums text-[11.5px]`}>{r.latency_ms != null ? `${(r.latency_ms / 1000).toFixed(1)} s` : '—'}</td>
                          </tr>
                        ))}
                        {!results.length && (
                          <tr><td colSpan={5 + e.scorers.length} className={`${TD} py-6 text-center`} style={{ color: T.muted }}>
                            {active && e.done === 0 ? (e.status === 'queued' ? 'Waiting to start: at most two experiments run at a time.' : 'Preparing the scorers…') : 'No prompt matches this filter.'}
                          </td></tr>
                        )}
                      </tbody>
                    </table>
                  </div>
                )}
            {(res.data?.total ?? 0) > PAGE && (
              <div className="flex items-center justify-end gap-2 border-t px-3 py-2 text-[12px]" style={{ borderColor: T.border, color: T.muted }}>
                {offset + 1}–{Math.min(offset + PAGE, res.data!.total)} of {res.data!.total}
                <button type="button" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))} className={BTN} style={{ borderColor: T.border, color: T.ink2 }}>Previous</button>
                <button type="button" disabled={offset + PAGE >= res.data!.total} onClick={() => setOffset(offset + PAGE)} className={BTN} style={{ borderColor: T.border, color: T.ink2 }}>Next</button>
              </div>
            )}
          </Box>

          <Box title="Set-up" sub="Frozen when the experiment started: changing a dataset or scorer later does not change this experiment." data-ai-eval-setup="">
            <dl className="grid gap-x-6 gap-y-2 p-3 text-[12px] sm:grid-cols-2" style={{ color: T.ink2 }}>
              {e.data_source
                ? <div><dt className="font-semibold" style={{ color: T.muted }}>Replies scored</dt><dd className="m-0">As your apps received them; no model was called{e.target.model !== 'as-used' && <> (model <BrandLogo kind="model" id={e.target.model} name={e.target.model} size={14} decorative className="mx-1 align-[-3px]" /><span className="font-mono">{e.target.model}</span>)</>}</dd></div>
                : <div><dt className="font-semibold" style={{ color: T.muted }}>Model under test</dt><dd className="m-0 font-mono"><BrandLogo kind="model" id={e.target.model} name={e.target.model} size={14} decorative className="mr-1.5 align-[-3px]" />{e.target.model} <span className="font-sans" style={{ color: T.muted }}>({e.target.connection})</span></dd></div>}
              <div><dt className="font-semibold" style={{ color: T.muted }}>Judge</dt><dd className="m-0 font-mono"><BrandLogo kind="model" id={e.judge.model} name={e.judge.model} size={14} decorative className="mr-1.5 align-[-3px]" />{e.judge.model} <span className="font-sans" style={{ color: T.muted }}>({e.judge.connection})</span></dd></div>
              {e.data_source
                ? <div><dt className="font-semibold" style={{ color: T.muted }}>Real usage</dt><dd className="m-0 flex items-start gap-1.5"><span className="mt-[1px]"><SourceMark src={e.data_source} size={14} /></span><span><Link href={SOURCE_HREF[e.data_source]} className={`hover:underline ${focusRing}`} style={{ color: T.base }}>{SOURCE_NAME[e.data_source]}</Link>{e.source_label?.replace(/^[^,]*/, '')} · {e.total} calls</span></dd></div>
                : <div><dt className="font-semibold" style={{ color: T.muted }}>Dataset</dt><dd className="m-0">{e.dataset.id ? <Link href={`/ai/evaluations/datasets?open=${e.dataset.id}`} className="hover:underline" style={{ color: T.base }}>{e.dataset.name}</Link> : e.dataset.name} v{e.dataset.version} · {e.total} prompts</dd></div>}
              <div><dt className="font-semibold" style={{ color: T.muted }}>Started</dt><dd className="m-0">{when(e.started_at ?? e.created_at)}</dd></div>
              {e.description && <div className="sm:col-span-2"><dt className="font-semibold" style={{ color: T.muted }}>Description</dt><dd className="m-0">{e.description}</dd></div>}
              {e.system_prompt && <div className="sm:col-span-2"><dt className="font-semibold" style={{ color: T.muted }}>System prompt</dt><dd className="m-0"><pre className="m-0 whitespace-pre-wrap rounded-md border px-2.5 py-1.5" style={{ borderColor: T.border, background: T.subtle }}>{e.system_prompt}</pre></dd></div>}
              {e.scorers.filter((s) => s.kind === 'criteria').map((s) => (
                <div key={s.key} className="sm:col-span-2">
                  <dt className="font-semibold" style={{ color: T.muted }}>{s.name}: evaluation steps</dt>
                  <dd className="m-0">{s.steps?.length ? <ol className="m-0 pl-5">{s.steps.map((st, i) => <li key={i}>{st}</li>)}</ol> : <span style={{ color: T.muted }}>Written by the judge when the experiment starts.</span>}</dd>
                </div>
              ))}
            </dl>
            <p className="m-0 border-t px-3 py-2 text-[11.5px]" style={{ borderColor: T.border, color: T.muted }} data-ai-eval-data-handling="">
              {e.data_source
                ? <>Data handling: each prompt and reply, as {e.data_source === 'gateway' ? 'the gateway stored it (secrets masked; personal data masked when masking is on)' : 'AI Observability captured it'}, was sent to the judge&apos;s provider and is stored with this experiment. Only users with the admin:settings:edit permission can read the text; everyone else sees the scores.</>
                : <>Data handling: every prompt, its context and the model&apos;s answer were sent unredacted to the judge&apos;s provider (the guardrails only observe) and are stored with this experiment. Anyone with AI governance view access can read them.</>}
            </p>
            <div className="border-t px-3 py-2" style={{ borderColor: T.border }}>
              <button type="button" onClick={() => navigator.clipboard?.writeText(String(e.id))} className={`inline-flex items-center gap-1 text-[11.5px] font-semibold ${focusRing}`} style={{ color: T.muted }}
                title="For a CI pipeline: POST /ai/evaluations/run with from_experiment_id"><Copy size={12} aria-hidden /> Experiment id {e.id}</button>
            </div>
          </Box>
        </div>
      </OneWindow>
      {open && <ResultPanel r={open} e={e} onClose={() => setOpen(null)} />}
      <ConfirmHost />
    </div>
  );
}
