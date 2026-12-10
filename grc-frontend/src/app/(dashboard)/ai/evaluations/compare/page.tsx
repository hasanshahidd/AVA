'use client';

/** Two to six LLM evaluation experiments side by side (plan §8.22): gate, pass rate, each scorer's mean (best
 *  marked), then every prompt with each experiment's result; a prompt opens to show the answers next to each other. */
import { Fragment, useState, type ReactNode } from 'react';
import Link from 'next/link';
import { useSearchParams } from 'next/navigation';
import { useQuery } from '@tanstack/react-query';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { OneWindow } from '@/components/interactive/OneWindow';
import { focusRing, T } from '@/lib/interactive/tokens';
import { Box, DENSE } from '../../../admin/ai-guardrails/_box';
import { api, catLabel, errText, pct, score, usd, type ExperimentFull, type MetricResult } from '../_api';
import { Chip, EvalHeader, Failed, GateChip, Loading, TD, TH } from '../_ui';
import { BrandLogo } from '@/components/ui/BrandLogo';

function Cell({ r }: { r?: MetricResult }) {
  if (!r) return <span style={{ color: T.faint }}>—</span>;
  if (r.status === 'error') return <span className="text-[11px] font-semibold" style={{ color: T.danger }}>error</span>;
  if (r.status === 'n/a') return <span className="text-[11px]" style={{ color: T.faint }}>n/a</span>;
  return <span className="tabular-nums font-semibold" style={{ color: r.passed ? T.success : T.danger }}>{score(r.score)}</span>;
}

