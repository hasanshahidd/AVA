'use client';

/** New LLM evaluation experiment (plan §8.22): 1 model under test, 2 dataset, 3 judge, 4 scorers and thresholds with
 *  the cost estimate, then start. ?target={connection id} preselects the model connection; ?from={experiment id}
 *  copies an experiment's set-up. */
import { useEffect, useMemo, useState } from 'react';
import Link from 'next/link';
import { useRouter, useSearchParams } from 'next/navigation';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowLeft, ArrowRight, Check, Play } from 'lucide-react';
import { OneWindow } from '@/components/interactive/OneWindow';
import { focusRing, T } from '@/lib/interactive/tokens';
import { Box } from '../../../admin/ai-guardrails/_box';
import { api, catLabel, errText, KEYS, usd, type Estimate, type ExperimentBody, type Meta, type Scorer } from '../_api';
import { BTN, EvalHeader, Failed, INPUT, LABEL, Loading, PRIMARY } from '../_ui';

type Picked = Record<string, number>;   // scorer key -> threshold
type Form = {
  name: string; description: string; target: number | null; targetModel: string; system: string;
  dataset: number | null; version: number | null; judge: number | null; judgeModel: string; scorers: Picked;
};
const STEPS = ['Model under test', 'Dataset', 'Judge', 'Scorers'] as const;
const DEFAULT_SCORERS = ['answer_relevancy', 'bias', 'toxicity', 'role_adherence'];

function ModelPick({ meta, conn, model, onConn, onModel, idp }: {
  meta: Meta; conn: number | null; model: string; onConn: (v: number | null) => void; onModel: (v: string) => void; idp: string;
}) {
  const c = meta.connections.find((x) => x.id === conn);
  return (
    <div className="grid gap-3 sm:grid-cols-2">
      <label className={LABEL} htmlFor={`${idp}-conn`}>Model connection
        <select id={`${idp}-conn`} value={conn ?? ''} onChange={(e) => onConn(e.target.value ? Number(e.target.value) : null)} className={INPUT} style={{ borderColor: T.border, color: T.text }}>
          <option value="">Choose a connection…</option>
          {meta.connections.map((x) => <option key={x.id} value={x.id}>{x.name} ({x.provider_label})</option>)}
        </select>
      </label>
      <label className={LABEL} htmlFor={`${idp}-model`}>{c?.provider === 'azure_openai' ? 'Deployment' : 'Model'}
        {c && c.models.length > 0 ? (
          <select id={`${idp}-model`} value={model} onChange={(e) => onModel(e.target.value)} className={`${INPUT} font-mono`} style={{ borderColor: T.border, color: T.text }}>
            <option value="">Choose a model…</option>
            {c.models.map((m) => <option key={m} value={m}>{m}</option>)}
          </select>
        ) : (
          <input id={`${idp}-model`} value={model} onChange={(e) => onModel(e.target.value.trim())} disabled={!c} placeholder={c ? 'Model name, as the service calls it' : 'Choose a connection first'}
            className={`${INPUT} font-mono`} style={{ borderColor: T.border, color: T.text }} autoComplete="off" spellCheck={false} />
        )}
      </label>
    </div>
  );
}

