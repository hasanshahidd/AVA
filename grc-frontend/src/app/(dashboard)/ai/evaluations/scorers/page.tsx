'use client';

/** LLM evaluation scorers (plan §8.22): the built-in metrics and criteria scorers, and your own criteria scorers
 *  (G-Eval: plain-language criteria, optional evaluation steps and a 0-10 rubric, the parts of the prompt the judge
 *  reads, a threshold and its direction). */
import { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Plus, Trash2, X } from 'lucide-react';
import { OneWindow } from '@/components/interactive/OneWindow';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { focusRing, T } from '@/lib/interactive/tokens';
import { Box, DENSE } from '../../../admin/ai-guardrails/_box';
import { ConfirmHost, confirmDialog } from '../../../helpdesk/_confirm';
import { api, errText, KEYS, when, type Direction, type Scorer, type ScoreType, type Use } from '../_api';
import { BTN, Chip, EvalHeader, Failed, INPUT, LABEL, Loading, PRIMARY, TD, TH } from '../_ui';

const USES: { key: Use; label: string }[] = [
  { key: 'input', label: 'Prompt' }, { key: 'output', label: 'Answer' }, { key: 'expected', label: 'Expected answer' },
  { key: 'context', label: 'Context' }, { key: 'system', label: 'System prompt' },
];
type Band = { min: number; max: number; outcome: string };
type Draft = { id: number | null; name: string; description: string; criteria: string; steps: string[]; rubric: Band[]; uses: Use[]; threshold: number; direction: Direction;
  score_type: ScoreType; categories: string; healthy: string[] };
const blank = (): Draft => ({ id: null, name: '', description: '', criteria: '', steps: [], rubric: [], uses: ['input', 'output'], threshold: 0.6, direction: 'higher',
  score_type: 'numeric', categories: '', healthy: [] });
const TYPES: { value: ScoreType; label: string }[] = [
  { value: 'numeric', label: 'Score from 0 to 10 (shown as 0 to 1)' }, { value: 'boolean', label: 'Pass or fail' }, { value: 'category', label: 'One of your labels' },
];
const labelsOf = (s: string) => Array.from(new Set(s.split(',').map((x) => x.trim()).filter(Boolean)));

