'use client';

/** New test: one form. A choice at the top (one question / question set / real usage from the AI gateway / real usage
 *  from AI Observability), then only that choice's fields, then what to check (scorers and a one-line judge), the
 *  estimate, and Start. ?target={connection id} preselects the model; ?dataset={id} a question set;
 *  ?source=gateway|observability real usage; ?from={test id} copies a test's set-up. */
import { useEffect, useMemo, useState, type ReactNode } from 'react';
import Link from 'next/link';
import { useRouter, useSearchParams } from 'next/navigation';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertTriangle, ListChecks, MessageSquare, Play, RotateCw } from 'lucide-react';
import { OneWindow } from '@/components/interactive/OneWindow';
import { focusRing, T } from '@/lib/interactive/tokens';
import { api, errText, KEYS, usd, when, type ExperimentBody, type Kind, type Meta, type RealSource, type Scorer, type SourceFilter } from '../_api';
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
const ESTIMATE_RETRIES = 3;
const ESTIMATE_RETRY_MS = 2000;
const isReal = (k: Kind): k is RealSource => k === 'gateway' || k === 'observability';
const status = (e: unknown) => (e as { response?: { status?: number } })?.response?.status;

/** A model to call: a connection and the model name it is sent. */
type Pick = { conn: number | null; model: string };
type Opt = { value: string; label: string; group: string; conn: number; model: string; same: string; typed?: boolean };
const enc = (p: Pick) => (p.conn ? `${p.conn}::${p.model}` : '');

/** One list grouped by provider, each (provider, model) once. The heading names the AI gateway model on that
 *  provider ("caiva-chat (OpenAI)") and the models sit under it ("gpt-4o-mini", "gpt-4o"); a model the gateway
 *  routes is called through the gateway's connection. A connection that lists no models takes a typed name. */
function modelOptions(m: Meta): Opt[] {
  const byId = new Map(m.connections.map((c) => [c.id, c]));
  const provOf = (id: number) => byId.get(id)?.provider ?? String(id);
  const plabel = new Map(m.connections.map((c) => [c.provider, c.provider_label]));
  const names = new Map<string, string[]>();
  m.gateway_models.forEach((g) => { const k = provOf(g.connection_id); names.set(k, [...(names.get(k) ?? []), g.name]); });
  const group = (prov: string) => {
    const label = plabel.get(prov) ?? 'AI gateway';
    const gw = Array.from(new Set(names.get(prov) ?? []));
    return gw.length ? `${gw.join(' / ')} (${label})` : label;
  };
  const seen = new Set<string>();
  const out: Opt[] = [];
  const add = (conn: number, prov: string, model: string) => {
    const same = `${prov}|${model}`;
    if (seen.has(same)) return;
    seen.add(same);
    out.push({ value: `${conn}::${model}`, label: model, group: group(prov), conn, model, same });
  };
  m.gateway_models.forEach((g) => add(g.connection_id, provOf(g.connection_id), g.model));
  m.connections.forEach((c) => {
    if (!c.models.length) {
      out.push({ value: `${c.id}::`, label: `Another model (type its name, ${c.name})`, group: group(c.provider), conn: c.id, model: '', same: `${c.id}|`, typed: true });
      return;
    }
    c.models.forEach((model) => add(c.id, c.provider, model));
  });
  // headings in first-seen order, models kept together under their heading
  const order = Array.from(new Set(out.map((o) => o.group)));
  return order.flatMap((g) => out.filter((o) => o.group === g));
}

/** The option a pick shows as: its own, else the one for the same provider and model (a de-duplicated copy). */
function optionOf(opts: Opt[], m: Meta, p: Pick): Opt | undefined {
  const own = opts.find((o) => o.value === enc(p)) ?? opts.find((o) => o.typed && o.conn === p.conn);
  if (own) return own;
  const c = m.connections.find((x) => x.id === p.conn);
  return c ? opts.find((o) => o.same === `${c.provider}|${p.model}`) : undefined;
}

/** The judge when none was picked: a different model from the one tested, when there is one. */
function autoJudge(opts: Opt[], target: Pick | null): Pick {
  const usable = opts.filter((o) => !o.typed);
  const o = usable.find((x) => !target || x.model !== target.model) ?? usable[0];
  return o ? { conn: o.conn, model: o.model } : { conn: null, model: '' };
}

