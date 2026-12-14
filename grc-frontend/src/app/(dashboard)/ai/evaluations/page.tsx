'use client';

/** AI Governance > LLM evaluations > Tests: every test (one question, a question set, or real usage from the AI
 *  gateway / AI Observability), scored by a judge model; search, filters, compare. ?status= and ?gate= are kept for
 *  links from the AI overview. */
import { useEffect, useState } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Columns2, FlaskConical, Plus, Search, Trash2, X } from 'lucide-react';
import { ConfirmHost, confirmDialog } from '../../helpdesk/_confirm';
import { OneWindow } from '@/components/interactive/OneWindow';
import { BrandLogo } from '@/components/ui/BrandLogo';
import { useUrlState } from '@/lib/interactive/nav';
import { focusRing, T } from '@/lib/interactive/tokens';
import { ACTIVE, api, errText, KEYS, pct, score, STATUS_TONE, usd, when, type Experiment, type Meta, type Status } from './_api';
import { Box, BTN, DENSE, EvalHeader, Failed, GateChip, INPUT, Loading, PRIMARY, Progress, StatusChip, TD, Th, TH } from './_ui';
import { kindLabel, modelsText, SourceMark, sourceText } from './_real';
import { CostLimit } from './_cost';

const STATUSES: Status[] = ['queued', 'running', 'completed', 'failed', 'cancelled'];

function MetricChips({ e }: { e: Experiment }) {
  const ms = Object.entries(e.metrics);
  if (!ms.length) return <span style={{ color: T.faint }}>—</span>;
  return (
    <div className="flex flex-wrap gap-1">
      {ms.map(([k, m]) => (
        <span key={k} title={`${m.name}: ${score(m.mean)} (pass mark ${m.direction === 'higher' ? 'at least' : 'at most'} ${m.threshold})`}
          className="inline-flex max-w-full items-start gap-1 rounded px-1.5 py-[1px] text-[10.5px] font-semibold leading-snug"
          style={{ background: m.pass == null ? T.subtle : m.pass ? '#ECFDF5' : '#FDECEC', color: m.pass == null ? T.muted : m.pass ? T.success : T.danger }}>
          <span>{m.name}</span> <span className="shrink-0 tabular-nums">{score(m.mean)}</span>
        </span>
      ))}
    </div>
  );
}

/** Where the answers came from: PC · app · person (or the key, or the question set), and how many. */
function SourceCell({ e, meta }: { e: Experiment; meta?: Meta }) {
  const s = sourceText(e, meta);
  return (
    <div className="flex min-w-0 items-start gap-1.5 text-[11.5px]" data-ai-eval-source="">
      {e.data_source && <SourceMark src={e.data_source} size={16} className="mt-[1px]" />}
      <span className="min-w-0">
        <span className="block" style={{ color: T.text, overflowWrap: 'anywhere' }}>{s.main}</span>
        <span className="block text-[11px]" style={{ color: T.muted }}>{s.count}</span>
      </span>
    </div>
  );
}

/** The model that answered; real usage: the models the apps really used, from the answers. */
function ModelCell({ e }: { e: Experiment }) {
  if (e.data_source) {
    const m = modelsText(e);
    return <div className="truncate font-mono text-[11.5px]" style={{ color: T.text }} title={m.title} data-ai-eval-models="">{m.text}</div>;
  }
  return (
    <div className="flex items-center gap-1.5 font-mono text-[11.5px]" style={{ overflowWrap: 'anywhere' }}>
      <BrandLogo kind="model" id={e.target.model} name={e.target.model} size={16} decorative />{e.target.model}
    </div>
  );
}

