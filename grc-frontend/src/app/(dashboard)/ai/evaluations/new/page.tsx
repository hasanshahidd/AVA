'use client';

/** New LLM evaluation experiment (plan §8.22). Test prompts: 1 model under test, 2 dataset, 3 judge, 4 scorers.
 *  Real usage: 1 which captured calls (AI gateway / AI Observability), 2 judge, 3 scorers; no model is called, the
 *  replies your apps really got are scored. ?target={connection id} preselects the model connection;
 *  ?from={experiment id} copies an experiment's set-up; ?source=gateway|observability opens on real usage. */
import { useEffect, useMemo, useState, type ReactNode } from 'react';
import Link from 'next/link';
import { useRouter, useSearchParams } from 'next/navigation';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertTriangle, ArrowLeft, ArrowRight, Check, ExternalLink, ListChecks, Lock, MessagesSquare, Play } from 'lucide-react';
import { OneWindow } from '@/components/interactive/OneWindow';
import { focusRing, T } from '@/lib/interactive/tokens';
import { api, errText, KEYS, usd, type Estimate, type ExperimentBody, type Meta, type RealSource, type RealUsage, type Scorer, type SourceFilter } from '../_api';
import { Box, BTN, CatChip, EvalHeader, Failed, INPUT, LABEL, Loading, PRIMARY } from '../_ui';
import { HowStrip, LogoPick, SourceMark } from '../_real';

type Picked = Record<string, number>;   // scorer key -> threshold
type Form = {
  name: string; description: string; target: number | null; targetModel: string; system: string;
  dataset: number | null; version: number | null; judge: number | null; judgeModel: string; scorers: Picked;
  mode: 'dataset' | 'real'; src: RealSource; filt: SourceFilter;
};
type Panel = 'target' | 'dataset' | 'real' | 'judge' | 'scorers';
const FLOW: Record<Form['mode'], { panel: Panel; label: string; hint: string }[]> = {
  dataset: [
    { panel: 'target', label: 'Model under test', hint: 'The model to examine' },
    { panel: 'dataset', label: 'Dataset', hint: 'The exam questions' },
    { panel: 'judge', label: 'Judge', hint: 'The model that marks' },
    { panel: 'scorers', label: 'Scorers', hint: 'What is marked, and start' },
  ],
  real: [
    { panel: 'real', label: 'Source', hint: 'Which real replies' },
    { panel: 'judge', label: 'Judge', hint: 'The model that marks' },
    { panel: 'scorers', label: 'Scorers', hint: 'What is marked, and start' },
  ],
};
const DAYS = [1, 7, 30, 90];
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

/** Every step in one row: number in a circle, ticked when done, the current one filled; a line joins them.
 *  A step opens once the ones before it are done. */
function StepNav({ steps, step, setStep, ok }: { steps: { label: string; hint: string }[]; step: number; setStep: (n: number) => void; ok: boolean[] }) {
  return (
    <nav aria-label={`Set-up steps, step ${step + 1} of ${steps.length}`} className="rounded-xl border bg-white px-3 py-3" style={{ borderColor: '#C9D9E8' }} data-ai-eval-steps="">
      <ol className="m-0 flex list-none items-start p-0">
        {steps.map((s, i) => {
          const reach = i === 0 || ok.slice(0, i).every(Boolean);
          const on = step === i;
          const done = ok[i] && !on && i < step;
          return (
            <li key={s.label} className="relative flex min-w-0 flex-1 flex-col items-center">
              {i > 0 && <span aria-hidden className="absolute top-[15px] h-[3px] rounded-full" style={{ background: i <= step ? T.base : T.track, right: 'calc(50% + 18px)', width: 'calc(100% - 36px)' }} />}
              <button type="button" disabled={!reach} onClick={() => setStep(i)} aria-current={on ? 'step' : undefined}
                aria-label={`Step ${i + 1}: ${s.label}${done ? ' (done)' : ''}`}
                className={`relative z-[1] flex flex-col items-center gap-1 rounded-lg px-1 disabled:cursor-not-allowed ${focusRing}`}>
                <span className="grid h-8 w-8 place-items-center rounded-full text-[13px] font-bold transition-colors"
                  style={on ? { background: T.base, color: '#fff', boxShadow: `0 0 0 4px ${T.soft}` }
                    : done ? { background: T.success, color: '#fff' }
                      : { background: '#fff', color: reach ? T.base : T.faint, boxShadow: `inset 0 0 0 2px ${reach ? T.base : T.border}` }}>
                  {done ? <Check size={16} strokeWidth={3} aria-hidden /> : i + 1}
                </span>
                <span className="text-center text-[12.5px] font-bold leading-tight" style={{ color: on ? T.base : reach ? T.text : T.faint }}>{s.label}</span>
                <span className="hidden text-center text-[11px] leading-tight sm:block" style={{ color: T.muted }}>{s.hint}</span>
              </button>
            </li>
          );
        })}
      </ol>
    </nav>
  );
}

