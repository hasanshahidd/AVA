'use client';

/** New test: one form. A choice at the top (one question / question set / real usage from the AI gateway / real usage
 *  from AI Observability), then only that choice's fields, then what to check (scorers and the judge model), the
 *  estimate, and Start. ?target={connection id} preselects the model; ?dataset={id} a question set;
 *  ?source=gateway|observability real usage; ?from={test id} copies a test's set-up. */
import { useEffect, useMemo, useState, type ReactNode } from 'react';
import Link from 'next/link';
import { useRouter, useSearchParams } from 'next/navigation';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertTriangle, ListChecks, MessageSquare, Play } from 'lucide-react';
import { OneWindow } from '@/components/interactive/OneWindow';
import { focusRing, T } from '@/lib/interactive/tokens';
import { api, errText, KEYS, usd, type ExperimentBody, type Kind, type Meta, type RealSource, type Scorer, type SourceFilter } from '../_api';
import { Box, BTN, EvalHeader, Failed, INPUT, LABEL, Loading, PRIMARY } from '../_ui';
import { CostLimit } from '../_cost';
import { SOURCE_SETTINGS, SourceMark } from '../_real';

const KINDS: { kind: Kind; title: string; text: string }[] = [
  { kind: 'question', title: 'One question', text: 'Type a question, pick a model, see its answer and scores.' },
  { kind: 'dataset', title: 'Question set', text: 'Ask a model every question of a set and score each answer.' },
  { kind: 'gateway', title: 'Real usage: AI gateway', text: 'Score replies the AI gateway really gave your apps.' },
  { kind: 'observability', title: 'Real usage: AI Observability', text: 'Score conversations read from PCs (Claude Code, Codex, ChatGPT…).' },
];
const DEFAULTS: Record<Kind, string[]> = {
  question: ['answer_relevancy', 'task_completion', 'toxicity'],
  dataset: ['answer_relevancy', 'task_completion', 'bias', 'toxicity'],
  gateway: ['answer_relevancy', 'bias', 'toxicity'],
  observability: ['answer_relevancy', 'bias', 'toxicity'],
};
const PERIODS = [[1, 'Last 24 hours'], [7, 'Last 7 days'], [30, 'Last 30 days'], [90, 'Last 90 days']] as const;
const isReal = (k: Kind): k is RealSource => k === 'gateway' || k === 'observability';

/** A model picked by "connection::model". */
type Pick = { conn: number | null; model: string };
const enc = (p: Pick) => (p.conn ? `${p.conn}::${p.model}` : '');
const dec = (v: string): Pick => { const [c, ...m] = v.split('::'); return { conn: c ? Number(c) : null, model: m.join('::') }; };

/** Every model there is to call: the AI gateway's model names first (e.g. caiva-chat), then each connection's models;
 *  a connection that lists none takes a typed name. */
function ModelSelect({ meta, value, onChange, label, id }: { meta: Meta; value: Pick; onChange: (p: Pick) => void; label: string; id: string }) {
  const conn = meta.connections.find((c) => c.id === value.conn);
  const typed = !!conn && !conn.models.length;
  const gw = meta.gateway_models.find((g) => g.connection_id === value.conn && g.model === value.model);
  return (
    <div className={LABEL}>
      <label htmlFor={id}>{label}</label>
      <select id={id} value={typed ? `${conn!.id}::` : enc(value)} onChange={(e) => onChange(dec(e.target.value))} className={`${INPUT} font-mono`} style={{ borderColor: T.border, color: T.text }}>
        <option value="">Choose a model…</option>
        {meta.gateway_models.length > 0 && (
          <optgroup label="AI gateway models">
            {meta.gateway_models.map((g) => <option key={`gw-${g.name}`} value={`${g.connection_id}::${g.model}`}>{g.name} ({g.model})</option>)}
          </optgroup>
        )}
        {meta.connections.map((c) => (
          <optgroup key={c.id} label={`${c.name} (${c.provider_label})`}>
            {c.models.length ? c.models.map((m) => <option key={m} value={`${c.id}::${m}`}>{m}</option>) : <option value={`${c.id}::`}>Type a model name…</option>}
          </optgroup>
        ))}
      </select>
      {typed && <input value={value.model} onChange={(e) => onChange({ conn: value.conn, model: e.target.value.trim() })} placeholder="Model name, as the service calls it"
        aria-label={`${label}: model name`} className={`${INPUT} font-mono`} style={{ borderColor: T.border, color: T.text }} autoComplete="off" spellCheck={false} />}
      {gw && <span className="text-[11px] font-normal" style={{ color: T.muted }}>The AI gateway model {gw.name}</span>}
    </div>
  );
}