export default function TestsPage() {
  const router = useRouter();
  const [status, setStatus] = useUrlState<string>('status', '', undefined, 'replace');
  const [gate, setGate] = useUrlState<string>('gate', '', undefined, 'replace');
  const [model, setModel] = useUrlState<string>('model', '', undefined, 'replace');
  const [qText, setQText] = useState('');
  const [query, setQuery] = useState('');
  const [picked, setPicked] = useState<number[]>([]);
  const [delErr, setDelErr] = useState<string | null>(null);
  const qc = useQueryClient();
  const meta = useQuery({ queryKey: KEYS.meta, queryFn: api.meta });
  const list = useQuery({
    queryKey: [...KEYS.list, status, gate, model, query],
    queryFn: () => api.list({ status, gate, model, q: query }),
    refetchInterval: (q) => (q.state.data?.experiments.some((e) => ACTIVE.includes(e.status)) ? 4000 : false),
  });
  const canEdit = !!meta.data?.can_edit;
  const rows = list.data?.experiments ?? [];
  const total = Object.values(list.data?.counts ?? {}).reduce((a, b) => a + b, 0);
  // no test yet: the Tests tab opens straight on the New test form (owner 2026-12-14)
  const askedForResults = typeof window !== 'undefined' && new URLSearchParams(window.location.search).has('results');
  const none = !askedForResults && !!list.data && total === 0 && !status && !gate && !model && !query && !!meta.data?.can_edit;
  useEffect(() => { if (none) router.replace('/ai/evaluations/new'); }, [none, router]);
  const toggle = (id: number) => setPicked((p) => (p.includes(id) ? p.filter((x) => x !== id) : p.length >= 6 ? p : [...p, id]));
  const removePicked = async () => {
    const n = picked.length;
    if (!(await confirmDialog({ title: n === 1 ? 'Delete this test?' : `Delete ${n} tests?`, danger: true, confirmLabel: 'Delete',
      message: `${n === 1 ? 'The ticked test' : `The ${n} ticked tests`} and every answer and score are deleted.` }))) return;
    setDelErr(null);
    const failed = (await Promise.allSettled(picked.map((id) => api.remove(id)))).filter((r) => r.status === 'rejected');
    if (failed.length) setDelErr(errText((failed[0] as PromiseRejectedResult).reason, `delete ${failed.length} of the tests`));
    setPicked([]); qc.invalidateQueries({ queryKey: KEYS.list });
  };
  const clear = () => { setStatus(null); setGate(null); setModel(null); setQText(''); setQuery(''); };
  const newTest = (
    <button type="button" disabled={!canEdit} onClick={() => router.push('/ai/evaluations/new')} className={PRIMARY} style={{ background: T.base }}
      title={canEdit ? undefined : 'Starting a test needs the admin:settings:edit permission'} data-action="new">
      <Plus size={14} aria-hidden /> New test
    </button>
  );

  return (
    <div className="flex min-h-0 flex-col" data-ai-evaluations>
      <EvalHeader title="LLM evaluations" sub="Ask a model questions, or take the replies your AI apps really gave, and score the answers."
        actions={(
          <>
            <CostLimit meta={meta.data} />
            {picked.length >= 2 && (
              <Link href={`/ai/evaluations/compare?ids=${picked.join(',')}`} className={BTN} style={{ borderColor: T.base, color: T.base }} data-action="compare">
                <Columns2 size={14} aria-hidden /> Compare {picked.length}
              </Link>
            )}
            {canEdit && picked.length >= 1 && (
              <button type="button" onClick={removePicked} className={BTN} style={{ borderColor: T.border, color: T.danger }} data-action="delete-picked">
                <Trash2 size={14} aria-hidden /> Delete {picked.length}
              </button>
            )}
            {newTest}
          </>
        )} />
      <OneWindow className="pr-1">
        <div className="flex flex-col gap-3 pb-4">
          {delErr && <Failed text={delErr} />}
          {list.isError ? <Failed text={errText(list.error, 'view LLM evaluations')} retry={() => list.refetch()} />
            : list.isLoading ? <Loading what="the tests" />
              : !total ? (
                <div className="flex flex-wrap items-center gap-3 rounded-xl border bg-white px-4 py-4 text-[13px]" style={{ borderColor: T.border, color: T.ink2 }} data-ai-eval-empty="">
                  <FlaskConical size={18} style={{ color: T.base }} aria-hidden />
                  No results yet: start a test and its results appear here.
                  {newTest}
                </div>
              ) : (
                <Box title={`Results (${total})`} icon={FlaskConical} data-ai-eval-list=""
                  sub={picked.length === 1 ? 'Tick one more test to compare, or delete the ticked one.' : 'Click a test for its answers and scores. Tick tests to compare (two or more) or delete them.'}>
                  <div className="flex flex-wrap items-center gap-2 border-b px-3 py-2" style={{ borderColor: T.border, background: T.subtle }}>
                    <form role="search" onSubmit={(e) => { e.preventDefault(); setQuery(qText.trim()); }} className="relative min-w-[180px] flex-1">
                      <Search size={14} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2" style={{ color: T.faint }} aria-hidden />
                      <input value={qText} onChange={(e) => { setQText(e.target.value); if (!e.target.value) setQuery(''); }} onBlur={() => setQuery(qText.trim())}
                        placeholder="Search name, model or question set" aria-label="Search tests" className={`${INPUT} w-full pl-8`} style={{ borderColor: T.border }} />
                    </form>
                    <select value={status} onChange={(e) => setStatus(e.target.value || null)} aria-label="Status" className={`${INPUT} py-1 text-[12px]`} style={{ borderColor: T.border }}>
                      <option value="">Any status</option>
                      {STATUSES.map((s) => <option key={s} value={s}>{STATUS_TONE[s].label} ({list.data?.counts?.[s] ?? 0})</option>)}
                    </select>
                    <select value={gate} onChange={(e) => setGate(e.target.value || null)} aria-label="Result" className={`${INPUT} py-1 text-[12px]`} style={{ borderColor: T.border }}>
                      <option value="">Any result</option><option value="pass">Passed</option><option value="fail">Failed</option><option value="incomplete">Not decided</option>
                    </select>
                    <select value={model} onChange={(e) => setModel(e.target.value || null)} aria-label="Model" className={`${INPUT} max-w-[200px] py-1 text-[12px]`} style={{ borderColor: T.border }}>
                      <option value="">Every model</option>
                      {(list.data?.models ?? []).map((m) => <option key={m} value={m}>{m === 'as-used' ? 'Real usage (as used)' : m}</option>)}
                    </select>
                  </div>
                  <div className="overflow-x-auto">
                    <table className={`w-full min-w-[1080px] table-fixed border-collapse ${DENSE}`} data-ai-eval-table>
                      <colgroup>
                        <col style={{ width: 34 }} /><col style={{ width: 190 }} /><col style={{ width: 200 }} /><col style={{ width: 140 }} /><col style={{ width: 100 }} />
                        <col style={{ width: 90 }} /><col style={{ width: 56 }} /><col /><col style={{ width: 64 }} /><col style={{ width: 112 }} />
                      </colgroup>
                      <thead><tr className="text-left">
                        <Th className={TH}><span className="sr-only">Compare</span></Th><Th className={TH}>Test</Th><Th className={TH}>Source</Th><Th className={TH}>Model</Th>
                        <Th className={TH}>Status</Th><Th className={TH}>Result</Th><Th className={`${TH} text-right`}>Pass</Th><Th className={TH}>Average score</Th>
                        <Th className={`${TH} text-right`}>Cost</Th><Th className={TH}>Started</Th>
                      </tr></thead>
                      <tbody>
                        {rows.map((e) => (
                          <tr key={e.id} className="cursor-pointer border-b border-[#EEF1F4]" data-ai-eval-row={e.id} onClick={() => router.push(`/ai/evaluations/${e.id}`)}>
                            <td className={TD} onClick={(ev) => ev.stopPropagation()}>
                              <input type="checkbox" checked={picked.includes(e.id)} onChange={() => toggle(e.id)} aria-label={`Tick ${e.name}`}
                                disabled={!picked.includes(e.id) && picked.length >= 6} />
                            </td>
                            <td className={TD}>
                              <Link href={`/ai/evaluations/${e.id}`} onClick={(ev) => ev.stopPropagation()} className={`font-semibold text-[#0F172A] hover:underline ${focusRing}`} style={{ overflowWrap: 'anywhere' }}>{e.name}</Link>
                              <div className="text-[11px]" style={{ color: T.muted }}>{kindLabel(e)}{e.source === 'ci' && <span className="ml-1.5 rounded bg-[#EEF2FF] px-1 font-semibold text-[#4338CA]">CI</span>}</div>
                            </td>
                            <td className={TD}><SourceCell e={e} meta={meta.data} /></td>
                            <td className={TD}><ModelCell e={e} /></td>
                            <td className={TD}>
                              <StatusChip s={e.status} cancelling={e.cancel_requested} />
                              {ACTIVE.includes(e.status) && <div className="mt-1"><Progress done={e.done} total={e.total} /></div>}
                            </td>
                            <td className={TD}><GateChip g={e.gate} /></td>
                            <td className={`${TD} text-right tabular-nums`}>{pct(e.pass_rate)}</td>
                            <td className={TD}><MetricChips e={e} /></td>
                            <td className={`${TD} text-right tabular-nums`} title={e.cost_complete ? undefined : 'Some calls have no known price: not counted'}>{usd(e.cost_usd)}{e.cost_usd != null && !e.cost_complete && '+'}</td>
                            <td className={`${TD} text-[11.5px]`}>{when(e.started_at ?? e.created_at)}<div className="text-[11px]" style={{ color: T.muted }}>{e.created_by ?? (e.source === 'ci' ? 'CI pipeline' : '')}</div></td>
                          </tr>
                        ))}
                        {!rows.length && (
                          <tr><td colSpan={10} className={`${TD} py-8 text-center`} style={{ color: T.muted }}>
                            No test matches these filters.{' '}
                            <button type="button" onClick={clear} className={`inline-flex items-center gap-1 font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}><X size={12} aria-hidden />Clear the filters</button>
                          </td></tr>
                        )}
                      </tbody>
                    </table>
                  </div>
                </Box>
              )}
        </div>
      </OneWindow>
      <ConfirmHost />
    </div>
  );
}
