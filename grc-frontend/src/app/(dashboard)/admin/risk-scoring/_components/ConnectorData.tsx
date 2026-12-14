'use client';

/**
 * "Connector data": whether it counts and the most it can add, then every connector, grouped by type, two or more
 * per row. Each has its own bar (its share); only connected ones can be set or opened. The connected bars add up to
 * 100% per group: internal assets (every type but EASM) and external assets (EASM). Opening a connector shows its
 * checks and fields (ConnectorDetail), whose shares add up to 100% inside it.
 * ?addField=<provider>:<key> opens that connector and ticks that field (the "Use in Risk Posture" link on an asset).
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
import { Total } from './MainScore';
import { GROUP_LABEL, groupConnected, groupTotal, sourceCfg, withShare, withTicks } from './edit';

type Props = { cfg: TelConfig; setCfg: (c: TelConfig) => void; defaults: TelConfig; types: TelType[]; editable: boolean; group: TelGroup };

const ICON: Record<string, typeof Cpu> = {
  edr: Cpu, siem: Activity, identity: Fingerprint, pentest: ShieldAlert, cmdb: Boxes,
  easm_source: Globe, collab: MessageSquare, ticketing: Ticket, directory: Users, transcribe: Mic, ai_usage: Bot,
};

function SourceBox({ ty, s, cfg, setCfg, editable, active, onOpen }:
  { ty: TelType; s: TelSource; cfg: TelConfig; setCfg: (c: TelConfig) => void; editable: boolean; active: boolean; onOpen: () => void }) {
  const share = s.connected && s.scores !== false ? sourceCfg(cfg, ty.key, s.key).share : 0;
  return (
    <div data-tel-connector={s.key} data-connected={s.connected ? '1' : '0'}
      className={`flex flex-col gap-2 rounded-xl border p-3 ${s.connected ? `bg-white ${active ? 'border-[var(--color-base)] shadow-sm' : 'border-slate-200'}` : 'border-slate-200 bg-slate-50'}`}>
      <button type="button" onClick={onOpen} disabled={!s.connected || s.scores === false} aria-expanded={s.connected ? active : undefined}
        title={s.scores === false ? `${s.label} puts no data on assets` : s.connected ? `Open ${s.label}` : 'Connect this connector first to open it'}
        className="flex w-full items-center gap-3 text-left disabled:cursor-not-allowed">
        <span className={s.connected ? '' : 'opacity-40 grayscale'}><ConnectorLogo provider={s.key} label={s.label} size={36} /></span>
        <span className="min-w-0 flex-1">
          <span className={`block break-words text-[13px] font-semibold leading-5 ${s.connected ? 'text-slate-900' : 'text-slate-400'}`}>{s.label}</span>
          {s.connected ? <span className="flex flex-wrap items-center gap-1.5">
              <span className="rounded-full bg-emerald-50 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-700">Connected</span>
              {s.scores === false ? null : <GroupChip group={ty.group} />}
            </span>
            : <span className="text-[10.5px] text-slate-400">{s.added ? 'Added, not connected' : 'Not connected'}</span>}
        </span>
      </button>
      {s.scores === false ? (
        <p className="m-0 text-[10.5px] text-slate-500">Puts no data on assets, so it can&apos;t change a score.</p>
      ) : s.connected ? null : s.builtin ? (
        <p className="m-0 text-[10.5px] text-slate-500">CAIVA&apos;s own reading: it counts once AI governance finds AI on a PC.</p>
      ) : (
        <Link href="/admin/connectors" className="text-[10.5px] font-medium text-[#005B96] hover:underline">Connect it first to use it: open Connectors →</Link>
      )}
      {s.scores === false ? null : <div className="flex items-center gap-2">
        <input type="range" min="0" max="100" step="1" value={share} disabled={!editable || !s.connected} aria-label={`${s.label} share, percent`}
          onChange={(e) => setCfg(withShare(cfg, ty.key, s.key, Number(e.target.value)))}
          style={{ accentColor: s.connected ? '#005B96' : '#cbd5e1', width: '100%' }} className="cursor-pointer disabled:cursor-not-allowed" />
        <span className={`w-[38px] shrink-0 text-right text-[12px] font-semibold tabular-nums ${s.connected ? 'text-[#005B96]' : 'text-slate-300'}`}>{share.toFixed(0)}%</span>
      </div>}
    </div>
  );
}

/** Which assets a connector's fields count on. */
function GroupChip({ group }: { group: TelType['group'] }) {
  return (
    <span className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${group === 'external' ? 'bg-violet-50 text-violet-700' : 'bg-sky-50 text-sky-700'}`}>
      Counts on {GROUP_LABEL[group]}
    </span>
  );
}

/** The whole formula, from a connector's fields to the asset's final score, with a worked example at the current %. */
function HowItCounts({ x, group }: { x: number; group: TelGroup }) {
  const step = 'rounded-lg border border-slate-200 bg-slate-50 p-2.5';
  const ex = Math.round((50 + 50 * 0.4 * (x / 100)) * 10) / 10;
  return (
    <div data-tel-formula="" className="space-y-1.5">
      <div className="text-[11px] font-semibold uppercase tracking-wide text-slate-600">How the final score is made</div>
      <div className="grid gap-2 text-[11.5px] leading-[1.45] text-slate-700 md:grid-cols-3">
        <div className={step}><b>1. Connector score (0–100)</b><br />A connector&apos;s ticked fields add up to 100%. On each asset it reports, they give it a score.</div>
        <div className={step}><b>2. Asset&apos;s connector score (0–100)</b><br />The connectors below that report that {group === 'external' ? 'website' : 'asset'}, weighted by their bars. {group === 'external' ? 'Only EASM connectors count on websites.' : 'EASM connectors never count here: they have their own tab.'}</div>
        <div className={step}><b>3. Final score</b><br />Main score + (100 − main score) × connector score × <b>{x.toFixed(0)}%</b>. It never lowers a score.</div>
      </div>
      <p className="text-[11px] text-slate-500">Example: main score 50, connector score 40 → 50 + 50 × 40% × {x.toFixed(0)}% = <b>{ex}</b>. Every asset&apos;s final score is in the table at the bottom.</p>
    </div>
  );
}

export default function ConnectorData({ cfg, setCfg, defaults, types: allTypes, editable, group }: Props) {
  // this tab's connector types: EASM on the websites tab, everything else (also the ones that never score) on internal
  const types = allTypes.filter((t) => t.group === group);
  const xKey = group === 'external' ? 'external_weight' : 'weight';
  const x = cfg[xKey];
  // reset only this tab: its connectors and its %
  const reset = () => setCfg({ ...cfg, [xKey]: defaults[xKey],
    categories: { ...cfg.categories, ...Object.fromEntries(types.filter((t) => defaults.categories[t.key]).map((t) => [t.key, defaults.categories[t.key]])) } });
  const fieldsQ = useQuery({ queryKey: ['risk-telemetry.fields'], queryFn: telemetryApi.fields });
  const byProvider = new Map((fieldsQ.data?.providers ?? []).map((p) => [p.provider, p]));
  const [sel, setSel] = useState<{ ck: string; src: string } | null>(null);
  const selTy = sel ? types.find((t) => t.key === sel.ck) : undefined;
  const selSrc = sel ? selTy?.sources.find((s) => s.key === sel.src && s.connected) : undefined;
  // a type with a connected connector starts open; the rest start closed
  const [openTypes, setOpenTypes] = useState<Set<string>>(() => new Set(types.filter((t) => t.sources.some((s) => s.connected)).map((t) => t.key)));
  const toggle = (ck: string) => setOpenTypes((cur) => { const n = new Set(cur); if (n.has(ck)) n.delete(ck); else n.add(ck); return n; });

  // ?addField=<provider>:<key>: open that connector and tick that field, once
  const [focus, setFocus] = useState<string | null>(null);
  useEffect(() => { setFocus(new URLSearchParams(window.location.search).get('addField')); }, []);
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

  return (
    <Box title="Connector data" sub={`What connected connectors find on ${group === 'external' ? 'a website' : 'an internal asset'} raises its score`} data-risk-connector-data=""
      right={editable ? <button type="button" onClick={reset} title="Puts this tab's connector bars, ticked fields and 'can add up to' % back to CAIVA's defaults. Nothing changes until you press Save."
        className="rounded-md border border-slate-300 bg-white px-2.5 py-1 text-[11.5px] font-medium text-slate-700 hover:bg-slate-50">Reset connector settings</button> : undefined}>
      <div className="space-y-3 border-b border-slate-200 px-4 py-3">
        <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
          <label className="flex items-center gap-2 text-[12.5px] font-semibold text-slate-800">
            <input type="checkbox" checked={cfg.enabled} disabled={!editable} onChange={(e) => setCfg({ ...cfg, enabled: e.target.checked })} aria-label="Count connector data in the score" />
            Count connector data <span className="font-normal text-slate-500">(both tabs)</span>
          </label>
          <div className="min-w-[260px] flex-1">
            <div className="mb-1 flex justify-between text-xs font-medium text-slate-700">
              <span>Can add up to (of the gap to 100)</span>
              <span className="font-semibold text-[#005B96]">{x.toFixed(0)}%</span>
            </div>
            <input type="range" min="0" max="100" step="1" value={x} disabled={!editable || !cfg.enabled} aria-label={`Connector data can add up to this percent of the gap to 100 on ${GROUP_LABEL[group]}`}
              onChange={(e) => setCfg({ ...cfg, [xKey]: Number(e.target.value) })} style={{ accentColor: '#005B96', width: '100%' }} className="cursor-pointer disabled:cursor-not-allowed" />
          </div>
        </div>
        <HowItCounts x={x} group={group} />
        {groupConnected(types, group)
          ? <Total label={`Connected connectors for ${GROUP_LABEL[group]}`} total={groupTotal(cfg, types, group)} zeroOk />
          : <p className="mt-2 rounded border border-slate-200 bg-slate-50 p-2.5 text-xs text-slate-500">No connector connected for {GROUP_LABEL[group]} yet.</p>}
      </div>

      {types.map((ty) => {
        const Icon = ICON[ty.key] ?? Plug;
        const isOpen = openTypes.has(ty.key);
        const connected = ty.sources.filter((s) => s.connected).length;
        const open = sel?.ck === ty.key ? ty.sources.find((s) => s.key === sel.src && s.connected) : undefined;
        return (
          <section key={ty.key} data-tel-type={ty.key} className="border-b border-slate-100 px-4 py-2.5">
            <button type="button" onClick={() => toggle(ty.key)} aria-expanded={isOpen} className="flex w-full items-center gap-2 text-left">
              {isOpen ? <ChevronDown className="h-4 w-4 text-slate-400" aria-hidden /> : <ChevronRight className="h-4 w-4 text-slate-400" aria-hidden />}
              <Icon className="h-4 w-4 text-slate-500" aria-hidden />
              <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-700">{ty.label}</h3>
              <span className={`text-[11px] ${connected ? 'font-semibold text-emerald-700' : 'text-slate-400'}`}>{connected} of {ty.sources.length} connected</span>
              <span className="ml-auto">{ty.scores === false
                ? <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-semibold text-slate-500">Not scored</span>
                : <GroupChip group={ty.group} />}</span>
            </button>
            {isOpen ? (
              <div className="mt-2 grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3">
                {ty.sources.map((s) => (
                  <SourceBox key={s.key} ty={ty} s={s} cfg={cfg} setCfg={setCfg} editable={editable} active={open?.key === s.key}
                    onOpen={() => setSel({ ck: ty.key, src: s.key })} />
                ))}
              </div>
            ) : null}
          </section>
        );
      })}
      {/* a connected connector's checks and fields open in a popup, so the page stays a clean list of bars */}
      <AnimatedModal isOpen={!!selSrc} onClose={() => setSel(null)} size="3xl" title={selSrc?.label}
        subtitle={selTy ? `${selTy.label} · counts on ${GROUP_LABEL[selTy.group]}` : undefined}
        footer={
          <div className="flex items-center justify-between gap-3">
            <span className="text-[11.5px] text-slate-500">Your changes here count once you press <b>Save</b> at the top of the page.</span>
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