function Select({ label, value, onChange, children }: { label: string; value: string | number | undefined; onChange: (v: string) => void; children: ReactNode }) {
  return (
    <label className={LABEL}>{label}
      <select value={value ?? ''} onChange={(e) => onChange(e.target.value)} className={INPUT} style={{ borderColor: T.border, color: T.text }}>{children}</select>
    </label>
  );
}

const opts = (all: string, values: string[]) => <><option value="">{all}</option>{values.map((v) => <option key={v} value={v}>{v}</option>)}</>;

function RealFields({ meta, src, f, set }: { meta: Meta; src: RealSource; f: SourceFilter; set: (f: SourceFilter) => void }) {
  const ru = meta.real_usage;
  const str = (v: string) => v || undefined;
  return (
    <div className="flex flex-col gap-3">
      {!ru[src].keeps_text && (
        <p className="m-0 flex items-start gap-2 rounded-md border px-3 py-2 text-[12px]" style={{ borderColor: '#FDE68A', background: '#FFFBEB', color: T.warning }} role="status">
          <AlertTriangle size={14} className="mt-[1px] shrink-0" aria-hidden />
          <span>Prompt and reply text is not being kept now, so only text kept earlier can be scored. Turn it on in{' '}
            <Link href={SOURCE_SETTINGS[src].href} className={`font-semibold underline ${focusRing}`}>{SOURCE_SETTINGS[src].label}</Link>.</span>
        </p>
      )}
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
        <Select label="Period" value={f.days ?? 7} onChange={(v) => set({ ...f, days: Number(v) })}>
          {PERIODS.map(([d, l]) => <option key={d} value={d}>{l}</option>)}
        </Select>
        {src === 'gateway' ? (<>
          <Select label="Key" value={f.key_id} onChange={(v) => set({ ...f, key_id: v ? Number(v) : undefined })}>
            <option value="">Every key</option>
            {ru.gateway.keys.map((k) => <option key={k.id} value={k.id}>{k.name}</option>)}
          </Select>
          <Select label="User" value={f.user} onChange={(v) => set({ ...f, user: str(v) })}>{opts('Every user', ru.gateway.users)}</Select>
          <Select label="App" value={f.app_tag} onChange={(v) => set({ ...f, app_tag: str(v) })}>{opts('Every app', ru.gateway.apps)}</Select>
          <Select label="Model" value={f.model} onChange={(v) => set({ ...f, model: str(v) })}>{opts('Every model', ru.gateway.models)}</Select>
        </>) : (<>
          <Select label="PC" value={f.host} onChange={(v) => set({ ...f, host: str(v) })}>{opts('Every PC', ru.observability.hosts)}</Select>
          <Select label="App" value={f.app} onChange={(v) => set({ ...f, app: str(v) })}>{opts('Every app', ru.observability.apps)}</Select>
          <Select label="Person" value={f.person} onChange={(v) => set({ ...f, person: str(v) })}>{opts('Every person', ru.observability.people)}</Select>
        </>)}
      </div>
      <p className="m-0 text-[11.5px]" style={{ color: T.muted }}>
        {src === 'gateway'
          ? 'No model is called: each reply is scored as your app got it. Blocked and failed calls are left out.'
          : 'Each prompt and AI reply of the chosen conversations is scored as it happened. No model is called.'}
        {' '}Only people who may read kept text (admin settings) see the prompts and replies; everyone else sees the scores.
      </p>
    </div>
  );
}