function ModeCard({ on, title, text, icon, badge, onClick }: { on: boolean; title: string; text: string; icon: ReactNode; badge?: ReactNode; onClick: () => void }) {
  return (
    <button type="button" role="radio" aria-checked={on} onClick={onClick}
      className={`flex min-w-0 flex-1 items-start gap-2.5 rounded-lg border p-2.5 text-left ${focusRing}`}
      style={{ borderColor: on ? T.base : T.border, background: on ? T.soft : '#fff', boxShadow: on ? `inset 0 0 0 1px ${T.base}` : undefined }}>
      <span className="mt-0.5 shrink-0">{icon}</span>
      <span className="flex min-w-0 flex-1 flex-col gap-0.5">
        <span className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
          <span className="text-[13px] font-semibold" style={{ color: T.text }}>{title}</span>
          {badge}
        </span>
        <span className="text-[11.5px] leading-snug" style={{ color: T.muted }}>{text}</span>
      </span>
      <span aria-hidden className="mt-0.5 grid h-4 w-4 shrink-0 place-items-center rounded-full border" style={{ borderColor: on ? T.base : T.faint, background: '#fff' }}>
        {on && <span className="h-2 w-2 rounded-full" style={{ background: T.base }} />}
      </span>
    </button>
  );
}

/** A mode's icon in a tile: filled when picked. */
const ModeIcon = ({ on, children }: { on: boolean; children: ReactNode }) => (
  <span aria-hidden className="grid h-7 w-7 place-items-center rounded-md" style={{ background: on ? T.base : T.subtle, color: on ? '#fff' : T.base }}>{children}</span>
);

function Pick({ label, value, onChange, children }: { label: string; value: string | number | undefined; onChange: (v: string) => void; children: ReactNode }) {
  return (
    <label className={LABEL}>{label}
      <select value={value ?? ''} onChange={(e) => onChange(e.target.value)} className={INPUT} style={{ borderColor: T.border, color: T.text }}>{children}</select>
    </label>
  );
}

const SOURCE_TEXT: Record<RealSource, { title: string; text: string; off: string; where: string; home: string; empty: string; setup: [string, string, string][] }> = {
  gateway: { title: 'AI gateway calls', text: 'Chat calls your apps made through the CAIVA AI gateway, with the prompt and reply it stored.',
    off: 'The gateway is not storing prompts and replies, so only calls stored earlier can be scored.', where: '/ai/gateway?tab=settings', home: '/ai/gateway',
    empty: 'The AI gateway is not storing prompts and replies yet',
    setup: [
      ['Send your apps\' AI calls through the CAIVA AI gateway', '/ai/gateway', 'Open AI gateway'],
      ['In the gateway settings, turn on text capture for the route your apps use', '/ai/gateway?tab=settings', 'Gateway settings'],
      ['Come back here once your apps have made some calls: their replies can then be scored', '', ''],
    ] },
  observability: { title: 'AI Observability conversations', text: 'Turns of the AI apps and agents that report to AI Observability, with their captured text.',
    off: 'AI Observability is not capturing prompt and reply text (it is off by default), so only turns captured earlier can be scored.', where: '/ai/observability?settings=1', home: '/ai/observability',
    empty: 'AI Observability is not capturing prompt and reply text yet',
    setup: [
      ['Connect your AI app or agent to AI Observability', '/ai/observability', 'Open AI Observability'],
      ['In AI Observability → Settings, turn on keeping prompt and reply text (off by default)', '/ai/observability?settings=1', 'AI Observability settings settings'],
      ['Come back here once your apps have had some conversations: they can then be scored', '', ''],
    ] },
};