export default function ComparePage() {
  const params = useSearchParams();
  const ids = (params?.get('ids') ?? '').split(',').map(Number).filter((n) => Number.isInteger(n) && n > 0);
  const q = useQuery({ queryKey: ['ai-evals', 'compare', ids.join(',')], queryFn: () => api.compare(ids), enabled: ids.length >= 2 });
  const [openRow, setOpenRow] = useState<string | null>(null);
  const [onlyDiff, setOnlyDiff] = useState(false);

  const header = <EvalHeader title="Compare experiments" sub="The same prompts, side by side." />;
  if (ids.length < 2) return <div>{header}<Failed text="Pick at least two experiments on the Experiments page to compare them." /></div>;
  if (q.isError) return <div>{header}<Failed text={errText(q.error, 'compare these experiments')} retry={() => q.refetch()} /></div>;
  if (!q.data) return <div>{header}<Loading what="the comparison" /></div>;
  const exps = q.data.experiments;
  const keys = Array.from(new Map(exps.flatMap((e) => e.scorers.map((s) => [s.key, s] as const))).values());
  const best = (vals: (number | null)[], higher: boolean) => {
    const ok = vals.filter((v): v is number => v != null);
    return ok.length > 1 ? (higher ? Math.max(...ok) : Math.min(...ok)) : null;
  };
  const prompts = q.data.prompts.filter((p) => !onlyDiff || new Set(exps.map((e) => String(p.results[String(e.id)]?.passed ?? 'x'))).size > 1);
  const col = (e: ExperimentFull) => (
    <th key={e.id} className={`${TH} min-w-[150px]`}>
      <Link href={`/ai/evaluations/${e.id}`} className={`normal-case tracking-normal hover:underline ${focusRing}`} style={{ color: T.text }}>
        <span className="block text-[12px] font-semibold" style={{ overflowWrap: 'anywhere' }}>{e.name}</span>
        <span className="flex items-center gap-1 font-mono text-[11px] font-normal" style={{ color: T.muted }}><BrandLogo kind="model" id={e.target.model} name={e.target.model} size={14} decorative />{e.target.model}</span>
      </Link>
    </th>
  );
  const rowsOf = (label: string, vals: ReactNode[], sub?: string) => (
    <tr className="border-b border-[#EEF1F4]"><td className={TD}><b style={{ color: T.text }}>{label}</b>{sub && <div className="text-[11px]" style={{ color: T.muted }}>{sub}</div>}</td>
      {vals.map((v, i) => <td key={exps[i].id} className={TD}>{v}</td>)}</tr>
  );
  const passBest = best(exps.map((e) => e.pass_rate), true);
  const datasets = new Set(exps.map((e) => `${e.dataset.id}:${e.dataset.version}`));

  return (
    <div className="flex min-h-0 flex-col" data-ai-eval-compare>
      {header}
      <OneWindow className="pr-1">
        <div className="flex flex-col gap-3 pb-4">
          {datasets.size > 1 && (
            <p className="m-0 rounded-md border px-3 py-2 text-[12.5px]" style={{ borderColor: '#FDE68A', background: '#FFFBEB', color: T.warning }}>
              These experiments ran different datasets or dataset versions: prompts are matched by their id, and a prompt only one of them ran shows — for the others.
            </p>
          )}
          <Box title="Summary" sub="The best value of each row is bold." data-ai-eval-compare-summary="">
            <div className="overflow-x-auto">
              <table className={`w-full border-collapse ${DENSE}`}>
                <thead><tr className="text-left text-[10.5px] uppercase tracking-[.04em]"><th className={`${TH} w-[200px]`}>Measure</th>{exps.map(col)}</tr></thead>
                <tbody>
                  {rowsOf('Gate', exps.map((e) => <GateChip key={e.id} g={e.gate} />))}
                  {rowsOf('Pass rate', exps.map((e) => <span key={e.id} className={`tabular-nums ${e.pass_rate != null && e.pass_rate === passBest ? 'font-bold' : ''}`}>{pct(e.pass_rate, 1)}</span>), 'Prompts passing every scorer')}
                  {keys.map((s) => {
                    const vals = exps.map((e) => e.summary[s.key]?.mean ?? null);
                    const b = best(vals, s.direction === 'higher');
                    return (
                      <Fragment key={s.key}>
                        {rowsOf(s.name, exps.map((e, i) => {
                          const m = e.summary[s.key];
                          if (!m) return <span key={e.id} style={{ color: T.faint }}>not scored</span>;
                          return (
                            <span key={e.id} className={`tabular-nums ${vals[i] != null && vals[i] === b ? 'font-bold' : ''}`} style={{ color: m.pass == null ? T.muted : m.pass ? T.success : T.danger }}>
                              {score(m.mean)} <span className="text-[11px] font-normal" style={{ color: T.muted }}>({m.direction === 'higher' ? '≥' : '≤'} {m.threshold})</span>
                            </span>
                          );
                        }), s.direction === 'higher' ? 'higher is better' : 'lower is better')}
                      </Fragment>
                    );
                  })}
                  {rowsOf('Guardrails would block', exps.map((e) => <span key={e.id} className="tabular-nums">{e.guardrails?.would_block ?? 0} of {e.done}</span>))}
                  {rowsOf('Errors', exps.map((e) => <span key={e.id} className="tabular-nums">{e.errors}</span>))}
                  {rowsOf('Cost', exps.map((e) => <span key={e.id} className="tabular-nums">{usd(e.cost_usd)}{e.cost_usd != null && !e.cost_complete ? '+' : ''}</span>))}
                  {rowsOf('Dataset', exps.map((e) => <span key={e.id}>{e.dataset.name} v{e.dataset.version}</span>))}
                  {rowsOf('Judge', exps.map((e) => <span key={e.id} className="font-mono text-[11.5px]">{e.judge.model}</span>))}
                </tbody>
              </table>
            </div>
          </Box>

          <Box title={`Prompts (${prompts.length})`} sub="Open a prompt to read the answers next to each other." data-ai-eval-compare-prompts=""
            right={(
              <label className="flex items-center gap-1.5 text-[12px] font-semibold" style={{ color: T.ink2 }}>
                <input type="checkbox" checked={onlyDiff} onChange={(e) => setOnlyDiff(e.target.checked)} /> Only where the results differ
              </label>
            )}>
            <div className="overflow-x-auto">
              <table className={`w-full border-collapse ${DENSE}`}>
                <thead><tr className="text-left text-[10.5px] uppercase tracking-[.04em]"><th className={`${TH} w-[34%]`}>Prompt</th>{exps.map(col)}</tr></thead>
                <tbody>
                  {prompts.map((p) => {
                    const key = p.item_id ?? p.input;
                    const isOpen = openRow === key;
                    return (
                      <Fragment key={key}>
                        <tr tabIndex={0} aria-expanded={isOpen} onClick={() => setOpenRow(isOpen ? null : key)}
                          onKeyDown={(ev) => { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); setOpenRow(isOpen ? null : key); } }}
                          className={`cursor-pointer border-b border-[#EEF1F4] hover:bg-[#F7FAFC] ${focusRing}`}>
                          <td className={TD}>
                            <div className="flex items-start gap-1">
                              {isOpen ? <ChevronDown size={14} className="mt-0.5 shrink-0" aria-hidden /> : <ChevronRight size={14} className="mt-0.5 shrink-0" aria-hidden />}
                              <div className="min-w-0">
                                <div className="line-clamp-2 font-semibold" style={{ color: T.text, overflowWrap: 'anywhere' }}>{p.input}</div>
                                <div className="text-[11px]" style={{ color: T.muted }}>{catLabel(p.category)}{p.item_id ? ` · ${p.item_id}` : ''}</div>
                              </div>
                            </div>
                          </td>
                          {exps.map((e) => {
                            const r = p.results[String(e.id)];
                            if (!r) return <td key={e.id} className={TD} style={{ color: T.faint }}>—</td>;
                            return (
                              <td key={e.id} className={TD}>
                                {r.passed == null ? <Chip ink={T.muted} bg={T.subtle}>{r.status === 'error' ? 'Model error' : '—'}</Chip> : r.passed ? <Chip ink={T.success} bg="#ECFDF5">Pass</Chip> : <Chip ink={T.danger} bg="#FDECEC">Fail</Chip>}
                                <div className="mt-0.5 flex flex-wrap gap-x-2 text-[11px]">
                                  {keys.filter((s) => r.metrics[s.key]).map((s) => <span key={s.key} title={s.name}>{s.name.split(' ')[0]} <Cell r={r.metrics[s.key]} /></span>)}
                                </div>
                              </td>
                            );
                          })}
                        </tr>
                        {isOpen && (
                          <tr className="border-b border-[#EEF1F4]" style={{ background: T.subtle }}>
                            <td className={`${TD} text-[11.5px]`}><pre className="m-0 whitespace-pre-wrap" style={{ color: T.ink2 }}>{p.input}</pre></td>
                            {exps.map((e) => {
                              const r = p.results[String(e.id)];
                              return (
                                <td key={e.id} className={TD}>
                                  <pre className="m-0 max-h-[240px] overflow-auto whitespace-pre-wrap rounded border bg-white px-2 py-1.5 text-[11.5px]" style={{ borderColor: T.border, color: r?.status === 'error' ? T.danger : T.text }}>
                                    {r ? r.output ?? (r.status === 'error' ? 'The model returned an error.' : '') : 'Not in this experiment.'}
                                  </pre>
                                  {r?.latency_ms != null && <div className="mt-0.5 text-[11px]" style={{ color: T.muted }}>{(r.latency_ms / 1000).toFixed(1)} s · {usd(r.cost_usd)}</div>}
                                </td>
                              );
                            })}
                          </tr>
                        )}
                      </Fragment>
                    );
                  })}
                  {!prompts.length && <tr><td colSpan={1 + exps.length} className={`${TD} py-6 text-center`} style={{ color: T.muted }}>{onlyDiff ? 'Every prompt has the same result in each experiment.' : 'No prompt results yet.'}</td></tr>}
                </tbody>
              </table>
            </div>
          </Box>
        </div>
      </OneWindow>
    </div>
  );
}