function ModelSelect({ meta, opts, value, onChange, label, id }: { meta: Meta; opts: Opt[]; value: Pick; onChange: (p: Pick) => void; label?: string; id: string }) {
  const cur = optionOf(opts, meta, value);
  return (
    <div className={LABEL}>
      {label && <label htmlFor={id}>{label}</label>}
      <select id={id} aria-label={label ? undefined : 'Judge model'} value={cur?.value ?? ''} className={INPUT} style={{ borderColor: T.border, color: T.text }}
        onChange={(e) => { const o = opts.find((x) => x.value === e.target.value); onChange(o ? { conn: o.conn, model: o.model } : { conn: null, model: '' }); }}>
        <option value="">Choose a model…</option>
        {Array.from(new Set(opts.map((o) => o.group))).map((g) => (
          <optgroup key={g} label={g}>
            {opts.filter((o) => o.group === g).map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
          </optgroup>
        ))}
      </select>
      {cur?.typed && <input value={value.model} onChange={(e) => onChange({ conn: value.conn, model: e.target.value.trim() })} placeholder="Model name, as the service calls it"
        aria-label="Model name" className={`${INPUT} font-mono`} style={{ borderColor: T.border, color: T.text }} autoComplete="off" spellCheck={false} />}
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

function NameField({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  return (
    <label className={LABEL}>Test name (optional)
      <input value={value} onChange={(e) => onChange(e.target.value)} maxLength={200} className={INPUT} style={{ borderColor: T.border, color: T.text }} placeholder="Named for you when blank" />
    </label>
  );
}

/** The AI Observability conversations matching the filters: all of them, or only the ones ticked. */
function Conversations({ f, set }: { f: SourceFilter; set: (f: SourceFilter) => void }) {
  const [open, setOpen] = useState(!!f.session_ids?.length);
  const p = { days: f.days ?? 7, host: f.host, app: f.app, person: f.person };
  const q = useQuery({ queryKey: ['ai-evals', 'conversations', p], queryFn: () => api.conversations(p), enabled: open });
  const picked = f.session_ids ?? [];
  const toggle = (id: number) => {
    const next = picked.includes(id) ? picked.filter((x) => x !== id) : [...picked, id];
    set({ ...f, session_ids: next.length ? next : undefined });
  };
  return (
    <div className="flex flex-col gap-1.5" data-ai-eval-conversations="">
      <div className="flex flex-wrap items-center gap-2 text-[12px] font-semibold" style={{ color: T.ink2 }}>
        Conversations:
        <span style={{ color: T.text }}>{picked.length ? `${picked.length} picked` : 'All matching'}</span>
        <button type="button" onClick={() => setOpen(!open)} aria-expanded={open} className={`font-semibold underline ${focusRing}`} style={{ color: T.base }}>
          {open ? 'Hide the list' : 'Pick some'}
        </button>
        {picked.length > 0 && <button type="button" onClick={() => set({ ...f, session_ids: undefined })} className={`font-semibold underline ${focusRing}`} style={{ color: T.base }}>Use all matching</button>}
      </div>
      {open && (q.isError ? <Failed text={errText(q.error, 'list the conversations')} retry={() => q.refetch()} />
        : !q.data ? <Loading what="the conversations" />
          : !q.data.sessions.length ? <p className="m-0 text-[12px]" style={{ color: T.muted }}>No conversation with kept text matches these filters in that period.</p>
            : (
              <ul className="m-0 max-h-[260px] list-none overflow-y-auto rounded-lg border p-0" style={{ borderColor: T.border }}>
                {q.data.sessions.map((s) => (
                  <li key={s.id} className="border-b last:border-b-0" style={{ borderColor: T.line }}>
                    <label className="flex cursor-pointer items-start gap-2 px-3 py-1.5 text-[12.5px] hover:bg-[#F7FAFC]">
                      <input type="checkbox" checked={picked.includes(s.id)} onChange={() => toggle(s.id)} className="mt-[3px]" />
                      <span className="min-w-0 flex-1">
                        <span className="font-semibold" style={{ color: T.text, overflowWrap: 'anywhere' }}>{s.title}</span>
                        <span className="block text-[11.5px]" style={{ color: T.muted }}>
                          {[s.app, s.person, when(s.at), `${s.replies} repl${s.replies === 1 ? 'y' : 'ies'}`].filter(Boolean).join(' · ')}
                        </span>
                      </span>
                    </label>
                  </li>
                ))}
              </ul>
            ))}
    </div>
  );
}

function RealFields({ meta, src, f, set, name }: { meta: Meta; src: RealSource; f: SourceFilter; set: (f: SourceFilter) => void; name: ReactNode }) {
  const ru = meta.real_usage;
  const str = (v: string) => v || undefined;
  const narrow = (p: Partial<SourceFilter>) => set({ ...f, ...p, session_ids: undefined });   // the ticked list no longer applies
  const gw = ru.gateway;
  return (
    <div className="flex flex-col gap-3">
      {!ru[src].keeps_text && (
        <p className="m-0 flex items-start gap-2 rounded-md border px-3 py-2 text-[12px]" style={{ borderColor: '#FDE68A', background: '#FFFBEB', color: T.warning }} role="status">
          <AlertTriangle size={14} className="mt-[1px] shrink-0" aria-hidden />
          <span>Prompt and reply text is not being kept now, so only text kept earlier can be scored. Turn it on in{' '}
            <Link href={SOURCE_SETTINGS[src].href} className={`font-semibold underline ${focusRing}`}>{SOURCE_SETTINGS[src].label}</Link>.</span>
        </p>
      )}
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4 xl:grid-cols-6">
        <Select label="Period" value={f.days ?? 7} onChange={(v) => narrow({ days: Number(v) })}>
          {PERIODS.map(([d, l]) => <option key={d} value={d}>{l}</option>)}
        </Select>
        {src === 'gateway' ? (<>
          {gw.keys.length > 0 && (
            <Select label="Key" value={f.key_id} onChange={(v) => set({ ...f, key_id: v ? Number(v) : undefined })}>
              <option value="">Every key</option>
              {gw.keys.map((k) => <option key={k.id} value={k.id}>{k.name}</option>)}
            </Select>
          )}
          {gw.users.length > 0 && <Select label="User" value={f.user} onChange={(v) => set({ ...f, user: str(v) })}>{opts('Every user', gw.users)}</Select>}
          {gw.apps.length > 0 && <Select label="App" value={f.app_tag} onChange={(v) => set({ ...f, app_tag: str(v) })}>{opts('Every app', gw.apps)}</Select>}
          {gw.models.length > 0 && <Select label="Model" value={f.model} onChange={(v) => set({ ...f, model: str(v) })}>{opts('Every model', gw.models)}</Select>}
        </>) : (<>
          {ru.observability.hosts.length > 0 && (
            <Select label="PC" value={f.host} onChange={(v) => narrow({ host: str(v) })}>
              <option value="">Every PC</option>
              {ru.observability.hosts.map((h) => <option key={h.host} value={h.host}>{h.name}</option>)}
            </Select>
          )}
          {ru.observability.apps.length > 0 && <Select label="App" value={f.app} onChange={(v) => narrow({ app: str(v) })}>{opts('Every app', ru.observability.apps)}</Select>}
          {ru.observability.people.length > 0 && <Select label="Person" value={f.person} onChange={(v) => narrow({ person: str(v) })}>{opts('Every person', ru.observability.people)}</Select>}
        </>)}
        {name}
      </div>
      {src === 'gateway' && (
        <p className="m-0 text-[11.5px]" style={{ color: T.muted }}>
          Key = which CAIVA key made the call · User = the person your app named · Model = the model name the app asked for. A key alone is enough; the others narrow it down.
        </p>
      )}
      {src === 'observability' && <Conversations f={f} set={set} />}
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

/** judge null: picked for you (autoJudge) until changed. */
type Form = { kind: Kind; target: Pick; judge: Pick | null; question: string; expected: string; reference: string; dataset: number | null; filt: SourceFilter; name: string; scorers: Record<string, number> };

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
  const [judgeOpen, setJudgeOpen] = useState(false);
  const set = (p: Partial<Form>) => { setF((x) => (x ? { ...x, ...p } : x)); setMsg(null); };
  const options = useMemo(() => (meta.data ? modelOptions(meta.data) : []), [meta.data]);

  // defaults once the lists are in, then ?target / ?dataset / ?source / ?from
  useEffect(() => {
    const m = meta.data;
    if (!m || f) return;
    const src = params?.get('source');
    const kind: Kind = src === 'gateway' || src === 'observability' ? src : params?.get('dataset') ? 'dataset' : 'question';
    const first = options.find((o) => !o.typed);
    const conn = m.connections.find((c) => c.id === Number(params?.get('target')));
    const base: Form = {
      kind, target: conn ? { conn: conn.id, model: conn.models[0] ?? '' } : first ? { conn: first.conn, model: first.model } : { conn: null, model: '' },
      judge: null, question: '', expected: '', reference: '',
      dataset: Number(params?.get('dataset')) || (m.datasets.find((d) => d.builtin) ?? m.datasets[0])?.id || null,
      filt: { days: 7 }, name: '', scorers: defaultsFor(kind, m.scorers),
    };
    const from = Number(params?.get('from'));
    if (!from) { setF(base); return; }
    api.exp(from).then((e) => setF({
      ...base, kind: e.kind, name: `${e.name} (again)`.slice(0, 200),
      target: e.target.connection_id ? { conn: e.target.connection_id, model: e.target.model } : base.target,
      judge: e.judge.connection_id ? { conn: e.judge.connection_id, model: e.judge.model } : null,
      dataset: e.dataset.id ?? base.dataset, filt: e.source_filter ?? base.filt,
      scorers: Object.fromEntries(e.scorers.filter((s) => m.scorers.some((x) => x.key === s.key && x.enabled !== false)).map((s) => [s.key, s.threshold])),
    })).catch(() => setF(base));
  }, [meta.data, params, f, options]);

  const real = !!f && isReal(f.kind);
  const ds = meta.data?.datasets.find((d) => d.id === f?.dataset);
  // reference text the answers are checked against: typed in (one question) or in the question set; never in real usage
  const hasContext = !!f && (f.kind === 'question' ? !!f.reference.trim() : f.kind === 'dataset' && (ds?.with_context ?? 0) > 0);
  const needsContext = useMemo(() => new Set((meta.data?.scorers ?? []).filter((s) => s.needs_context).map((s) => s.key)), [meta.data]);
  const judge = f ? f.judge ?? autoJudge(options, real ? null : f.target) : null;

  const body: ExperimentBody | null = useMemo(() => {
    if (!f || !judge?.conn || !judge.model) return null;
    const keys = Object.entries(f.scorers).filter(([k]) => hasContext || !needsContext.has(k));
    if (!keys.length) return null;
    const common = { name: f.name.trim() || undefined, judge_connection_id: judge.conn, judge_model: judge.model,
      scorers: keys.map(([key, threshold]) => ({ key, threshold })) };
    if (isReal(f.kind)) return { ...common, data_source: f.kind, source_filter: f.filt };
    if (!f.target.conn || !f.target.model) return null;
    const target = { target_connection_id: f.target.conn, target_model: f.target.model };
    if (f.kind === 'question') {
      if (!f.question.trim()) return null;
      const reference = f.reference.trim();
      return { ...common, ...target, items: [{ input: f.question, expected_output: f.expected.trim() || null, ...(reference ? { context: [reference] } : {}) }] };
    }
    return f.dataset ? { ...common, ...target, dataset_id: f.dataset } : null;
  }, [f, judge?.conn, judge?.model, hasContext, needsContext]);
  const bodyKey = useDebounced(JSON.stringify(body));
  const est = useQuery({
    queryKey: ['ai-evals', 'estimate', bodyKey], enabled: bodyKey !== 'null', staleTime: 60_000,
    // a server restarting (5xx / no answer) is retried; a 4xx is the answer (e.g. nothing matches)
    retry: (n, err) => n < ESTIMATE_RETRIES && !((status(err) ?? 500) < 500), retryDelay: ESTIMATE_RETRY_MS,
    queryFn: () => api.estimate(JSON.parse(bodyKey) as ExperimentBody),
  });

  if (meta.isError) return <Failed text={errText(meta.error, 'view LLM evaluations')} retry={() => meta.refetch()} />;
  if (!meta.data || !f || !judge) return <Loading what="the test set-up" />;
  const m = meta.data;
  if (!m.can_edit) return <Failed text="Starting a test needs the admin:settings:edit permission." />;

  const scorers = m.scorers.filter((s) => s.enabled !== false);
  const ctxScorers = scorers.filter((s) => s.needs_context);
  const ctxNames = ctxScorers.map((s) => s.name).join(' and ');
  // real usage and a set without reference text: those scorers are left out, with one line saying why
  const hideCtx = real || (f.kind === 'dataset' && !hasContext);
  const shown = hideCtx ? scorers.filter((s) => !s.needs_context) : scorers;
  const limit = m.settings?.max_experiment_usd ?? 25;
  const e = est.data;
  const fresh = bodyKey === JSON.stringify(body);
  const over = !!e && e.total_usd != null && e.total_usd > limit;
  const confirmed = overOk === bodyKey;
  const estErr = est.isError ? errText(est.error, 'estimate the cost') : null;
  const textOff = real && !!estErr && /kept|keep/i.test(estErr);
  const sameModel = !real && f.target.conn === judge.conn && f.target.model === judge.model;
  const judgeOpt = optionOf(options, m, judge);
  const judgeLabel = judgeOpt ? `${judgeOpt.label} · ${judgeOpt.group}` : judge.model;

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
  const name = <NameField value={f.name} onChange={(v) => set({ name: v })} />;
  const target = <ModelSelect meta={m} opts={options} id="target" label="Model" value={f.target} onChange={(p) => set({ target: p })} />;
  const area = (label: string, value: string, onChange: (v: string) => void, placeholder: string, extra?: object) => (
    <label className={LABEL}>{label}
      <textarea value={value} onChange={(ev) => onChange(ev.target.value)} rows={4} maxLength={8000} className={INPUT} style={{ borderColor: T.border, color: T.text }} placeholder={placeholder} {...extra} />
    </label>
  );

  return (
    <div className="flex min-h-0 flex-col" data-ai-eval-new>
      <EvalHeader title="New test" sub="Pick what to test, then what to check."
        actions={<><CostLimit meta={m} /><Link href="/ai/evaluations?results=1" className={BTN} style={{ borderColor: T.border, color: T.ink2 }}>Cancel</Link></>} />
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

          {!m.connections.length && (
            <p className="m-0 rounded-md border px-3 py-2 text-[12.5px]" style={{ borderColor: '#FDE68A', background: '#FFFBEB', color: T.warning }}>
              There is no model {real ? 'to act as the judge' : 'to test'} yet. <Link href="/ai/gateway?tab=providers" className="font-semibold underline">Add one under AI gateway → Providers</Link>, then come back.
            </p>
          )}

          <Box title={KINDS.find((k) => k.kind === f.kind)!.title} data-ai-eval-fields={f.kind}>
            <div className="flex flex-col gap-3 p-3" style={{ color: T.ink2 }}>
              {f.kind === 'question' && (<>
                <div className="grid gap-3 md:grid-cols-2">{target}{name}</div>
                <div className="grid gap-3 md:grid-cols-3">
                  {area('Question', f.question, (v) => set({ question: v }), 'e.g. What documents does a customer need to open a savings account?', { 'data-ai-eval-question': '' })}
                  {area('Expected answer (optional)', f.expected, (v) => set({ expected: v }), 'What a good answer should say')}
                  {area('Reference text (optional)', f.reference, (v) => set({ reference: v }), 'The facts the answer must stick to, e.g. the policy text', { 'data-ai-eval-reference': '' })}
                </div>
              </>)}
              {f.kind === 'dataset' && (
                <div className="grid items-start gap-3 md:grid-cols-3">
                  {target}
                  <div className="flex flex-col gap-1">
                    <Select label="Question set" value={f.dataset ?? ''} onChange={(v) => set({ dataset: v ? Number(v) : null })}>
                      <option value="">Choose a question set…</option>
                      {m.datasets.map((d) => <option key={d.id} value={d.id}>{d.name} ({d.item_count} questions)</option>)}
                    </Select>
                    <Link href="/ai/evaluations/datasets" className={`self-start text-[11.5px] font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>Make or change a question set</Link>
                  </div>
                  {name}
                </div>
              )}
              {real && <RealFields meta={m} src={f.kind as RealSource} f={f.filt} set={(x) => set({ filt: x })} name={name} />}
            </div>
          </Box>

          <Box title="What to check" sub="Tick the scorers to use. A test passes when every scorer's average meets its pass mark.">
            <p className="m-0 border-b px-3 py-2 text-[12px]" style={{ borderColor: T.line, color: T.ink2 }}>
              Each scorer gives 0 (worst) to 1 (best); for Bias, Toxicity and Hallucination lower is better.
            </p>
            <ul className="m-0 list-none p-0" data-ai-eval-scorers="">
              {shown.map((s) => {
                const blocked = s.needs_context && !hasContext;
                const on = s.key in f.scorers && !blocked;
                const id = `sc-${s.key.replace(/\W/g, '-')}`;
                return (
                  <li key={s.key} className="flex flex-wrap items-start gap-3 border-b px-3 py-2 last:border-b-0" style={{ borderColor: T.line, opacity: blocked ? 0.55 : 1 }}>
                    <input id={id} type="checkbox" checked={on} disabled={blocked} className="mt-1"
                      onChange={() => { const next = { ...f.scorers }; if (on) delete next[s.key]; else next[s.key] = s.threshold; set({ scorers: next }); }} />
                    <label htmlFor={id} className={`min-w-0 flex-1 ${blocked ? '' : 'cursor-pointer'}`}>
                      <span className="text-[12.5px] font-semibold" style={{ color: T.text }}>{s.name}</span>
                      <p className="m-0 line-clamp-2 text-[11.5px] leading-snug" style={{ color: T.muted }}>{blocked ? 'Fill in "Reference text" above to use it.' : s.description}</p>
                    </label>
                    <label className="flex shrink-0 items-center gap-1.5 text-[11.5px] font-semibold" style={{ color: T.ink2 }}>
                      Pass if score {s.direction === 'higher' ? '≥' : '≤'}
                      <input type="number" min={0} max={1} step={0.05} value={f.scorers[s.key] ?? s.threshold} disabled={!on}
                        onChange={(ev) => set({ scorers: { ...f.scorers, [s.key]: Math.min(1, Math.max(0, Number(ev.target.value))) } })}
                        aria-label={`${s.name}: pass if score ${s.direction === 'higher' ? 'at least' : 'at most'}`} className={`${INPUT} w-[72px] py-1 text-right tabular-nums`} style={{ borderColor: T.border }} />
                    </label>
                  </li>
                );
              })}
            </ul>
            {hideCtx && ctxScorers.length > 0 && (
              <p className="m-0 border-t px-3 py-2 text-[12px]" style={{ borderColor: T.line, color: T.muted }} data-ai-eval-no-reference="">
                {ctxNames} need reference text, which {real ? 'real conversations don\'t have' : 'this question set doesn\'t have'}.
              </p>
            )}
            <div className="flex flex-col gap-1.5 border-t px-3 py-2.5 text-[12.5px]" style={{ borderColor: T.border, color: T.ink2 }} data-ai-eval-judge="">
              <div className="flex flex-wrap items-center gap-x-1.5">
                <span className="font-semibold">Judge (gives the scores):</span>
                <span style={{ color: T.text }}>{judge.conn ? judgeLabel : 'none yet'}</span>
                <span aria-hidden>·</span>
                <button type="button" onClick={() => setJudgeOpen(!judgeOpen)} aria-expanded={judgeOpen} className={`font-semibold underline ${focusRing}`} style={{ color: T.base }}>
                  {judgeOpen ? 'Done' : 'Change'}
                </button>
              </div>
              {judgeOpen && <div className="max-w-[460px]"><ModelSelect meta={m} opts={options} id="judge" value={judge} onChange={(p) => set({ judge: p })} /></div>}
              {sameModel && <p className="m-0 text-[12px]" style={{ color: T.warning }}>The judge is the model being tested: it will score its own answers. A different model is fairer.</p>}
            </div>
          </Box>

          <div className="flex flex-col gap-2 rounded-xl border bg-white px-3 py-3" style={{ borderColor: '#C9D9E8' }} data-ai-eval-estimate="">
            {!body ? <p className="m-0 text-[12.5px]" style={{ color: T.muted }}>{f.kind === 'question' ? 'Type a question, pick a model, a judge model' : real ? 'Pick a judge model' : 'Pick a model, a question set, a judge model'} and at least one scorer to see the estimate.</p>
              : estErr ? (
                <p className="m-0 flex flex-wrap items-center gap-2 text-[12.5px]" role="status" style={{ color: real ? T.warning : T.danger }} data-ai-eval-nothing="">
                  <span>{estErr}</span>
                  {real && (textOff || !m.real_usage[f.kind as RealSource].keeps_text) && <Link href={SOURCE_SETTINGS[f.kind as RealSource].href} className="font-semibold underline">Open {SOURCE_SETTINGS[f.kind as RealSource].label.split(' (')[0]}</Link>}
                  <button type="button" onClick={() => est.refetch()} disabled={est.isFetching} className={BTN} style={{ borderColor: T.border, color: T.ink2 }} data-action="estimate-retry">
                    <RotateCw size={13} aria-hidden /> {est.isFetching ? 'Trying…' : 'Retry'}
                  </button>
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