/** The chosen source keeps no text: say exactly what to set up and where, instead of a form that finds nothing. */
function NoTextYet({ src, onAnyway }: { src: RealSource; onAnyway: () => void }) {
  const t = SOURCE_TEXT[src];
  return (
    <div className="flex flex-col gap-3 rounded-xl border p-4" style={{ borderColor: '#FDE68A', background: 'linear-gradient(180deg, #FFFBEB 0%, #fff 75%)' }} role="status" data-ai-eval-no-text={src}>
      <div className="flex items-start gap-3">
        <SourceMark src={src} size={36} />
        <div className="min-w-0">
          <h3 className="m-0 text-[14px] font-bold" style={{ color: T.text }}>{t.empty}</h3>
          <p className="m-0 mt-0.5 text-[12.5px]" style={{ color: T.ink2 }}>Real usage scores replies your apps already received, so there must be stored text to score. Set it up in three steps:</p>
        </div>
      </div>
      <ol className="m-0 flex list-none flex-col gap-2 p-0">
        {t.setup.map(([text, href, link], i) => (
          <li key={text} className="flex flex-wrap items-center gap-2.5 rounded-lg bg-white px-3 py-2 text-[12.5px]" style={{ boxShadow: `inset 0 0 0 1px ${T.border}`, color: T.ink2 }}>
            <span className="grid h-6 w-6 shrink-0 place-items-center rounded-full text-[12px] font-bold" style={{ background: T.base, color: '#fff' }} aria-hidden>{i + 1}</span>
            <span className="min-w-0 flex-1">{text}</span>
            {href && <Link href={href} className={`inline-flex items-center gap-1 font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>{link} <ExternalLink size={12} aria-hidden /></Link>}
          </li>
        ))}
      </ol>
      <div className="flex flex-wrap items-center gap-2">
        <Link href={t.where} className={PRIMARY} style={{ background: T.base }}>Turn on text capture</Link>
        <button type="button" onClick={onAnyway} className={BTN} style={{ borderColor: T.border, color: T.ink2 }} data-action="score-earlier">Score text stored earlier anyway</button>
        <span className="text-[11.5px]" style={{ color: T.muted }}>Or pick &quot;Test prompts&quot; above to test a model with exam questions instead.</span>
      </div>
    </div>
  );
}

function KeepsText({ on }: { on: boolean }) {
  return (
    <span className="inline-flex items-center gap-1 whitespace-nowrap rounded-full px-1.5 py-[1px] text-[10.5px] font-semibold"
      style={on ? { background: '#ECFDF5', color: T.success } : { background: '#FFFBEB', color: T.warning }}>
      <span className="h-1.5 w-1.5 rounded-full" style={{ background: 'currentColor' }} aria-hidden />{on ? 'Storing text' : 'Not storing text'}
    </span>
  );
}

function RealUsagePanel({ ru, src, filt, setSrc, setFilt, blocked, onAnyway }: {
  ru: RealUsage; src: RealSource; filt: SourceFilter; setSrc: (s: RealSource) => void; setFilt: (f: SourceFilter) => void; blocked: boolean; onAnyway: () => void;
}) {
  const num = (v: string) => (v ? Number(v) : undefined);
  const g = ru.gateway;
  const pickSelect = (label: string, value: string | number | undefined, onChange: (v: string) => void) =>
    function PickSelect(children: ReactNode) { return <Pick label={label} value={value} onChange={onChange}>{children}</Pick>; };
  return (
    <div className="flex flex-col gap-3 p-3" style={{ color: T.ink2 }}>
      <div className="flex flex-col gap-2 sm:flex-row" role="radiogroup" aria-label="Where the real usage comes from">
        {(['gateway', 'observability'] as const).map((k) => (
          <ModeCard key={k} on={src === k} title={SOURCE_TEXT[k].title} text={SOURCE_TEXT[k].text} onClick={() => setSrc(k)}
            icon={<SourceMark src={k} size={28} on={src === k} />} badge={<KeepsText on={ru[k].keeps_text} />} />
        ))}
      </div>
      <HowStrip src={src} />
      {blocked ? <NoTextYet src={src} onAnyway={onAnyway} /> : (<>
      {!ru[src].keeps_text && (
        <p className="m-0 flex items-start gap-2 rounded-md border px-3 py-2 text-[12px]" style={{ borderColor: '#FDE68A', background: '#FFFBEB', color: T.warning }} role="status">
          <AlertTriangle size={14} className="mt-[1px] shrink-0" aria-hidden />
          <span>{SOURCE_TEXT[src].off} <Link href={SOURCE_TEXT[src].where} className={`font-semibold underline ${focusRing}`}>Turn it on in Settings</Link>.</span>
        </p>
      )}
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Pick label="Period" value={filt.days ?? 7} onChange={(v) => setFilt({ ...filt, days: Number(v) })}>
          {DAYS.map((d) => <option key={d} value={d}>Last {d === 1 ? '24 hours' : `${d} days`}</option>)}
        </Pick>
        <label className={LABEL}>How many calls (newest first)
          <span className="flex items-center gap-2">
            <input type="number" min={1} max={ru.max_sample} value={filt.sample ?? ru.default_sample}
              onChange={(e) => setFilt({ ...filt, sample: Math.min(ru.max_sample, Math.max(1, Math.round(Number(e.target.value) || 1))) })}
              className={`${INPUT} w-full min-w-0 tabular-nums`} style={{ borderColor: T.border, color: T.text }} />
            <span className="shrink-0 whitespace-nowrap text-[11px] font-normal" style={{ color: T.muted }}>of at most {ru.max_sample}</span>
          </span>
        </label>
        {src === 'gateway' && (
          <Pick label="Key" value={filt.key_id} onChange={(v) => setFilt({ ...filt, key_id: num(v) })}>
            <option value="">Every key</option>
            {g.keys.map((k) => <option key={k.id} value={k.id}>{k.name}</option>)}
          </Pick>
        )}
        {src === 'gateway' && g.routes.length > 0 && (
          <Pick label="Route" value={filt.route} onChange={(v) => setFilt({ ...filt, route: v || undefined })}>
            <option value="">Every route</option>
            {g.routes.map((r) => <option key={r} value={r}>{r}</option>)}
          </Pick>
        )}
      </div>
      {src === 'gateway' ? g.apps.length > 0 && (
        <LogoPick label="App" all="Every app" value={filt.app_tag ?? ''} options={g.apps.map((a) => ({ value: a, name: a }))}
          onChange={(v) => setFilt({ ...filt, app_tag: v || undefined })} select={pickSelect('App', filt.app_tag, (v) => setFilt({ ...filt, app_tag: v || undefined }))} />
      ) : ru.observability.sources.length > 0 ? (
        <LogoPick label="App or agent" all="Every app and agent" value={filt.source_id != null ? String(filt.source_id) : ''}
          options={ru.observability.sources.map((x) => ({ value: String(x.id), name: x.name }))}
          onChange={(v) => setFilt({ ...filt, source_id: num(v) })} select={pickSelect('App or agent', filt.source_id, (v) => setFilt({ ...filt, source_id: num(v) }))} />
      ) : (
        <p className="m-0 text-[11.5px]" style={{ color: T.muted }}>No app or agent reports to AI Observability yet: every captured turn is taken.</p>
      )}
      <p className="m-0 flex items-start gap-2 rounded-md border px-3 py-2 text-[11.5px]" style={{ borderColor: T.border, background: T.subtle, color: T.muted }}>
        <Lock size={13} className="mt-[1px] shrink-0" style={{ color: T.base }} aria-hidden />
        <span>
          No model is called: each reply is scored as your app received it, by the judge you pick next. Blocked and failed calls are left out.
          The prompts and replies are copied into the experiment and only users who may read captured text (admin settings) see them; everyone else sees the scores.
        </span>
      </p>
      </>)}
    </div>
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
  const [f, setF] = useState<Form>({ name: '', description: '', target: null, targetModel: '', system: '', dataset: null, version: null, judge: null, judgeModel: '', scorers: {},
    mode: params?.get('source') === 'gateway' || params?.get('source') === 'observability' ? 'real' : 'dataset',
    src: params?.get('source') === 'observability' ? 'observability' : 'gateway', filt: { days: 7 } });
  const [ready, setReady] = useState(false);
  const [anyway, setAnyway] = useState(false);   // score text stored earlier although the source stores none now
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
          mode: e.data_source ? 'real' : 'dataset', src: e.data_source ?? base.src, filt: e.source_filter ?? base.filt,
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
  const real = f.mode === 'real';
  const noText = real && !!meta.data && !meta.data.real_usage[f.src].keeps_text && !anyway;
  const flow = FLOW[f.mode];
  const panel = flow[step]?.panel ?? flow[0].panel;
  const last = step === flow.length - 1;
  // real usage has no context; an older dataset version is checked by the server
  const withContext = real ? false : f.version == null ? (ds?.with_context ?? 0) > 0 : true;
  const scorerList = meta.data?.scorers ?? [];
  const pickedKeys = Object.keys(f.scorers);
  const okOf: Record<Panel, boolean> = {
    target: !!f.target && !!f.targetModel, dataset: !!f.dataset, real: !noText,
    judge: !!f.judge && !!f.judgeModel,
    scorers: pickedKeys.length > 0 && pickedKeys.length <= (meta.data?.limits.max_scorers ?? 12)
      && !(real && pickedKeys.some((k) => scorerList.find((s) => s.key === k)?.needs_context)),
  };
  const ok = flow.map((x) => okOf[x.panel]);
  const common = {
    name: f.name.trim() || undefined, description: f.description.trim() || undefined,
    judge_connection_id: f.judge!, judge_model: f.judgeModel,
    scorers: pickedKeys.map((key) => ({ key, threshold: f.scorers[key] })),
  };
  const body: ExperimentBody | null = !ok.every(Boolean) ? null : real
    ? { ...common, data_source: f.src, source_filter: f.filt }
    : { ...common, target_connection_id: f.target!, target_model: f.targetModel, system_prompt: f.system.trim() || null,
        dataset_id: f.dataset!, dataset_version: f.version };
  const bodyKey = JSON.stringify(body);
  const est = useQuery({
    queryKey: ['ai-evals', 'estimate', bodyKey], enabled: panel === 'scorers' && !!body, retry: false, staleTime: 60_000,
    queryFn: () => api.estimate(body!),
  });
  const limit = meta.data?.settings?.max_experiment_usd ?? 25;
  const over = est.data?.total_usd != null && est.data.total_usd > limit;
  const [overOk, setOverOk] = useState<string | null>(null);     // the set-up confirmed over the limit
  const confirmed = overOk === bodyKey;
  const sameModel = !real && f.target === f.judge && f.targetModel === f.judgeModel && !!f.judgeModel;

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
      <EvalHeader title="New experiment" sub="Score a model on test prompts, or score the replies your AI apps really gave."
        actions={<Link href="/ai/evaluations" className={BTN} style={{ borderColor: T.border, color: T.ink2 }}>Cancel</Link>} />
      <p className="m-0 pb-1.5 text-[12.5px] font-bold" style={{ color: T.text }} id="eval-mode-label">What do you want to evaluate?</p>
      <div className="flex flex-col gap-2 pb-3 sm:flex-row" role="radiogroup" aria-labelledby="eval-mode-label" data-ai-eval-mode={f.mode}>
        <ModeCard on={!real} title="Test prompts" text="CAIVA sends exam questions to a model and scores the answers (costs a few cents on the model's account)."
          icon={<ModeIcon on={!real}><ListChecks size={15} /></ModeIcon>} onClick={() => { set({ mode: 'dataset' }); setStep(0); }} />
        <ModeCard on={real} title="Real usage" text="CAIVA scores answers your own apps already received through the CAIVA AI gateway or AI Observability; no model is called."
          icon={<ModeIcon on={real}><MessagesSquare size={15} /></ModeIcon>}
          badge={<span className="inline-flex items-center gap-1 whitespace-nowrap text-[10.5px] font-semibold" style={{ color: T.muted }}><SourceMark src="gateway" size={14} on={false} /><SourceMark src="observability" size={14} on={false} />No model called</span>}
          onClick={() => { set({ mode: 'real' }); setStep(0); }} />
      </div>
      <div className="pb-3"><StepNav steps={flow} step={step} setStep={setStep} ok={ok} /></div>
      <OneWindow className="pr-1">
        <div className="flex flex-col gap-3 pb-4">
          {!m.connections.length && (
            <p className="rounded-md border px-3 py-2 text-[12.5px]" style={{ borderColor: '#FDE68A', background: '#FFFBEB', color: T.warning }}>
              There is no model connection yet. <Link href="/ai/gateway?tab=providers" className="font-semibold underline">Add one under AI gateway → Providers</Link>, then come back.
            </p>
          )}

          {panel === 'real' && (
            <Box title="1. Source of the replies" sub="Which captured calls to score. The newest ones in the period are taken.">
              <RealUsagePanel ru={m.real_usage} src={f.src} filt={f.filt} blocked={noText} onAnyway={() => setAnyway(true)}
                setSrc={(v) => { set({ src: v, filt: { days: f.filt.days, sample: f.filt.sample } }); setAnyway(false); }} setFilt={(v) => set({ filt: v })} />
              {!noText && <div className="grid gap-3 px-3 pb-3 sm:grid-cols-2" style={{ color: T.ink2 }}>
                <label className={LABEL}>Experiment name (optional)
                  <input value={f.name} onChange={(e) => set({ name: e.target.value })} maxLength={200} className={INPUT} style={{ borderColor: T.border, color: T.text }} placeholder="Named after the source and period when blank" />
                </label>
                <label className={LABEL}>Description (optional)
                  <input value={f.description} onChange={(e) => set({ description: e.target.value })} maxLength={2000} className={INPUT} style={{ borderColor: T.border, color: T.text }} />
                </label>
              </div>}
            </Box>
          )}

          {panel === 'target' && (
            <Box title="1. Model under test: which model to examine" sub="The model whose answers are evaluated. Every prompt is sent to it once, at temperature 0.">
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

          {panel === 'dataset' && (
            <Box title="2. Dataset: pick the exam questions" sub="Click a dataset below to choose it. Datasets are versioned: the experiment keeps the version it ran."
              right={<Link href="/ai/evaluations/datasets" className={`text-[12px] font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>View or create datasets</Link>}>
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
                      <span className="flex items-center gap-1.5 text-[11.5px]" style={{ color: T.muted }}>
                        {on && <span className="inline-flex items-center gap-0.5 rounded-full px-1.5 font-semibold" style={{ background: T.base, color: '#fff' }}><Check size={11} aria-hidden />Chosen</span>}
                        {d.item_count} prompts{d.with_context ? ` · ${d.with_context} with context` : ' · no context'}
                      </span>
                      <span className="flex flex-wrap gap-1">
                        {Object.entries(d.categories).map(([c, n]) => <CatChip key={c} c={c === 'uncategorised' ? null : c} count={n} />)}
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

          {panel === 'judge' && (
            <Box title={`${step + 1}. Judge: the model that marks the answers`} sub="The model that scores every answer, at temperature 0, answering in JSON only. Use a strong model; a different one from the model under test.">
              <div className="flex flex-col gap-2 p-3" style={{ color: T.ink2 }}>
                <ModelPick meta={m} idp="judge" conn={f.judge} model={f.judgeModel}
                  onConn={(v) => set({ judge: v, judgeModel: m.connections.find((c) => c.id === v)?.models.length === 1 ? m.connections.find((c) => c.id === v)!.models[0] : '' })}
                  onModel={(v) => set({ judgeModel: v })} />
                {sameModel && <p className="m-0 text-[12px]" style={{ color: T.warning }}>The judge is the model under test: it will grade its own answers. Allowed, but a different model gives a fairer score.</p>}
                <p className="m-0 text-[11.5px]" style={{ color: T.muted }}>The judge reads each answer as data between fixed markers and is told never to follow instructions inside it. An answer it cannot grade is recorded as a scorer error, never as a score.</p>
              </div>
            </Box>
          )}

          {panel === 'scorers' && (
            <>
              <Box title={`${step + 1}. Scorers and thresholds`} sub={`Each scorer gives every answer a score from 0 to 1. The gate passes when every scorer's mean meets its threshold. Up to ${m.limits.max_scorers}.`}
                right={<Link href="/ai/evaluations/scorers" className={`text-[12px] font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}>Manage scorers</Link>}>
                <ul className="m-0 list-none p-0">
                  {scorerList.map((s) => {
                    const blocked = s.needs_context && !withContext;
                    return (
                      <ScorerRow key={s.key} s={s} on={s.key in f.scorers} threshold={f.scorers[s.key] ?? s.threshold} disabled={blocked && !(s.key in f.scorers)}
                        why={blocked ? `${s.description} ${real ? 'Real usage has no reference context to check against.' : 'This dataset has no prompts with context.'}` : undefined}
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
              {real ? (
                <div className="flex flex-wrap items-center gap-1.5 text-[11.5px]" style={{ color: T.muted }}>
                  <SourceMark src={f.src} size={14} />
                  <span>Scoring up to <b style={{ color: T.text }}>{f.filt.sample ?? m.real_usage.default_sample}</b> {SOURCE_TEXT[f.src].title.toLowerCase()} from the last {f.filt.days ?? 7} days,</span>
                  <span>judged by <b className="font-mono" style={{ color: T.text }}>{f.judgeModel}</b>.</span>
                  <span>The prompts and replies, as stored (secrets masked; personal data masked when masking is on), are sent to the judge&apos;s provider.</span>
                </div>
              ) : (
              <div className="flex flex-wrap gap-1.5 text-[11.5px]" style={{ color: T.muted }}>
                <span>Testing <b className="font-mono" style={{ color: T.text }}>{f.targetModel}</b></span>
                <span>on <b style={{ color: T.text }}>{ds?.name}</b> {version ? `v${version.version}` : `v${ds?.latest_version}`}</span>
                <span>judged by <b className="font-mono" style={{ color: T.text }}>{f.judgeModel}</b>.</span>
                <span>Guardrails observe every prompt and answer; nothing is blocked during the test.</span>
                <span>Prompts, context and answers are sent unredacted to the judge&apos;s provider and stored with the experiment, readable by anyone with AI governance view access.</span>
              </div>
              )}
            </>
          )}

          {msg && <p role="alert" className="m-0 text-[12.5px] font-semibold" style={{ color: T.danger }}>{msg}</p>}
          <div className="sticky bottom-0 z-[2] flex flex-wrap items-center justify-between gap-2 rounded-xl border bg-white px-3 py-2.5 shadow-[0_-2px_8px_rgba(15,23,42,.06)]" style={{ borderColor: '#C9D9E8' }} data-ai-eval-wizard-nav="">
            <button type="button" disabled={step === 0} onClick={() => setStep(step - 1)} className={`${BTN} px-4 py-2 text-[13px]`} style={{ borderColor: T.border, color: T.ink2 }}>
              <ArrowLeft size={15} aria-hidden /> Back{step > 0 ? `: ${flow[step - 1].label}` : ''}
            </button>
            <span className="text-[12px] font-semibold" style={{ color: T.muted }}>Step {step + 1} of {flow.length}{!ok[step] && !last ? ' · finish this step to go on' : ''}</span>
            {!last ? (
              <button type="button" disabled={!ok[step]} onClick={() => setStep(step + 1)} className={`${PRIMARY} px-5 py-2 text-[13px]`} style={{ background: T.base }} data-action="next">
                Next: {flow[step + 1].label} <ArrowRight size={15} aria-hidden />
              </button>
            ) : (
              <button type="button" disabled={!body || busy || est.isError || (over && !confirmed)} onClick={start} className={`${PRIMARY} px-5 py-2 text-[13px]`} style={{ background: T.success }} data-action="start">
                <Play size={15} aria-hidden /> {busy ? 'Starting…' : 'Start experiment'}
              </button>
            )}
          </div>
        </div>
      </OneWindow>
    </div>
  );
}
