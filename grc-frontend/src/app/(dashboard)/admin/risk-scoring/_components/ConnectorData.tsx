'use client';

/**
 * "Connector data": whether it counts and the most it can add (per asset kind), then every connector as a small card,
 * grouped by type. A connected connector has one thin bar per asset kind it can count on (Internal / Websites); per
 * kind the connected bars add up to 100%. Clicking a connected card opens its checks and fields (ConnectorDetail),
 * whose shares add up to 100% inside it. CAIVA's own AI governance reading has its own card at the top.
 * ?addField=<provider>:<key> opens that connector and ticks that field (the "Use in Risk Posture" link on an asset);
 * ?ai=1 opens the AI governance checks.
 */
import { useEffect, useState } from 'react';
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { Activity, Bot, Boxes, ChevronDown, ChevronRight, Cpu, Fingerprint, Globe, MessageSquare, Mic, Plug, ShieldAlert, Ticket, Users } from 'lucide-react';
import { ConnectorLogo } from '@/components/integrations/ConnectorLogo';
import { telemetryApi, type TelConfig, type TelGroup, type TelSource, type TelType } from '@/lib/interactive/telemetry';
import { Box } from '../../ai-guardrails/_box';
import { AnimatedModal } from '@/components/ui/AnimatedModal';
import ConnectorDetail from './ConnectorDetail';
import { MiniTotal } from './MainScore';
import { GROUP_LABEL, SHARE_KEY, groupConnected, groupTotal, sourceCfg, withShare, withTicks } from './edit';

type Props = { cfg: TelConfig; setCfg: (c: TelConfig) => void; defaults: TelConfig; types: TelType[]; editable: boolean };

const AI_TYPE = 'ai_usage';
const AI_SRC = 'caiva_ai';
const BAR_LABEL: Record<TelGroup, string> = { internal: 'Internal', external: 'Websites' };
const ICON: Record<string, typeof Cpu> = {
  edr: Cpu, siem: Activity, identity: Fingerprint, pentest: ShieldAlert, cmdb: Boxes,
  easm_source: Globe, collab: MessageSquare, ticketing: Ticket, directory: Users, transcribe: Mic, ai_usage: Bot,
};
const scores = (ty: TelType, s: TelSource) => ty.scores !== false && s.scores !== false && ty.groups.length > 0;

/** One thin bar: a connector's share for one asset kind. */
function Bar({ ty, s, g, cfg, setCfg, editable }: { ty: TelType; s: TelSource; g: TelGroup; cfg: TelConfig; setCfg: (c: TelConfig) => void; editable: boolean }) {
  const v = sourceCfg(cfg, ty.key, s.key)[SHARE_KEY[g]] ?? 0;
  return (
    <label className="grid grid-cols-[50px_1fr_30px] items-center gap-1.5 text-[10.5px] text-slate-500" data-bar={g}>
      <span>{BAR_LABEL[g]}</span>
      <input type="range" min="0" max="100" step="1" value={v} disabled={!editable} aria-label={`${s.label} share on ${GROUP_LABEL[g]}, percent`}
        onChange={(e) => setCfg(withShare(cfg, ty.key, s.key, g, Number(e.target.value)))}
        style={{ accentColor: '#005B96' }} className="h-1 w-full cursor-pointer disabled:cursor-not-allowed" />
      <span className="text-right font-semibold tabular-nums text-[#005B96]">{v.toFixed(0)}%</span>
    </label>
  );
}

