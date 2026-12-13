'use client';

/**
 * "Connector data": telemetry on/off and its overall strength, then the connectors this tenant added grouped by
 * category (left) and the selected connector's fields (right). ?addField=<provider>:<key> selects that connector
 * and ticks that field (the "Use in Risk Posture" link on an asset's connector tab).
 */
import { useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Search } from 'lucide-react';
import { telemetryApi, type TelCatalog, type TelConfig, type TelFieldProvider } from '@/lib/interactive/telemetry';
import { Box } from '../../ai-guardrails/_box';
import ConnectorDetail from './ConnectorDetail';
import { clamp, connectorWeight, DEFAULT_FIELD_WEIGHT, num, withTicks } from './edit';

type Props = { cfg: TelConfig; setCfg: (c: TelConfig) => void; defaults: TelConfig; catalog: TelCatalog; editable: boolean };

export default function ConnectorData({ cfg, setCfg, defaults, catalog, editable }: Props) {
  const fieldsQ = useQuery({ queryKey: ['risk-telemetry.fields'], queryFn: telemetryApi.fields });
  const providers = fieldsQ.data?.providers ?? [];
  const [sel, setSel] = useState<string | null>(null);
  const [query, setQuery] = useState('');

  // ?addField=<provider>:<key>: select that connector and tick that field, once
  const [focus, setFocus] = useState<string | null>(null);
  useEffect(() => { setFocus(new URLSearchParams(window.location.search).get('addField')); }, []);
  useEffect(() => {
    if (!focus || !fieldsQ.data) return;
    setFocus(null);
    const cut = focus.indexOf(':');
    const p = fieldsQ.data.providers.find((x) => x.provider === focus.slice(0, cut));
    if (!p) return;
    setSel(p.provider);
    const f = p.fields.find((x) => x.key === focus.slice(cut + 1));
    if (!f || !cfg.categories[p.category]) return;
    if (editable) setCfg(withTicks(cfg, p.category, [f], true));
    setTimeout(() => document.querySelector(`[data-tel-field="${CSS.escape(f.factor)}"]`)?.scrollIntoView({ block: 'center', behavior: 'smooth' }), 80);
  }, [focus, fieldsQ.data, cfg, setCfg, editable]);

  const builtinKeys = new Set(providers.flatMap((p) => p.fields.filter((f) => f.builtin_rule).map((f) => f.factor)));
  const q = query.trim().toLowerCase();
  const groups = Object.entries(catalog).filter(([ck]) => cfg.categories[ck]).map(([ck, c]) => ({
    ck, label: c.label,
    generic: Object.entries(c.factors).filter(([fk]) => !builtinKeys.has(fk)),
    conns: providers.filter((p) => p.category === ck && (!q || p.label.toLowerCase().includes(q) || c.label.toLowerCase().includes(q))),
  })).filter((g) => !q || g.conns.length);
  const selected: TelFieldProvider | undefined = providers.find((p) => p.provider === sel) ?? groups.flatMap((g) => g.conns)[0];
  const catLabel = (p: TelFieldProvider) => catalog[p.category]?.label ?? p.category_label ?? p.category;

  const setCat = (ck: string, patch: Partial<TelConfig['categories'][string]>) => setCfg({ ...cfg, categories: { ...cfg.categories, [ck]: { ...cfg.categories[ck], ...patch } } });
  const setFac = (ck: string, fk: string, patch: Partial<{ enabled: boolean; weight: number }>) => {
    const cur = cfg.categories[ck].factors[fk] ?? { enabled: false, weight: DEFAULT_FIELD_WEIGHT };   // a factor the saved config predates
    setCat(ck, { factors: { ...cfg.categories[ck].factors, [fk]: { ...cur, ...patch } } });
  };

  return (
    <Box title="Connector data" sub="What the connectors you added say about each asset can raise its score" data-risk-connector-data=""
      right={editable ? <button type="button" onClick={() => setCfg(defaults)} className="rounded-md border border-slate-300 bg-white px-2.5 py-1 text-[11.5px] font-medium text-slate-700 hover:bg-slate-50">Reset to defaults</button> : undefined}>
      <div className="border-b border-slate-200 px-4 py-3">
        <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
          <label className="flex items-center gap-2 text-[12.5px] font-semibold text-slate-800">
            <input type="checkbox" checked={cfg.enabled} disabled={!editable} onChange={(e) => setCfg({ ...cfg, enabled: e.target.checked })} aria-label="Count connector data in the score" />
            Count connector data in the score
          </label>
          <div className="min-w-[260px] flex-1">
            <div className="mb-1 flex justify-between text-xs font-medium text-slate-700">
              <span>Overall strength <span className="font-normal text-slate-400">· the most it can add: this % of an asset&apos;s headroom to 100. It never lowers a score.</span></span>
              <span className="font-semibold text-[#005B96]">{cfg.weight.toFixed(0)}%</span>
            </div>
            <input type="range" min="0" max="100" step="1" value={cfg.weight} disabled={!editable || !cfg.enabled} aria-label="Overall strength of connector data, percent of headroom"
              onChange={(e) => setCfg({ ...cfg, weight: Number(e.target.value) })} style={{ accentColor: '#005B96', width: '100%' }} className="cursor-pointer disabled:cursor-not-allowed" />
          </div>
        </div>
        <p className="mt-1.5 text-[10.5px] leading-[1.45] text-slate-500">Weights are independent strengths (0–100), not shares of a total: raising one never lowers another source&apos;s effect, and it only moves assets that source measures.</p>
      </div>

      <div className="grid min-h-[360px] md:grid-cols-[minmax(260px,340px)_1fr]">
        <div className="flex min-w-0 flex-col border-b border-slate-200 md:border-b-0 md:border-r">
          <label className="relative m-3 mb-2 block">
            <Search size={13} className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2 text-slate-400" aria-hidden />
            <input type="search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search connectors" aria-label="Search connectors"
              className="w-full rounded-md border border-slate-300 py-1 pl-7 pr-2 text-[12px]" />
          </label>
          <div className="flex gap-1.5 px-3 pb-1 text-[10px] text-slate-400" aria-hidden><span className="flex-1">Type · connector weight</span><span className="w-[58px] text-right">Weight</span><span className="w-[58px] text-right">Fresh days</span></div>
          <div className="max-h-[560px] flex-1 overflow-y-auto pb-2">
            {groups.map(({ ck, label, generic, conns }) => {
              const cc = cfg.categories[ck];
              return (
                <div key={ck} data-tel-cat={ck} className="border-t border-slate-100 px-3 py-2">
                  <div className="flex items-center gap-1.5">
                    <input type="checkbox" checked={cc.enabled} disabled={!editable} onChange={(e) => setCat(ck, { enabled: e.target.checked })} aria-label={`${label} on`} />
                    <span className="min-w-0 flex-1 truncate text-[12px] font-semibold text-slate-800" title={label}>{label}</span>
                    <input type="number" min={0} max={100} value={cc.weight} disabled={!editable || !cc.enabled} onChange={(e) => setCat(ck, { weight: clamp(e.target.value, 0, 100) })}
                      className={num} aria-label={`${label} type weight`} title="Type weight" />
                    <input type="number" min={1} max={365} value={cc.fresh_days} disabled={!editable || !cc.enabled} onChange={(e) => setCat(ck, { fresh_days: clamp(e.target.value, 1, 365) })}
                      className={num} aria-label={`${label} freshness window in days`} title="Fresh (days)" />
                  </div>
                  {ck === 'easm_source' ? <p className="ml-5 text-[10px] text-amber-700">External assets already score TLS and transport: switching this on counts them twice.</p> : null}
                  {generic.map(([fk, f]) => {
                    const fc = cc.factors[fk] ?? { enabled: false, weight: DEFAULT_FIELD_WEIGHT };
                    return (
                      <div key={fk} data-tel-factor-cfg={`${ck}.${fk}`} className="ml-5 mt-1 flex items-center gap-1.5 text-[11.5px]" title={f.points}>
                        <input type="checkbox" checked={fc.enabled} disabled={!editable || !cc.enabled} onChange={(e) => setFac(ck, fk, { enabled: e.target.checked })} aria-label={`${f.label} on`} />
                        <span className="min-w-0 flex-1 truncate text-slate-700">{f.label}</span>
                        <input type="number" min={0} max={100} value={fc.weight} disabled={!editable || !cc.enabled || !fc.enabled} onChange={(e) => setFac(ck, fk, { weight: clamp(e.target.value, 0, 100) })}
                          className={num} aria-label={`${f.label} weight`} />
                      </div>
                    );
                  })}
                  {conns.map((p) => {
                    const active = selected?.provider === p.provider;
                    return (
                      <button key={p.provider} type="button" onClick={() => setSel(p.provider)} aria-pressed={active} data-tel-connector={p.provider}
                        className={`ml-5 mt-1 flex w-[calc(100%-1.25rem)] items-center gap-2 rounded px-2 py-1 text-left text-[11.5px] ${active ? 'bg-[#EFF5FA] font-semibold text-[#005B96]' : 'text-slate-700 hover:bg-slate-50'}`}>
                        <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${p.connected ? 'bg-emerald-600' : 'bg-slate-300'}`} title={p.connected ? 'Connected' : 'Not connected'} aria-hidden />
                        <span className="min-w-0 flex-1 truncate">{p.label}</span>
                        <span className="tabular-nums text-slate-500">{connectorWeight(cfg, ck, p.provider)}%</span>
                      </button>
                    );
                  })}
                  {!conns.length && !generic.length ? <p className="ml-5 mt-1 text-[10.5px] text-slate-400">No connector added</p> : null}
                </div>
              );
            })}
            {!groups.length ? <p className="px-3 py-4 text-center text-[11.5px] text-slate-400">No connector matches &ldquo;{query}&rdquo;.</p> : null}
            {fieldsQ.isError ? <p className="px-3 text-[10.5px] text-rose-700">Connectors did not load: only the built-in factors are listed.</p> : null}
          </div>
        </div>
        <div className="min-w-0">
          {selected ? <ConnectorDetail p={selected} categoryLabel={catLabel(selected)} cfg={cfg} setCfg={setCfg} editable={editable} />
            : <p className="p-6 text-center text-[12px] text-slate-400">{fieldsQ.isLoading ? 'Loading connectors…' : 'No connector added yet. Add one on the Connectors page.'}</p>}
        </div>
      </div>
    </Box>
  );
}