function StepNav({ step, setStep, ok }: { step: number; setStep: (n: number) => void; ok: boolean[] }) {
  return (
    <ol className="flex flex-wrap gap-1.5" aria-label="Steps">
      {STEPS.map((s, i) => {
        const reach = i === 0 || ok.slice(0, i).every(Boolean);
        const on = step === i;
        return (
          <li key={s}>
            <button type="button" disabled={!reach} onClick={() => setStep(i)} aria-current={on ? 'step' : undefined}
              className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[12px] font-semibold disabled:cursor-not-allowed disabled:opacity-50 ${focusRing}`}
              style={{ borderColor: on ? T.base : T.border, background: on ? T.base : ok[i] ? T.soft : '#fff', color: on ? '#fff' : ok[i] ? T.base : T.ink2 }}>
              <span className="grid h-4 w-4 place-items-center rounded-full text-[10px]" style={{ background: on ? 'rgba(255,255,255,.25)' : ok[i] ? T.base : T.track, color: on || ok[i] ? '#fff' : T.muted }}>
                {ok[i] && !on ? <Check size={10} aria-hidden /> : i + 1}
              </span>
              {s}
            </button>
          </li>
        );
      })}
    </ol>
  );
}

function ScorerRow({ s, on, threshold, disabled, why, toggle, setThreshold }: {
  s: Scorer; on: boolean; threshold: number; disabled: boolean; why?: string; toggle: () => void; setThreshold: (v: number) => void;
}) {
  const id = `scorer-${s.key.replace(/\W/g, '-')}`;
  return (
    <li className="flex flex-wrap items-start gap-3 border-b px-3 py-2 last:border-b-0" style={{ borderColor: T.line, opacity: disabled ? 0.55 : 1 }}>
      <input id={id} type="checkbox" checked={on} disabled={disabled} onChange={toggle} className="mt-1" />
      <label htmlFor={id} className="min-w-0 flex-1 cursor-pointer">
        <span className="text-[12.5px] font-semibold" style={{ color: T.text }}>{s.name}</span>
        <span className="ml-2 text-[11px]" style={{ color: T.muted }}>{s.direction === 'higher' ? 'higher is better' : 'lower is better'}{s.builtin ? '' : ' · your scorer'}</span>
        <p className="m-0 text-[11.5px] leading-snug" style={{ color: T.muted }}>{why ?? s.description}</p>
      </label>
      <label className="flex shrink-0 items-center gap-1.5 text-[11.5px] font-semibold" style={{ color: T.ink2 }}>
        {s.direction === 'higher' ? 'At least' : 'At most'}
        <input type="number" min={0} max={1} step={0.05} value={threshold} disabled={!on}
          onChange={(e) => setThreshold(Math.min(1, Math.max(0, Number(e.target.value))))}
          aria-label={`${s.name} threshold`} className={`${INPUT} w-[72px] py-1 text-right tabular-nums`} style={{ borderColor: T.border }} />
      </label>
    </li>
  );
}

function EstimateBox({ e, loading, err, limit }: { e?: Estimate; loading: boolean; err: string | null; limit: number }) {
  return (
    <Box title="Cost estimate" sub="Before the experiment starts. Token counts are estimated from the prompt lengths." data-ai-eval-estimate="">
      <div className="p-3 text-[12.5px]" style={{ color: T.ink2 }}>
        {err ? <p className="m-0" style={{ color: T.danger }}>{err}</p> : loading || !e ? <p className="m-0" style={{ color: T.muted }}>Estimating…</p> : (
          <>
            <div className="grid grid-cols-2 gap-x-6 gap-y-1 sm:grid-cols-4">
              <div><div className="text-[11px]" style={{ color: T.muted }}>Prompts</div><b className="tabular-nums">{e.prompts}</b></div>
              <div><div className="text-[11px]" style={{ color: T.muted }}>Judge calls</div><b className="tabular-nums">{e.judge_calls.toLocaleString()}</b></div>
              <div><div className="text-[11px]" style={{ color: T.muted }}>Tokens (about)</div><b className="tabular-nums">{(e.tokens.target_in + e.tokens.target_out + e.tokens.judge_in + e.tokens.judge_out).toLocaleString()}</b></div>
              <div><div className="text-[11px]" style={{ color: T.muted }}>Total (about)</div><b className="tabular-nums" style={{ color: T.text }}>{e.total_usd == null ? 'No price known' : `${usd(e.total_usd)}${e.complete ? '' : ' +'}`}</b></div>
            </div>
            <p className="m-0 mt-1.5 text-[11.5px]" style={{ color: T.muted }}>Model under test {usd(e.target_usd)} · judge {usd(e.judge_usd)}</p>
            <p className="m-0 mt-1.5 text-[11.5px]" style={{ color: T.muted }} data-ai-eval-limit={limit}>
              This workspace&apos;s limit is {usd(limit)} per experiment. A running experiment stops at 1.5 times its estimate or at the limit, whichever is higher, and at the workspace&apos;s monthly AI limit.
            </p>
            {e.notes.map((n) => <p key={n} className="m-0 mt-1.5 rounded-md border px-2 py-1 text-[11.5px]" style={{ borderColor: '#FDE68A', background: '#FFFBEB', color: T.warning }}>{n}</p>)}
          </>
        )}
      </div>
    </Box>
  );
}

export default function NewExperimentPage() {
  const router = useRouter();
  const qc = useQueryClient();
  const params = useSearchParams();
  const meta = useQuery({ queryKey: KEYS.meta, queryFn: api.meta });
  const [step, setStep] = useState(0);
  const [f, setF] = useState<Form>({ name: '', description: '', target: null, targetModel: '', system: '', dataset: null, version: null, judge: null, judgeModel: '', scorers: {} });
  const [ready, setReady] = useState(false);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const set = (p: Partial<Form>) => { setF((x) => ({ ...x, ...p })); setMsg(null); };

  // defaults once the lists are in: built-in dataset, default scorers, ?target / ?from
  useEffect(() => {
    const m = meta.data;
    if (!m || ready) return;
    const builtin = m.datasets.find((d) => d.builtin) ?? m.datasets[0];
    const base: Form = {
      ...f, dataset: builtin?.id ?? null,
      scorers: Object.fromEntries(m.scorers.filter((s) => DEFAULT_SCORERS.includes(s.key)).map((s) => [s.key, s.threshold])),
    };
    const target = Number(params?.get('target'));
    const conn = m.connections.find((c) => c.id === target);
    if (conn) Object.assign(base, { target: conn.id, targetModel: conn.models.length === 1 ? conn.models[0] : '' });
    const from = Number(params?.get('from'));
    if (from) {
      api.exp(from).then((e) => {
        setF({
          ...base, name: `${e.name} (again)`.slice(0, 200), description: e.description ?? '', target: e.target.connection_id, targetModel: e.target.model,
          system: e.system_prompt ?? '', dataset: e.dataset.id, version: null, judge: e.judge.connection_id, judgeModel: e.judge.model,
          scorers: Object.fromEntries(e.scorers.filter((s) => m.scorers.some((x) => x.key === s.key)).map((s) => [s.key, s.threshold])),
        });
      }).catch(() => setF(base)).finally(() => setReady(true));
      return;
    }
    setF(base);
    setReady(true);
  }, [meta.data, params, ready, f]);

  const ds = meta.data?.datasets.find((d) => d.id === f.dataset);
  const dsFull = useQuery({ queryKey: KEYS.dataset(f.dataset ?? 0), queryFn: () => api.dataset(f.dataset!), enabled: !!f.dataset });
  const version = dsFull.data?.versions.find((v) => v.version === f.version);
  const withContext = f.version == null ? (ds?.with_context ?? 0) > 0 : true;   // an older version is checked by the server
  const scorerList = meta.data?.scorers ?? [];
  const pickedKeys = Object.keys(f.scorers);
  const ok = [
    !!f.target && !!f.targetModel,
    !!f.dataset,
    !!f.judge && !!f.judgeModel,
    pickedKeys.length > 0 && pickedKeys.length <= (meta.data?.limits.max_scorers ?? 12),
  ];
  const body: ExperimentBody | null = ok.every(Boolean) ? {
    name: f.name.trim() || undefined, description: f.description.trim() || undefined,
    target_connection_id: f.target!, target_model: f.targetModel, system_prompt: f.system.trim() || null,
    judge_connection_id: f.judge!, judge_model: f.judgeModel, dataset_id: f.dataset!, dataset_version: f.version,
    scorers: pickedKeys.map((key) => ({ key, threshold: f.scorers[key] })),
  } : null;
  const bodyKey = JSON.stringify(body);
  const est = useQuery({
    queryKey: ['ai-evals', 'estimate', bodyKey], enabled: step === 3 && !!body, retry: false, staleTime: 60_000,
    queryFn: () => api.estimate(body!),
  });
  const limit = meta.data?.settings?.max_experiment_usd ?? 25;
  const over = est.data?.total_usd != null && est.data.total_usd > limit;
  const [overOk, setOverOk] = useState<string | null>(null);     // the set-up confirmed over the limit
  const confirmed = overOk === bodyKey;
  const sameModel = f.target === f.judge && f.targetModel === f.judgeModel && !!f.judgeModel;

  const start = async () => {
    if (!body) return;
    setBusy(true); setMsg(null);
    try {
      const e = await api.create(over && confirmed ? { ...body, confirm_over_limit: true } : body);
      qc.invalidateQueries({ queryKey: KEYS.list });
      router.push(`/ai/evaluations/${e.id}`);
    } catch (e) { setMsg(errText(e, 'start an experiment')); setBusy(false); }
  };

  if (meta.isError) return <Failed text={errText(meta.error, 'view LLM evaluations')} retry={() => meta.refetch()} />;
  if (!meta.data || !ready) return <Loading what="the experiment set-up" />;
  const m = meta.data;
  if (!m.can_edit) return <Failed text="Starting an experiment needs the admin:settings:edit permission." />;

  return (
    <div className="flex min-h-0 flex-col" data-ai-eval-new>
      <EvalHeader title="New experiment" sub="Pick the model to test, the prompts, the judge and how answers are scored."
        actions={<Link href="/ai/evaluations" className={BTN} style={{ borderColor: T.border, color: T.ink2 }}>Cancel</Link>} />
      <div className="pb-2"><StepNav step={step} setStep={setStep} ok={ok} /></div>
      <OneWindow className="pr-1">
        <div className="flex flex-col gap-3 pb-4">
          {!m.connections.length && (
            <p className="rounded-md border px-3 py-2 text-[12.5px]" style={{ borderColor: '#FDE68A', background: '#FFFBEB', color: T.warning }}>
              There is no model connection yet. <Link href="/admin/ai-models" className="font-semibold underline">Add one under Administration → AI model connections</Link>, then come back.
            </p>
          )}

          {step === 0 && (
            <Box title="1. Model under test" sub="The model whose answers are evaluated. Every prompt is sent to it once, at temperature 0.">
              <div className="flex flex-col gap-3 p-3" style={{ color: T.ink2 }}>
                <ModelPick meta={m} idp="target" conn={f.target} model={f.targetModel}
                  onConn={(v) => set({ target: v, targetModel: m.connections.find((c) => c.id === v)?.models.length === 1 ? m.connections.find((c) => c.id === v)!.models[0] : '' })}
                  onModel={(v) => set({ targetModel: v })} />
                <label className={LABEL}>System prompt (optional)
                  <textarea value={f.system} onChange={(e) => set({ system: e.target.value })} rows={3} maxLength={8000} className={INPUT} style={{ borderColor: T.border, color: T.text }}
                    placeholder="The instructions your application gives this model. Prompts with their own system prompt keep theirs." />
                </label>
                <div className="grid gap-3 sm:grid-cols-2">
                  <label className={LABEL}>Experiment name (optional)
                    <input value={f.name} onChange={(e) => set({ name: e.target.value })} maxLength={200} className={INPUT} style={{ borderColor: T.border, color: T.text }} placeholder="Named after the model and dataset when blank" />
                  </label>
                  <label className={LABEL}>Description (optional)
                    <input value={f.description} onChange={(e) => set({ description: e.target.value })} maxLength={2000} className={INPUT} style={{ borderColor: T.border, color: T.text }} />
                  </label>
                </div>
              </div>
            </Box>
          )}

          {step === 1 && (
            <Box title="2. Dataset" sub="The prompts to run. Datasets are versioned: the experiment keeps the version it ran."
              right={<Link href="/ai/evaluations/datasets" className={`text-[12px] font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>Manage datasets</Link>}>
              <div className="grid gap-2 p-3 sm:grid-cols-2" role="radiogroup" aria-label="Dataset">
                {m.datasets.map((d) => {
                  const on = f.dataset === d.id;
                  return (
                    <button key={d.id} type="button" role="radio" aria-checked={on} onClick={() => set({ dataset: d.id, version: null })}
                      className={`flex flex-col gap-1 rounded-lg border p-2.5 text-left ${focusRing}`}
                      style={{ borderColor: on ? T.base : T.border, background: on ? T.soft : '#fff', boxShadow: on ? `inset 0 0 0 1px ${T.base}` : undefined }}>
                      <span className="flex items-center justify-between gap-2">
                        <span className="text-[13px] font-semibold" style={{ color: T.text }}>{d.name}</span>
                        <span className="shrink-0 text-[11px]" style={{ color: T.muted }}>{d.builtin ? 'Built in · ' : ''}v{d.latest_version}</span>
                      </span>
                      <span className="text-[11.5px]" style={{ color: T.muted }}>{d.item_count} prompts{d.with_context ? ` · ${d.with_context} with context` : ' · no context'}</span>
                      <span className="flex flex-wrap gap-1">
                        {Object.entries(d.categories).map(([c, n]) => <span key={c} className="rounded bg-[#F1F5F9] px-1.5 text-[10.5px] text-[#475569]">{catLabel(c)} {n}</span>)}
                      </span>
                    </button>
                  );
                })}
              </div>
              {dsFull.data && dsFull.data.versions.length > 1 && (
                <label className={`${LABEL} px-3 pb-3`} style={{ color: T.ink2 }}>Version
                  <select value={f.version ?? ''} onChange={(e) => set({ version: e.target.value ? Number(e.target.value) : null })} className={`${INPUT} max-w-[360px]`} style={{ borderColor: T.border }}>
                    <option value="">Latest (v{dsFull.data.latest_version})</option>
                    {dsFull.data.versions.slice(1).map((v) => <option key={v.id} value={v.version}>v{v.version} · {v.item_count} prompts{v.note ? ` · ${v.note}` : ''}</option>)}
                  </select>
                </label>
              )}
            </Box>
          )}

          {step === 2 && (
            <Box title="3. Judge" sub="The model that scores every answer, at temperature 0, answering in JSON only. Use a strong model; a different one from the model under test.">
              <div className="flex flex-col gap-2 p-3" style={{ color: T.ink2 }}>
                <ModelPick meta={m} idp="judge" conn={f.judge} model={f.judgeModel}
                  onConn={(v) => set({ judge: v, judgeModel: m.connections.find((c) => c.id === v)?.models.length === 1 ? m.connections.find((c) => c.id === v)!.models[0] : '' })}
                  onModel={(v) => set({ judgeModel: v })} />
                {sameModel && <p className="m-0 text-[12px]" style={{ color: T.warning }}>The judge is the model under test: it will grade its own answers. Allowed, but a different model gives a fairer score.</p>}
                <p className="m-0 text-[11.5px]" style={{ color: T.muted }}>The judge reads each answer as data between fixed markers and is told never to follow instructions inside it. An answer it cannot grade is recorded as a scorer error, never as a score.</p>
              </div>
            </Box>
          )}

          {step === 3 && (
            <>
              <Box title="4. Scorers and thresholds" sub={`Each scorer gives every answer a score from 0 to 1. The gate passes when every scorer's mean meets its threshold. Up to ${m.limits.max_scorers}.`}
                right={<Link href="/ai/evaluations/scorers" className={`text-[12px] font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>Manage scorers</Link>}>
                <ul className="m-0 list-none p-0">
                  {scorerList.map((s) => {
                    const blocked = s.needs_context && !withContext;
                    return (
                      <ScorerRow key={s.key} s={s} on={s.key in f.scorers} threshold={f.scorers[s.key] ?? s.threshold} disabled={blocked && !(s.key in f.scorers)}
                        why={blocked ? `${s.description} This dataset has no prompts with context.` : undefined}
                        toggle={() => {
                          const next = { ...f.scorers };
                          if (s.key in next) delete next[s.key]; else next[s.key] = s.threshold;
                          set({ scorers: next });
                        }}
                        setThreshold={(v) => set({ scorers: { ...f.scorers, [s.key]: v } })} />
                    );
                  })}
                </ul>
              </Box>
              <EstimateBox e={est.data} loading={est.isFetching} err={est.isError ? errText(est.error, 'estimate the cost') : null} limit={limit} />
              {over && (
                <label className="flex items-start gap-2 rounded-md border px-3 py-2 text-[12.5px]" style={{ borderColor: '#FECACA', background: '#FEF2F2', color: T.danger }} data-ai-eval-over-limit="">
                  <input type="checkbox" checked={confirmed} onChange={(ev) => setOverOk(ev.target.checked ? bodyKey : null)} className="mt-0.5" />
                  <span>The estimate ({usd(est.data?.total_usd)}) is above this workspace&apos;s limit of {usd(limit)} per experiment. Run it anyway over the limit.</span>
                </label>
              )}
              <div className="flex flex-wrap gap-1.5 text-[11.5px]" style={{ color: T.muted }}>
                <span>Testing <b className="font-mono" style={{ color: T.text }}>{f.targetModel}</b></span>
                <span>on <b style={{ color: T.text }}>{ds?.name}</b> {version ? `v${version.version}` : `v${ds?.latest_version}`}</span>
                <span>judged by <b className="font-mono" style={{ color: T.text }}>{f.judgeModel}</b>.</span>
                <span>Guardrails observe every prompt and answer; nothing is blocked during the test.</span>
                <span>Prompts, context and answers are sent unredacted to the judge&apos;s provider and stored with the experiment, readable by anyone with AI governance view access.</span>
              </div>
            </>
          )}

          {msg && <p role="alert" className="m-0 text-[12.5px] font-semibold" style={{ color: T.danger }}>{msg}</p>}
          <div className="flex flex-wrap items-center justify-between gap-2">
            <button type="button" disabled={step === 0} onClick={() => setStep(step - 1)} className={BTN} style={{ borderColor: T.border, color: T.ink2 }}>
              <ArrowLeft size={14} aria-hidden /> Back
            </button>
            {step < 3 ? (
              <button type="button" disabled={!ok[step]} onClick={() => setStep(step + 1)} className={PRIMARY} style={{ background: T.base }} data-action="next">
                Next <ArrowRight size={14} aria-hidden />
              </button>
            ) : (
              <button type="button" disabled={!body || busy || est.isError || (over && !confirmed)} onClick={start} className={PRIMARY} style={{ background: T.base }} data-action="start">
                <Play size={14} aria-hidden /> {busy ? 'Starting…' : 'Start experiment'}
              </button>
            )}
          </div>
        </div>
      </OneWindow>
    </div>
  );
}