function SourceCard({ ty, s, cfg, setCfg, editable, active, onOpen }:
  { ty: TelType; s: TelSource; cfg: TelConfig; setCfg: (c: TelConfig) => void; editable: boolean; active: boolean; onOpen: () => void }) {
  const counts = scores(ty, s);
  return (
    <div data-tel-connector={s.key} data-connected={s.connected ? '1' : '0'}
      className={`flex min-w-0 flex-col gap-1.5 rounded-lg border px-2 py-1.5 ${s.connected ? `bg-white ${active ? 'border-[#005B96]' : 'border-slate-200 hover:border-slate-300'}` : 'border-slate-200 bg-slate-50'}`}>
      <button type="button" onClick={onOpen} disabled={!s.connected || !counts}
        title={!counts ? `${s.label} puts no data on assets` : s.connected ? `Open ${s.label}` : 'Connect it first to open it'}
        className="flex w-full min-w-0 items-center gap-2 text-left disabled:cursor-default">
        <span className={s.connected ? '' : 'opacity-40 grayscale'}><ConnectorLogo provider={s.key} label={s.label} size={24} /></span>
        <span className={`min-w-0 flex-1 truncate text-[12px] font-semibold ${s.connected ? 'text-slate-900' : 'text-slate-400'}`}>{s.label}</span>
        {s.connected ? <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-emerald-500" title="Connected" aria-label="Connected" /> : null}
      </button>
      {!counts ? <span className="text-[10.5px] text-slate-400">No asset data</span>
        : s.connected ? ty.groups.map((g) => <Bar key={g} ty={ty} s={s} g={g} cfg={cfg} setCfg={setCfg} editable={editable} />)
          : <Link href="/admin/connectors" className="text-[10.5px] font-medium text-[#005B96] hover:underline">Connect</Link>}
    </div>
  );
}

/** CAIVA's own AI governance reading on PCs: its own card, its bars, how many checks are ticked, and a button to the checks. */
function AiCard({ ty, s, cfg, setCfg, editable, onOpen }:
  { ty: TelType; s: TelSource; cfg: TelConfig; setCfg: (c: TelConfig) => void; editable: boolean; onOpen: () => void }) {
  const items = sourceCfg(cfg, ty.key, s.key).items;
  const ticked = s.checks.filter((c) => items[c.key]?.enabled).length;
  return (
    <div data-ai-governance-card="" data-tel-connector={s.key}
      className="mx-4 mt-3 flex flex-wrap items-center gap-x-4 gap-y-2 rounded-lg border border-sky-200 bg-sky-50/60 px-3 py-2">
      <ConnectorLogo provider={s.key} label={s.label} size={24} />
      <div className="min-w-0 flex-1">
        <div className="text-[12.5px] font-semibold text-slate-900">AI governance on PCs</div>
        <div className="text-[11px] text-slate-500">
          {s.label} · {ticked} of {s.checks.length} checks ticked{s.connected ? '' : ' · counts once AI is found on a PC'}
        </div>
      </div>
      {s.connected && scores(ty, s) ? <div className="w-[230px] max-w-full">{ty.groups.map((g) => <Bar key={g} ty={ty} s={s} g={g} cfg={cfg} setCfg={setCfg} editable={editable} />)}</div> : null}
      <button type="button" onClick={onOpen} className="rounded-md border border-slate-300 bg-white px-2.5 py-1 text-[11.5px] font-semibold text-slate-700 hover:bg-slate-50">
        Edit AI checks
      </button>
    </div>
  );
}

/** "Can add up to X%" for one asset kind. */
function MaxSlider({ label, value, disabled, onChange }: { label: string; value: number; disabled: boolean; onChange: (v: number) => void }) {
  return (
    <label className="flex items-center gap-2 text-[12px] text-slate-700">
      <span className="whitespace-nowrap">{label}</span>
      <input type="range" min="0" max="100" step="1" value={value} disabled={disabled} aria-label={`${label}, percent of the gap to 100`}
        onChange={(e) => onChange(Number(e.target.value))} style={{ accentColor: '#005B96' }} className="h-1 w-[110px] cursor-pointer disabled:cursor-not-allowed" />
      <span className="w-[34px] font-semibold tabular-nums text-[#005B96]">{value.toFixed(0)}%</span>
    </label>
  );
}

export default function ConnectorData({ cfg, setCfg, defaults, types, editable }: Props) {
  const reset = () => setCfg({ ...cfg, weight: defaults.weight, external_weight: defaults.external_weight, categories: defaults.categories });
  const fieldsQ = useQuery({ queryKey: ['risk-telemetry.fields'], queryFn: telemetryApi.fields });
  const byProvider = new Map((fieldsQ.data?.providers ?? []).map((p) => [p.provider, p]));
  const [sel, setSel] = useState<{ ck: string; src: string } | null>(null);
  const selTy = sel ? types.find((t) => t.key === sel.ck) : undefined;
  // a connected connector opens; CAIVA's own AI reading opens even before it reports anything
  const selSrc = sel ? selTy?.sources.find((s) => s.key === sel.src && (s.connected || s.builtin)) : undefined;
  const aiTy = types.find((t) => t.key === AI_TYPE);
  const aiSrc = aiTy?.sources.find((s) => s.key === AI_SRC);
  const openAi = () => setSel({ ck: AI_TYPE, src: AI_SRC });
  // a type with a connected connector starts open; the rest start closed
  const [openTypes, setOpenTypes] = useState<Set<string>>(() => new Set(types.filter((t) => t.sources.some((s) => s.connected)).map((t) => t.key)));
  const toggle = (ck: string) => setOpenTypes((cur) => { const n = new Set(cur); if (n.has(ck)) n.delete(ck); else n.add(ck); return n; });

  // ?addField=<provider>:<key>: open that connector and tick that field, once. ?ai=1: open the AI governance checks.
  const [focus, setFocus] = useState<string | null>(null);
  useEffect(() => {
    const p = new URLSearchParams(window.location.search);
    setFocus(p.get('addField'));
    if (p.get('ai') !== '1') return;
    openAi();
    setTimeout(() => document.querySelector('[data-ai-governance-card]')?.scrollIntoView({ block: 'center', behavior: 'smooth' }), 80);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!focus || !fieldsQ.data) return;
    setFocus(null);
    const cut = focus.indexOf(':');
    const p = fieldsQ.data.providers.find((x) => x.provider === focus.slice(0, cut));
    if (!p || !types.some((t) => t.key === p.category && t.sources.some((s) => s.key === p.provider && s.connected))) return;
    setSel({ ck: p.category, src: p.provider });
    setOpenTypes((cur) => new Set(cur).add(p.category));
    const f = p.fields.find((x) => x.key === focus.slice(cut + 1));
    if (!f) return;
    if (editable && !sourceCfg(cfg, p.category, p.provider).items[f.factor]?.enabled) setCfg(withTicks(cfg, p.category, p.provider, [f], true));
    setTimeout(() => document.querySelector(`[data-tel-field="${CSS.escape(f.factor)}"]`)?.scrollIntoView({ block: 'center', behavior: 'smooth' }), 80);
  }, [focus, fieldsQ.data, cfg, setCfg, editable, types]);

  const totals = (['internal', 'external'] as const).map((g) => groupConnected(types, g)
    ? <MiniTotal key={g} label={`${BAR_LABEL[g]} bars`} total={groupTotal(cfg, types, g)} zeroOk />
    : <span key={g} className="text-[11px] text-slate-400">{BAR_LABEL[g]}: nothing connected</span>);

  return (
    <Box title="Connector data" sub="What your connected tools find on an asset can raise its score" data-risk-connector-data=""
      right={editable ? <button type="button" onClick={reset} title="Puts the bars, ticked fields and 'can add up to' % back to CAIVA's defaults. Nothing changes until you press Save."
        className="rounded-md border border-slate-300 bg-white px-2 py-0.5 text-[11.5px] font-medium text-slate-700 hover:bg-slate-50">Reset to defaults</button> : undefined}>
      <div className="flex flex-wrap items-center gap-x-6 gap-y-2 border-b border-slate-200 px-4 py-2.5">
        <label className="flex items-center gap-2 text-[12.5px] font-semibold text-slate-800">
          <input type="checkbox" checked={cfg.enabled} disabled={!editable} onChange={(e) => setCfg({ ...cfg, enabled: e.target.checked })} />
          Count connector data
        </label>
        <MaxSlider label="Internal assets: can add up to" value={cfg.weight} disabled={!editable || !cfg.enabled} onChange={(v) => setCfg({ ...cfg, weight: v })} />
        <MaxSlider label="Websites: can add up to" value={cfg.external_weight} disabled={!editable || !cfg.enabled} onChange={(v) => setCfg({ ...cfg, external_weight: v })} />
        <span className="ml-auto flex flex-wrap items-center gap-2" data-tel-totals="">{totals}</span>
      </div>

      {aiTy && aiSrc ? <AiCard ty={aiTy} s={aiSrc} cfg={cfg} setCfg={setCfg} editable={editable} onOpen={openAi} /> : null}

      <div className="py-1">
        {types.map((ty) => {
          // CAIVA's own AI reading has its own card above
          const sources = ty.sources.filter((s) => !(ty.key === AI_TYPE && s.key === AI_SRC));
          if (!sources.length) return null;
          const Icon = ICON[ty.key] ?? Plug;
          const isOpen = openTypes.has(ty.key);
          const connected = sources.filter((s) => s.connected).length;
          return (
            <section key={ty.key} data-tel-type={ty.key} className="px-4 py-1.5">
              <button type="button" onClick={() => toggle(ty.key)} aria-expanded={isOpen} className="flex w-full items-center gap-1.5 text-left">
                {isOpen ? <ChevronDown className="h-3.5 w-3.5 text-slate-400" aria-hidden /> : <ChevronRight className="h-3.5 w-3.5 text-slate-400" aria-hidden />}
                <Icon className="h-3.5 w-3.5 text-slate-500" aria-hidden />
                <h3 className="text-[12px] font-semibold text-slate-700">{ty.label}</h3>
                <span className={`text-[11px] ${connected ? 'text-emerald-700' : 'text-slate-400'}`}>{connected} of {sources.length} connected</span>
                {ty.scores === false || !ty.groups.length ? <span className="ml-auto text-[10.5px] text-slate-400">No asset data</span> : null}
              </button>
              {isOpen ? (
                <div className="mt-1.5 grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 2xl:grid-cols-6">
                  {sources.map((s) => (
                    <SourceCard key={s.key} ty={ty} s={s} cfg={cfg} setCfg={setCfg} editable={editable}
                      active={sel?.ck === ty.key && sel.src === s.key} onOpen={() => setSel({ ck: ty.key, src: s.key })} />
                  ))}
                </div>
              ) : null}
            </section>
          );
        })}
      </div>
      {/* a connected connector's checks and fields open in a popup, so the page stays a short list of cards */}
      <AnimatedModal isOpen={!!selSrc} onClose={() => setSel(null)} size="3xl" title={selSrc?.label}
        subtitle={selTy ? `${selTy.label} · counts on ${selTy.groups.map((g) => GROUP_LABEL[g]).join(' and ') || 'no assets'}` : undefined}
        footer={
          <div className="flex items-center justify-between gap-3">
            <span className="text-[11.5px] text-slate-500">Changes here count once you press <b>Save</b> at the top of the page.</span>
            <button type="button" onClick={() => setSel(null)} className="rounded-md px-3 py-1.5 text-[12.5px] font-semibold text-white" style={{ background: '#005B96' }}>Done</button>
          </div>
        }>
        {selTy && selSrc ? (
          <ConnectorDetail ty={selTy} s={selSrc} cfg={cfg} setCfg={setCfg} editable={editable}
            fields={fieldsQ.data ? byProvider.get(selSrc.key) ?? null : undefined} />
        ) : null}
      </AnimatedModal>
      {fieldsQ.isError ? <p className="px-4 py-2 text-[10.5px] text-rose-700">Connector fields did not load: only the built-in checks can be edited.</p> : null}
    </Box>
  );
}