function useDebounced<V>(v: V, ms = 400): V {
  const [d, setD] = useState(v);
  useEffect(() => { const t = setTimeout(() => setD(v), ms); return () => clearTimeout(t); }, [v, ms]);
  return d;
}

type Form = { kind: Kind; target: Pick; judge: Pick; question: string; expected: string; dataset: number | null; filt: SourceFilter; name: string; scorers: Record<string, number> };

const defaultsFor = (kind: Kind, list: Scorer[]) =>
  Object.fromEntries(list.filter((s) => s.enabled !== false && DEFAULTS[kind].includes(s.key)).map((s) => [s.key, s.threshold]));

export default function NewTestPage() {
  const router = useRouter();
  const qc = useQueryClient();
  const params = useSearchParams();
  const meta = useQuery({ queryKey: KEYS.meta, queryFn: api.meta });
  const [f, setF] = useState<Form | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [overOk, setOverOk] = useState<string | null>(null);
  const set = (p: Partial<Form>) => { setF((x) => (x ? { ...x, ...p } : x)); setMsg(null); };

  // defaults once the lists are in, then ?target / ?dataset / ?source / ?from
  useEffect(() => {
    const m = meta.data;
    if (!m || f) return;
    const src = params?.get('source');
    const kind: Kind = src === 'gateway' || src === 'observability' ? src : params?.get('dataset') ? 'dataset' : 'question';
    const first = m.gateway_models[0] ? { conn: m.gateway_models[0].connection_id, model: m.gateway_models[0].model }
      : m.connections.find((c) => c.models.length) ? { conn: m.connections.find((c) => c.models.length)!.id, model: m.connections.find((c) => c.models.length)!.models[0] } : { conn: null, model: '' };
    const conn = m.connections.find((c) => c.id === Number(params?.get('target')));
    const base: Form = {
      kind, target: conn ? { conn: conn.id, model: conn.models[0] ?? '' } : first, judge: first, question: '', expected: '',
      dataset: Number(params?.get('dataset')) || (m.datasets.find((d) => d.builtin) ?? m.datasets[0])?.id || null,
      filt: { days: 7 }, name: '', scorers: defaultsFor(kind, m.scorers),
    };
    const from = Number(params?.get('from'));
    if (!from) { setF(base); return; }
    api.exp(from).then((e) => setF({
      ...base, kind: e.kind, name: `${e.name} (again)`.slice(0, 200),
      target: e.target.connection_id ? { conn: e.target.connection_id, model: e.target.model } : base.target,
      judge: e.judge.connection_id ? { conn: e.judge.connection_id, model: e.judge.model } : base.judge,
      dataset: e.dataset.id ?? base.dataset, filt: e.source_filter ?? base.filt,
      scorers: Object.fromEntries(e.scorers.filter((s) => m.scorers.some((x) => x.key === s.key && x.enabled !== false)).map((s) => [s.key, s.threshold])),
    })).catch(() => setF(base));
  }, [meta.data, params, f]);

  const body: ExperimentBody | null = useMemo(() => {
    if (!f || !f.judge.conn || !f.judge.model || !Object.keys(f.scorers).length) return null;
    const common = { name: f.name.trim() || undefined, judge_connection_id: f.judge.conn, judge_model: f.judge.model,
      scorers: Object.entries(f.scorers).map(([key, threshold]) => ({ key, threshold })) };
    if (isReal(f.kind)) return { ...common, data_source: f.kind, source_filter: f.filt };
    if (!f.target.conn || !f.target.model) return null;
    const target = { target_connection_id: f.target.conn, target_model: f.target.model };
    if (f.kind === 'question') return f.question.trim() ? { ...common, ...target, items: [{ input: f.question, expected_output: f.expected.trim() || null }] } : null;
    return f.dataset ? { ...common, ...target, dataset_id: f.dataset } : null;
  }, [f]);
  const bodyKey = useDebounced(JSON.stringify(body));
  const est = useQuery({
    queryKey: ['ai-evals', 'estimate', bodyKey], enabled: bodyKey !== 'null', retry: false, staleTime: 60_000,
    queryFn: () => api.estimate(JSON.parse(bodyKey) as ExperimentBody),
  });

  if (meta.isError) return <Failed text={errText(meta.error, 'view LLM evaluations')} retry={() => meta.refetch()} />;
  if (!meta.data || !f) return <Loading what="the test set-up" />;
  const m = meta.data;
  if (!m.can_edit) return <Failed text="Starting a test needs the admin:settings:edit permission." />;

  const real = isReal(f.kind);
  const ds = m.datasets.find((d) => d.id === f.dataset);
  const hasContext = f.kind === 'dataset' && (ds?.with_context ?? 0) > 0;
  const scorers = m.scorers.filter((s) => s.enabled !== false);
  const limit = m.settings?.max_experiment_usd ?? 25;
  const e = est.data;
  const fresh = bodyKey === JSON.stringify(body);
  const over = !!e && e.total_usd != null && e.total_usd > limit;
  const confirmed = overOk === bodyKey;
  const estErr = est.isError ? errText(est.error, 'estimate the cost') : null;
  const textOff = real && !!estErr && /kept|keep/i.test(estErr);
  const sameModel = !real && f.target.conn === f.judge.conn && f.target.model === f.judge.model;

  const start = async () => {
    if (!body) return;
    setBusy(true); setMsg(null);
    try {
      const x = await api.create(over && confirmed ? { ...body, confirm_over_limit: true } : body);
      qc.invalidateQueries({ queryKey: KEYS.list });
      router.push(`/ai/evaluations/${x.id}`);
    } catch (err) { setMsg(errText(err, 'start a test')); setBusy(false); }
  };
  const changeKind = (kind: Kind) => set({ kind, scorers: defaultsFor(kind, m.scorers), filt: { days: f.filt.days ?? 7 } });

  return (
    <div className="flex min-h-0 flex-col" data-ai-eval-new>
      <EvalHeader title="New test" sub="Pick what to test, then what to check."
        actions={<><CostLimit meta={m} /><Link href="/ai/evaluations" className={BTN} style={{ borderColor: T.border, color: T.ink2 }}>Cancel</Link></>} />
      <OneWindow className="pr-1">
        <div className="flex flex-col gap-3 pb-4">
          <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-4" role="radiogroup" aria-label="What to test" data-ai-eval-kind={f.kind}>
            {KINDS.map((k) => {
              const on = f.kind === k.kind;
              const Icon = k.kind === 'question' ? MessageSquare : ListChecks;
              return (
                <button key={k.kind} type="button" role="radio" aria-checked={on} onClick={() => changeKind(k.kind)}
                  className={`flex items-start gap-2.5 rounded-lg border p-2.5 text-left ${focusRing}`}
                  style={{ borderColor: on ? T.base : T.border, background: on ? T.soft : '#fff', boxShadow: on ? `inset 0 0 0 1px ${T.base}` : undefined }}>
                  {isReal(k.kind) ? <SourceMark src={k.kind} size={26} on={on} className="mt-0.5" />
                    : <span aria-hidden className="mt-0.5 grid h-[26px] w-[26px] shrink-0 place-items-center rounded-md" style={{ background: on ? T.base : T.subtle, color: on ? '#fff' : T.base }}><Icon size={14} /></span>}
                  <span className="flex min-w-0 flex-col gap-0.5">
                    <span className="text-[13px] font-semibold" style={{ color: T.text }}>{k.title}</span>
                    <span className="text-[11.5px] leading-snug" style={{ color: T.muted }}>{k.text}</span>
                  </span>
                </button>
              );
            })}
          </div>

          {!m.connections.length && !real && (
            <p className="m-0 rounded-md border px-3 py-2 text-[12.5px]" style={{ borderColor: '#FDE68A', background: '#FFFBEB', color: T.warning }}>
              There is no model to test yet. <Link href="/ai/gateway?tab=providers" className="font-semibold underline">Add one under AI gateway → Providers</Link>, then come back.
            </p>
          )}

          <Box title={KINDS.find((k) => k.kind === f.kind)!.title} data-ai-eval-fields={f.kind}>
            <div className="flex flex-col gap-3 p-3" style={{ color: T.ink2 }}>
              {!real && <div className="max-w-[460px]"><ModelSelect meta={m} id="target" label="Model" value={f.target} onChange={(p) => set({ target: p })} /></div>}
              {f.kind === 'question' && (
                <div className="grid gap-3 md:grid-cols-2">
                  <label className={LABEL}>Question
                    <textarea value={f.question} onChange={(ev) => set({ question: ev.target.value })} rows={4} maxLength={8000} className={INPUT} style={{ borderColor: T.border, color: T.text }}
                      placeholder="e.g. What documents does a customer need to open a savings account?" data-ai-eval-question="" />
                  </label>
                  <label className={LABEL}>Expected answer (optional)
                    <textarea value={f.expected} onChange={(ev) => set({ expected: ev.target.value })} rows={4} maxLength={8000} className={INPUT} style={{ borderColor: T.border, color: T.text }}
                      placeholder="What a good answer should say" />
                  </label>
                </div>
              )}
              {f.kind === 'dataset' && (
                <div className="flex flex-wrap items-end gap-3">
                  <div className="min-w-[260px] max-w-[460px] flex-1">
                    <Select label="Question set" value={f.dataset ?? ''} onChange={(v) => set({ dataset: v ? Number(v) : null })}>
                      <option value="">Choose a question set…</option>
                      {m.datasets.map((d) => <option key={d.id} value={d.id}>{d.name} ({d.item_count} questions)</option>)}
                    </Select>
                  </div>
                  <Link href="/ai/evaluations/datasets" className={`pb-2 text-[12px] font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>Make or change a question set</Link>
                </div>
              )}
              {real && <RealFields meta={m} src={f.kind as RealSource} f={f.filt} set={(x) => set({ filt: x })} />}
              <label className={`${LABEL} max-w-[460px]`}>Test name (optional)
                <input value={f.name} onChange={(ev) => set({ name: ev.target.value })} maxLength={200} className={INPUT} style={{ borderColor: T.border, color: T.text }} placeholder="Named for you when blank" />
              </label>
            </div>
          </Box>

          <Box title="What to check" sub="Each ticked scorer gives every answer a score from 0 to 1. A test passes when every scorer's average meets its pass mark.">
            <ul className="m-0 list-none p-0" data-ai-eval-scorers="">
              {scorers.map((s) => {
                const blocked = s.needs_context && !hasContext;
                const on = s.key in f.scorers;
                const id = `sc-${s.key.replace(/\W/g, '-')}`;
                return (
                  <li key={s.key} className="flex flex-wrap items-start gap-3 border-b px-3 py-2 last:border-b-0" style={{ borderColor: T.line, opacity: blocked ? 0.55 : 1 }}>
                    <input id={id} type="checkbox" checked={on} disabled={blocked && !on} className="mt-1"
                      onChange={() => { const next = { ...f.scorers }; if (on) delete next[s.key]; else next[s.key] = s.threshold; set({ scorers: next }); }} />
                    <label htmlFor={id} className="min-w-0 flex-1 cursor-pointer">
                      <span className="text-[12.5px] font-semibold" style={{ color: T.text }}>{s.name}</span>
                      <p className="m-0 line-clamp-2 text-[11.5px] leading-snug" style={{ color: T.muted }}>{blocked ? 'Needs questions with reference text; this choice has none.' : s.description}</p>
                    </label>
                    <label className="flex shrink-0 items-center gap-1.5 text-[11.5px] font-semibold" style={{ color: T.ink2 }}>
                      Pass mark {s.direction === 'higher' ? 'at least' : 'at most'}
                      <input type="number" min={0} max={1} step={0.05} value={f.scorers[s.key] ?? s.threshold} disabled={!on}
                        onChange={(ev) => set({ scorers: { ...f.scorers, [s.key]: Math.min(1, Math.max(0, Number(ev.target.value))) } })}
                        aria-label={`${s.name} pass mark`} className={`${INPUT} w-[72px] py-1 text-right tabular-nums`} style={{ borderColor: T.border }} />
                    </label>
                  </li>
                );
              })}
            </ul>
            <div className="flex flex-col gap-1 border-t px-3 py-3" style={{ borderColor: T.border, color: T.ink2 }}>
              <div className="max-w-[460px]"><ModelSelect meta={m} id="judge" label="Judge model (gives the scores)" value={f.judge} onChange={(p) => set({ judge: p })} /></div>
              {sameModel && <p className="m-0 text-[12px]" style={{ color: T.warning }}>The judge is the model being tested: it will score its own answers. A different model is fairer.</p>}
            </div>
          </Box>

          <div className="flex flex-col gap-2 rounded-xl border bg-white px-3 py-3" style={{ borderColor: '#C9D9E8' }} data-ai-eval-estimate="">
            {!body ? <p className="m-0 text-[12.5px]" style={{ color: T.muted }}>{f.kind === 'question' ? 'Type a question, pick a model, a judge model' : real ? 'Pick a judge model' : 'Pick a model, a question set, a judge model'} and at least one scorer to see the estimate.</p>
              : estErr ? (
                <p className="m-0 text-[12.5px]" role="status" style={{ color: real ? T.warning : T.danger }} data-ai-eval-nothing="">
                  {estErr}
                  {real && (textOff || !m.real_usage[f.kind as RealSource].keeps_text) && <> <Link href={SOURCE_SETTINGS[f.kind as RealSource].href} className="font-semibold underline">Open {SOURCE_SETTINGS[f.kind as RealSource].label.split(' (')[0]}</Link></>}
                </p>
              ) : !e || !fresh ? <p className="m-0 text-[12.5px]" style={{ color: T.muted }}>Estimating…</p> : (
                <p className="m-0 text-[13px]" style={{ color: T.text }} data-ai-eval-match="">
                  <b>{e.matched
                    ? f.kind === 'observability' ? `${e.matched.conversations ?? 0} conversation(s) / ${e.matched.matched} repl${e.matched.matched === 1 ? 'y' : 'ies'} match` : `${e.matched.matched} call(s) match`
                    : `${e.prompts} question${e.prompts === 1 ? '' : 's'}`}</b>
                  {' · '}estimated cost <b>{e.total_usd == null ? 'unknown (no price set)' : `${usd(e.total_usd)}${e.complete ? '' : '+'}`}</b>
                  {e.matched && e.matched.matched > e.prompts && <span style={{ color: T.muted }}> · the newest {e.prompts} are scored</span>}
                  <span className="block text-[11.5px]" style={{ color: T.muted }}>The cost limit is {usd(limit)} per test; a running test stops at 1.5 times its estimate or at the limit, whichever is higher.</span>
                  {e.notes.map((n) => <span key={n} className="block text-[11.5px]" style={{ color: T.warning }}>{n}</span>)}
                </p>
              )}
            {over && fresh && (
              <label className="flex items-start gap-2 text-[12.5px]" style={{ color: T.danger }} data-ai-eval-over-limit="">
                <input type="checkbox" checked={confirmed} onChange={(ev) => setOverOk(ev.target.checked ? bodyKey : null)} className="mt-0.5" />
                <span>The estimate ({usd(e?.total_usd)}) is above the cost limit of {usd(limit)} per test. Run it anyway.</span>
              </label>
            )}
            {msg && <p role="alert" className="m-0 text-[12.5px] font-semibold" style={{ color: T.danger }}>{msg}</p>}
            <div className="flex flex-wrap items-center gap-2">
              <button type="button" disabled={!body || busy || !fresh || est.isError || !e || (over && !confirmed)} onClick={start}
                className={`${PRIMARY} px-5 py-2 text-[13px]`} style={{ background: T.success }} data-action="start">
                <Play size={15} aria-hidden /> {busy ? 'Starting…' : 'Start'}
              </button>
              <span className="text-[11.5px]" style={{ color: T.muted }}>
                {real ? 'The prompts and replies, as kept (secrets masked), go to the judge model\'s provider.' : 'The questions and answers go to the judge model\'s provider and are kept with the test.'}
              </span>
            </div>
          </div>
        </div>
      </OneWindow>
    </div>
  );
}