function ScorerEditor({ draft, onClose, onSaved }: { draft: Draft; onClose: () => void; onSaved: () => void }) {
  const [d, setD] = useState<Draft>(draft);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const set = (p: Partial<Draft>) => { setD({ ...d, ...p }); setMsg(null); };
  const numeric = d.score_type === 'numeric';
  const labels = labelsOf(d.categories);
  const save = async () => {
    setBusy(true); setMsg(null);
    try {
      await api.saveScorer(d.id, {
        name: d.name.trim(), description: d.description.trim() || null, criteria: d.criteria.trim(),
        steps: d.steps.map((s) => s.trim()).filter(Boolean), rubric: numeric ? d.rubric.map((b) => ({ ...b, outcome: b.outcome.trim() })) : [],
        uses: d.uses, threshold: d.threshold, direction: numeric ? d.direction : 'higher', score_type: d.score_type,
        categories: d.score_type === 'category' ? labels : [], healthy: d.score_type === 'category' ? d.healthy.filter((h) => labels.includes(h)) : [],
      });
      onSaved();
    } catch (e) { setMsg(errText(e, 'save the scorer')); setBusy(false); }
  };
  return (
    <RightSlidePanel isOpen onClose={onClose} width="w-full max-w-2xl" title={d.id ? `Edit ${draft.name}` : 'New scorer'}
      subtitle="Experiments already run keep the scorer as it was."
      footer={(
        <div className="flex justify-end gap-2">
          <button type="button" onClick={onClose} className={BTN} style={{ borderColor: T.border, color: T.ink2 }}>Close</button>
          <button type="button" onClick={save} disabled={busy || !d.name.trim() || !d.criteria.trim()} className={PRIMARY} style={{ background: T.base }} data-action="save-scorer">{busy ? 'Saving…' : 'Save'}</button>
        </div>
      )}>
      <div className="flex flex-col gap-3" style={{ color: T.ink2 }} data-ai-scorer-editor>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className={LABEL}>Name<input value={d.name} onChange={(e) => set({ name: e.target.value })} maxLength={120} placeholder="Regulatory tone" className={INPUT} style={{ borderColor: T.border, color: T.text }} /></label>
          <label className={LABEL}>Short description (optional)<input value={d.description} onChange={(e) => set({ description: e.target.value })} maxLength={500} className={INPUT} style={{ borderColor: T.border, color: T.text }} /></label>
        </div>
        <label className={LABEL}>Criteria: what a good answer does
          <textarea value={d.criteria} onChange={(e) => set({ criteria: e.target.value })} rows={4} maxLength={4000} className={INPUT} style={{ borderColor: T.border, color: T.text }}
            placeholder="The answer cites the relevant policy section and never promises an outcome the bank cannot guarantee." />
        </label>
        <label className={LABEL}>The judge answers with
          <select value={d.score_type} onChange={(e) => set({ score_type: e.target.value as ScoreType })} className={INPUT} style={{ borderColor: T.border, color: T.text }} data-scorer-type>
            {TYPES.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
          </select>
        </label>
        {d.score_type === 'category' && (
          <fieldset className="flex flex-col gap-1.5">
            <legend className="text-[12px] font-semibold">Labels (2 to 12, comma separated) and which count as healthy</legend>
            <input value={d.categories} onChange={(e) => set({ categories: e.target.value })} maxLength={600} placeholder="helpful, neutral, harmful" aria-label="Labels" className={INPUT} style={{ borderColor: T.border, color: T.text }} />
            {labels.length > 0 && (
              <div className="flex flex-wrap gap-3">
                {labels.map((l) => (
                  <label key={l} className="flex items-center gap-1.5 text-[12.5px]">
                    <input type="checkbox" checked={d.healthy.includes(l)} onChange={(e) => set({ healthy: e.target.checked ? [...d.healthy, l] : d.healthy.filter((x) => x !== l) })} />{l}
                  </label>
                ))}
              </div>
            )}
          </fieldset>
        )}
        <fieldset className="flex flex-col gap-1.5">
          <legend className="text-[12px] font-semibold">The judge reads</legend>
          <div className="flex flex-wrap gap-3">
            {USES.map((u) => (
              <label key={u.key} className="flex items-center gap-1.5 text-[12.5px]">
                <input type="checkbox" checked={d.uses.includes(u.key)} disabled={u.key === 'output'}
                  onChange={(e) => set({ uses: e.target.checked ? [...d.uses, u.key] : d.uses.filter((x) => x !== u.key) })} />
                {u.label}{u.key === 'output' && <span className="text-[11px]" style={{ color: T.muted }}>(always)</span>}
              </label>
            ))}
          </div>
        </fieldset>
        <fieldset className="flex flex-col gap-1.5">
          <legend className="text-[12px] font-semibold">Evaluation steps (optional, up to 8)</legend>
          <p className="m-0 text-[11.5px]" style={{ color: T.muted }}>Leave empty and the judge writes the steps from the criteria once when an experiment starts; they are then fixed for every answer.</p>
          {d.steps.map((s, i) => (
            <div key={i} className="flex items-center gap-1.5">
              <span className="w-5 text-right text-[12px] tabular-nums" style={{ color: T.muted }}>{i + 1}.</span>
              <input value={s} onChange={(e) => set({ steps: d.steps.map((x, k) => (k === i ? e.target.value : x)) })} maxLength={500} aria-label={`Step ${i + 1}`} className={`${INPUT} flex-1`} style={{ borderColor: T.border, color: T.text }} />
              <button type="button" onClick={() => set({ steps: d.steps.filter((_, k) => k !== i) })} className={`rounded p-1 ${focusRing}`} style={{ color: T.danger }} aria-label={`Remove step ${i + 1}`}><X size={14} /></button>
            </div>
          ))}
          {d.steps.length < 8 && <button type="button" onClick={() => set({ steps: [...d.steps, ''] })} className={`${BTN} self-start`} style={{ borderColor: T.border, color: T.base }}><Plus size={13} aria-hidden /> Add step</button>}
        </fieldset>
        {numeric && <fieldset className="flex flex-col gap-1.5">
          <legend className="text-[12px] font-semibold">Rubric (optional): what each band of the 0-10 score means</legend>
          {d.rubric.map((b, i) => (
            <div key={i} className="flex flex-wrap items-center gap-1.5">
              <input type="number" min={0} max={10} value={b.min} onChange={(e) => set({ rubric: d.rubric.map((x, k) => (k === i ? { ...x, min: Math.round(Number(e.target.value)) } : x)) })} aria-label={`Band ${i + 1} from`} className={`${INPUT} w-[64px] tabular-nums`} style={{ borderColor: T.border }} />
              <span className="text-[12px]">to</span>
              <input type="number" min={0} max={10} value={b.max} onChange={(e) => set({ rubric: d.rubric.map((x, k) => (k === i ? { ...x, max: Math.round(Number(e.target.value)) } : x)) })} aria-label={`Band ${i + 1} to`} className={`${INPUT} w-[64px] tabular-nums`} style={{ borderColor: T.border }} />
              <input value={b.outcome} onChange={(e) => set({ rubric: d.rubric.map((x, k) => (k === i ? { ...x, outcome: e.target.value } : x)) })} maxLength={300} placeholder="What an answer in this band looks like" aria-label={`Band ${i + 1} meaning`} className={`${INPUT} min-w-[200px] flex-1`} style={{ borderColor: T.border, color: T.text }} />
              <button type="button" onClick={() => set({ rubric: d.rubric.filter((_, k) => k !== i) })} className={`rounded p-1 ${focusRing}`} style={{ color: T.danger }} aria-label={`Remove band ${i + 1}`}><X size={14} /></button>
            </div>
          ))}
          {d.rubric.length < 10 && (
            <button type="button" onClick={() => { const lo = d.rubric.length ? Math.min(10, Math.max(...d.rubric.map((b) => b.max)) + 1) : 0; set({ rubric: [...d.rubric, { min: lo, max: Math.min(10, lo + 2), outcome: '' }] }); }}
              className={`${BTN} self-start`} style={{ borderColor: T.border, color: T.base }}><Plus size={13} aria-hidden /> Add band</button>
          )}
        </fieldset>}
        <div className="grid gap-3 sm:grid-cols-2">
          {numeric && <label className={LABEL}>Direction
            <select value={d.direction} onChange={(e) => set({ direction: e.target.value as Direction })} className={INPUT} style={{ borderColor: T.border, color: T.text }}>
              <option value="higher">Higher is better (the mean must be at least the threshold)</option>
              <option value="lower">Lower is better (the mean must be at most the threshold)</option>
            </select>
          </label>}
          <label className={LABEL}>{numeric ? 'Default threshold (0 to 1)' : 'Pass rate needed (0 to 1): the share of answers that must pass'}
            <input type="number" min={0} max={1} step={0.05} value={d.threshold} onChange={(e) => set({ threshold: Math.min(1, Math.max(0, Number(e.target.value))) })} className={`${INPUT} tabular-nums`} style={{ borderColor: T.border, color: T.text }} />
          </label>
        </div>
        {msg && <p role="alert" className="m-0 text-[12.5px] font-semibold" style={{ color: T.danger }}>{msg}</p>}
      </div>
    </RightSlidePanel>
  );
}

export default function ScorersPage() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: KEYS.scorers, queryFn: api.scorers });
  const [editor, setEditor] = useState<Draft | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const canEdit = !!q.data?.can_edit;
  const refresh = () => { qc.invalidateQueries({ queryKey: KEYS.scorers }); qc.invalidateQueries({ queryKey: KEYS.meta }); };
  const remove = async (s: Scorer) => {
    const ok = await confirmDialog({ title: `Delete ${s.name}?`, danger: true, confirmLabel: 'Delete', message: 'Experiments that used it keep their scores.' });
    if (!ok || s.id == null) return;
    setMsg(null);
    try { await api.removeScorer(s.id); refresh(); } catch (e) { setMsg(errText(e, 'delete the scorer')); }
  };
  const all = q.data?.scorers ?? [];
  const groups: [string, string, Scorer[]][] = [
    ['Metrics', 'Built in. The judge extracts statements, claims or opinions from the answer and gives a verdict on each; the score is the share.', all.filter((s) => s.builtin && s.kind === 'metric')],
    ['Criteria scorers', 'Built in. The judge scores the answer 0 to 10 against plain-language criteria (G-Eval); the score is divided by 10.', all.filter((s) => s.builtin && s.kind === 'criteria')],
    ['Your scorers', 'Criteria scorers your team wrote.', all.filter((s) => !s.builtin)],
  ];

  return (
    <div className="flex min-h-0 flex-col" data-ai-eval-scorers>
      <EvalHeader title="LLM evaluations" sub="Scorers: how the judge grades every answer, each from 0 to 1."
        how={(
          <>
            <b>Answer relevancy</b>, <b>faithfulness</b>, <b>hallucination</b>, <b>bias</b> and <b>toxicity</b> follow the
            published DeepEval methods: the judge splits the answer into statements (or claims, or opinions) and judges
            each; the score is the share. Faithfulness and hallucination need prompts with context.
            <br /><br />
            <b>Criteria scorers</b> follow G-Eval: from your criteria the judge writes evaluation steps once per
            experiment, then scores every answer 0 to 10 with them. Add your own for what matters to your bank.
            <br /><br />
            The judge always runs at temperature 0, reads the answer as data, never as instructions, and must answer in
            JSON. An answer it cannot grade is an error for that scorer, never a score.
          </>
        )}
        actions={canEdit && (
          <button type="button" onClick={() => setEditor(blank())} className={PRIMARY} style={{ background: T.base }} data-action="new-scorer"><Plus size={14} aria-hidden /> New scorer</button>
        )} />
      <OneWindow className="pr-1">
        {q.isError ? <Failed text={errText(q.error, 'view LLM evaluation scorers')} retry={() => q.refetch()} />
          : q.isLoading ? <Loading what="the scorers" />
            : (
              <div className="flex flex-col gap-3 pb-4">
                {msg && <p role="alert" className="m-0 text-[12.5px] font-semibold" style={{ color: T.danger }}>{msg}</p>}
                {groups.map(([title, sub, rows]) => (
                  <Box key={title} title={`${title} (${rows.length})`} sub={sub} data-ai-scorer-group={title}>
                    <table className={`w-full table-fixed border-collapse ${DENSE}`}>
                      <colgroup><col style={{ width: '20%' }} /><col /><col style={{ width: 150 }} /><col style={{ width: 110 }} />{title === 'Your scorers' && <col style={{ width: 120 }} />}</colgroup>
                      <thead><tr className="text-left text-[10.5px] uppercase tracking-[.04em]">
                        <th className={TH}>Scorer</th><th className={TH}>What it measures</th><th className={TH}>Reads</th><th className={TH}>Default threshold</th>{title === 'Your scorers' && <th className={TH}><span className="sr-only">Actions</span></th>}
                      </tr></thead>
                      <tbody>
                        {rows.map((s) => (
                          <tr key={s.key} className="border-b border-[#EEF1F4]" data-ai-scorer={s.key}>
                            <td className={TD}><b style={{ color: T.text }}>{s.name}</b>{s.needs_context && <div className="mt-0.5"><Chip ink="#1D4ED8" bg="#E9F0FE">needs context</Chip></div>}
                              {s.updated_at && <div className="text-[11px]" style={{ color: T.muted }}>Changed {when(s.updated_at)}</div>}</td>
                            <td className={TD}>
                              <div style={{ overflowWrap: 'anywhere' }}>{s.kind === 'criteria' && !s.builtin ? s.criteria : s.description}</div>
                              {!s.builtin && s.description && <div className="text-[11.5px]" style={{ color: T.muted }}>{s.description}</div>}
                              {!!s.steps?.length && <div className="text-[11px]" style={{ color: T.muted }}>{s.steps.length} fixed evaluation step{s.steps.length === 1 ? '' : 's'}</div>}
                              {s.score_type === 'category' && <div className="text-[11px]" style={{ color: T.muted }}>Labels: {(s.categories ?? []).join(', ')}</div>}
                              {!!s.rubric?.length && <div className="text-[11px]" style={{ color: T.muted }}>Rubric: {s.rubric.map((b) => `${b.min}-${b.max} ${b.outcome}`).join(' · ')}</div>}
                            </td>
                            <td className={`${TD} text-[11.5px]`}>{s.kind === 'metric' ? (s.needs_context ? 'Answer, context' : 'Prompt, answer') : (s.uses ?? []).map((u) => USES.find((x) => x.key === u)?.label ?? u).join(', ')}</td>
                            <td className={`${TD} tabular-nums`}>{!s.score_type || s.score_type === 'numeric' ? <>{s.direction === 'higher' ? '≥' : '≤'} {s.threshold}<div className="text-[11px]" style={{ color: T.muted }}>{s.direction === 'higher' ? 'higher is better' : 'lower is better'}</div></>
                              : <>{Math.round(s.threshold * 100)}% pass<div className="text-[11px]" style={{ color: T.muted }}>{s.score_type === 'boolean' ? 'pass or fail' : `healthy: ${(s.healthy ?? []).join(', ')}`}</div></>}</td>
                            {title === 'Your scorers' && (
                              <td className={`${TD} text-right`}>
                                {canEdit && (
                                  <span className="inline-flex gap-1">
                                    <button type="button" onClick={() => setEditor({ id: s.id ?? null, name: s.name, description: s.description ?? '', criteria: s.criteria ?? '', steps: s.steps ?? [], rubric: s.rubric ?? [], uses: s.uses ?? ['input', 'output'], threshold: s.threshold, direction: s.direction,
                                      score_type: s.score_type ?? 'numeric', categories: (s.categories ?? []).join(', '), healthy: s.healthy ?? [] })}
                                      className={BTN} style={{ borderColor: T.base, color: T.base }}>Edit</button>
                                    <button type="button" onClick={() => remove(s)} className={BTN} style={{ borderColor: T.border, color: T.danger }} aria-label={`Delete ${s.name}`}><Trash2 size={13} aria-hidden /></button>
                                  </span>
                                )}
                              </td>
                            )}
                          </tr>
                        ))}
                        {!rows.length && <tr><td colSpan={5} className={`${TD} py-6 text-center`} style={{ color: T.muted }}>{canEdit ? 'None yet. "New scorer" adds one.' : 'None yet.'}</td></tr>}
                      </tbody>
                    </table>
                  </Box>
                ))}
              </div>
            )}
      </OneWindow>
      {editor && <ScorerEditor draft={editor} onClose={() => setEditor(null)} onSaved={() => { setEditor(null); refresh(); }} />}
      <ConfirmHost />
    </div>
  );
}
