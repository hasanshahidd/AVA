'use client';

/**
 * "Connector data": whether it counts and the most it can add, then one section per connector type the tenant added
 * a connector of (or whose built-in CAIVA source has data), laid out like the Connectors page: a box per connector.
 * Clicking a box opens its panel (ConnectorDetail). Every level is a share of 100%: the types here, and inside each
 * connector its ticked checks and fields. ?addField=<provider>:<key> opens that connector and ticks that field
 * (the "Use in Risk Posture" link on an asset's connector tab).
 */
import { useEffect, useState } from 'react';
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { Activity, Bot, Boxes, Cpu, Fingerprint, Globe, MessageSquare, Plug, ShieldAlert, ShieldCheck, Ticket, Users } from 'lucide-react';
import { ConnectorLogo } from '@/components/integrations/ConnectorLogo';
import { telemetryApi, type TelConfig, type TelSource, type TelType } from '@/lib/interactive/telemetry';
import { Box } from '../../ai-guardrails/_box';
import ConnectorDetail from './ConnectorDetail';
import { Total } from './MainScore';
import { clamp, isHundred, num, sourceCfg, sourceTotal, typeTotal, withTicks, withType } from './edit';

type Props = { cfg: TelConfig; setCfg: (c: TelConfig) => void; defaults: TelConfig; types: TelType[]; editable: boolean };

const ICON: Record<string, typeof Cpu> = {
  edr: Cpu, siem: Activity, identity: Fingerprint, pentest: ShieldAlert, cmdb: Boxes, ai: Bot, endpoint: ShieldCheck,
  easm_source: Globe, collab: MessageSquare, ticketing: Ticket, directory: Users,
};

function SourceBox({ ty, s, cfg, active, onOpen }: { ty: TelType; s: TelSource; cfg: TelConfig; active: boolean; onOpen: () => void }) {
  const Icon = ICON[ty.key] ?? Plug;
  const items = Object.values(sourceCfg(cfg, ty.key, s.key).items);
  const counted = items.filter((e) => e.enabled && e.share > 0).length;
  const total = sourceTotal(cfg, ty.key, s.key);
  return (
    <button type="button" onClick={onOpen} aria-expanded={active} data-tel-connector={s.key}
      className={`group flex h-full flex-col rounded-xl border bg-white p-4 text-left transition-all hover:border-[var(--color-base)] hover:shadow-sm ${active ? 'border-[var(--color-base)] shadow-sm' : 'border-slate-200'}`}>
      <div className="flex w-full items-start gap-3">
        {s.builtin ? (
          <span className="grid h-[52px] w-[52px] shrink-0 place-items-center rounded-lg border border-slate-200 bg-white text-[#005B96]" aria-hidden><Icon size={22} /></span>
        ) : <ConnectorLogo provider={s.key} label={s.label} size={52} />}
        <div className="min-w-0 flex-1">
          <div className="flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-0.5">
            <h4 className="min-w-0 break-words text-sm font-semibold leading-5 text-slate-900">{s.label}</h4>
            {s.builtin ? <span className="shrink-0 rounded px-1.5 py-0.5 text-[10px] font-medium bg-[var(--color-base-soft)] text-[var(--color-base)]">Built-in</span>
              : s.connected ? <span className="shrink-0 rounded-full bg-emerald-50 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-700">Connected</span>
                : <span className="shrink-0 rounded-full bg-amber-50 px-1.5 py-0.5 text-[10px] font-semibold text-amber-700">Not connected</span>}
          </div>
          <p className="mt-1 text-xs leading-[18px] text-slate-500">
            {counted} counted · <span className={total === 0 || isHundred(total) ? '' : 'font-semibold text-rose-700'}>{total === 0 ? 'nothing counted' : `total ${total}%`}</span>
          </p>
        </div>
      </div>
    </button>
  );
}

export default function ConnectorData({ cfg, setCfg, defaults, types, editable }: Props) {
  const fieldsQ = useQuery({ queryKey: ['risk-telemetry.fields'], queryFn: telemetryApi.fields });
  const byProvider = new Map((fieldsQ.data?.providers ?? []).map((p) => [p.provider, p]));
  const [sel, setSel] = useState<{ ck: string; src: string } | null>(null);

  // ?addField=<provider>:<key>: open that connector and tick that field, once
  const [focus, setFocus] = useState<string | null>(null);
  useEffect(() => { setFocus(new URLSearchParams(window.location.search).get('addField')); }, []);
  useEffect(() => {
    if (!focus || !fieldsQ.data) return;
    setFocus(null);
    const cut = focus.indexOf(':');
    const p = fieldsQ.data.providers.find((x) => x.provider === focus.slice(0, cut));
    if (!p || !types.some((t) => t.key === p.category)) return;
    setSel({ ck: p.category, src: p.provider });
    const f = p.fields.find((x) => x.key === focus.slice(cut + 1));
    if (!f) return;
    if (editable && !sourceCfg(cfg, p.category, p.provider).items[f.factor]?.enabled) setCfg(withTicks(cfg, p.category, p.provider, [f], true));
    setTimeout(() => document.querySelector(`[data-tel-field="${CSS.escape(f.factor)}"]`)?.scrollIntoView({ block: 'center', behavior: 'smooth' }), 80);
  }, [focus, fieldsQ.data, cfg, setCfg, editable, types]);

  const total = typeTotal(cfg, types);
  return (
    <Box title="Connector data" sub="What the connectors you added, and CAIVA's own readings, say about each asset can raise its score" data-risk-connector-data=""
      right={editable ? <button type="button" onClick={() => setCfg(defaults)} className="rounded-md border border-slate-300 bg-white px-2.5 py-1 text-[11.5px] font-medium text-slate-700 hover:bg-slate-50">Reset to defaults</button> : undefined}>
      <div className="border-b border-slate-200 px-4 py-3">
        <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
          <label className="flex items-center gap-2 text-[12.5px] font-semibold text-slate-800">
            <input type="checkbox" checked={cfg.enabled} disabled={!editable} onChange={(e) => setCfg({ ...cfg, enabled: e.target.checked })} aria-label="Count connector data in the score" />
            Count connector data in the score
          </label>
          <div className="min-w-[260px] flex-1">
            <div className="mb-1 flex justify-between text-xs font-medium text-slate-700">
              <span>Connector data can add up to <span className="font-normal text-slate-400">· this % of the gap between the main score and 100, when an asset&apos;s connector score is 100. It never lowers a score.</span></span>
              <span className="font-semibold text-[#005B96]">{cfg.weight.toFixed(0)}%</span>
            </div>
            <input type="range" min="0" max="100" step="1" value={cfg.weight} disabled={!editable || !cfg.enabled} aria-label="Connector data can add up to this percent of the gap to 100"
              onChange={(e) => setCfg({ ...cfg, weight: Number(e.target.value) })} style={{ accentColor: '#005B96', width: '100%' }} className="cursor-pointer disabled:cursor-not-allowed" />
          </div>
        </div>
        <p className="mt-1.5 text-[10.5px] leading-[1.45] text-slate-500">
          Shares, like the main score: the types below add up to 100%, and inside each connector its ticked checks and fields add up to 100%.
          An asset&apos;s connector score uses only the types that have data on it (their shares rescaled to 100%), and in each type the connector that scores it highest.
        </p>
        {types.length ? (
          <div className="max-w-[420px]">
            <Total label="Connector types total" total={total} />
            {!isHundred(total) ? <p className="mt-1 text-[11px] text-rose-700">Rebalance the type shares below to 100% (a newly added connector type starts at its default share).</p> : null}
          </div>
        ) : null}
      </div>

      {!types.length ? (
        <p className="p-6 text-center text-[12px] text-slate-500">
          No connector added yet, and no built-in CAIVA reading has data. <Link href="/admin/connectors" className="font-semibold text-[#005B96] hover:underline">Add one on the Connectors page</Link>.
        </p>
      ) : types.map((ty) => {
        const Icon = ICON[ty.key] ?? Plug;
        const cc = cfg.categories[ty.key];
        const open = sel?.ck === ty.key ? ty.sources.find((s) => s.key === sel.src) : undefined;
        return (
          <section key={ty.key} data-tel-type={ty.key} className="space-y-1.5 border-b border-slate-100 px-4 py-3">
            <div className="flex flex-wrap items-center gap-2">
              <Icon className="h-4 w-4 text-slate-500" aria-hidden />
              <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-700">{ty.label}</h3>
              <span className="text-xs text-slate-400">— {ty.sources.length} {ty.sources.length === 1 ? 'source' : 'sources'}; the highest-scoring one counts on each asset</span>
              <span className="ml-auto flex flex-wrap items-center gap-3 text-[11.5px] text-slate-600">
                <label className="flex items-center gap-1">Share
                  <input type="number" min={0} max={100} value={cc?.share ?? 0} disabled={!editable || !cc} className={num} aria-label={`${ty.label} share, percent`}
                    onChange={(e) => setCfg(withType(cfg, ty.key, { share: clamp(e.target.value, 0, 100) }))} />%</label>
                <label className="flex items-center gap-1">Fresh for
                  <input type="number" min={1} max={365} value={cc?.fresh_days ?? ty.fresh_days} disabled={!editable || !cc} className={num} aria-label={`${ty.label} freshness window in days`}
                    onChange={(e) => setCfg(withType(cfg, ty.key, { fresh_days: clamp(e.target.value, 1, 365) }))} />days</label>
              </span>
            </div>
            {ty.note ? <p className="text-[10.5px] text-amber-700">{ty.note}</p> : null}
            <div className="grid grid-cols-1 items-stretch gap-3 sm:grid-cols-2 xl:grid-cols-3">
              {ty.sources.map((s) => (
                <SourceBox key={s.key} ty={ty} s={s} cfg={cfg} active={open?.key === s.key}
                  onOpen={() => setSel(open?.key === s.key ? null : { ck: ty.key, src: s.key })} />
              ))}
            </div>
            {open ? (
              <ConnectorDetail ty={ty} s={open} cfg={cfg} setCfg={setCfg} editable={editable}
                fields={open.builtin ? null : fieldsQ.data ? byProvider.get(open.key) ?? null : undefined} />
            ) : null}
          </section>
        );
      })}
      {fieldsQ.isError ? <p className="px-4 py-2 text-[10.5px] text-rose-700">Connector fields did not load: only the built-in checks can be edited.</p> : null}
    </Box>
  );
}
