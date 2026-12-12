'use client';

/**
 * "Connector telemetry" section of the Tune risk weights panel: the dimension's weight, each source
 * category (on/off, weight, freshness window), the factors inside it, and a live preview of real asset
 * scores with the saved vs the edited weights. Saves to PUT /risk-posture/telemetry/config (audited,
 * Administrator only on the server; `canEdit` mirrors the panel's own permission).
 *
 * Inside a category every connector this tenant added lists ALL its template fields with a tick box:
 * a field with a built-in rule is the existing `<provider>__<key>` factor (ticked = enabled), any other
 * field is a `custom_factors` entry with the admin's own rule. ?addField=<provider>:<key> opens that
 * connector and ticks that field (the "Use in Risk Posture" link on an asset's connector tab).
 */
import { useEffect, useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { useToast } from '@/components/ui/ToastProvider';
import { bustTelemetry, groupByConnector, telemetryApi, type TelConfig, type TelField, type TelRule } from '@/lib/interactive/telemetry';

const num = 'w-[58px] rounded border border-slate-300 px-1.5 py-0.5 text-right text-[11.5px] tabular-nums disabled:bg-slate-50 disabled:text-slate-400';
const clamp = (v: string, lo: number, hi: number) => Math.min(hi, Math.max(lo, Math.round(Number(v) || 0)));
const DEFAULT_FIELD_WEIGHT = 20;

/** The config with these fields ticked (or unticked) in one category. */
function withTicks(cfg: TelConfig, ck: string, fields: TelField[], on: boolean): TelConfig {
  const cc = cfg.categories[ck];
  const factors = { ...cc.factors };
  const custom = { ...(cc.custom_factors ?? {}) };
  for (const f of fields) {
    if (f.builtin_rule) {
      if (factors[f.factor]) factors[f.factor] = { ...factors[f.factor], enabled: on };
      continue;
    }
    const cur = custom[f.factor];
    if (on) custom[f.factor] = { ...cur, enabled: true, weight: cur?.weight ?? DEFAULT_FIELD_WEIGHT, rule: cur?.rule ?? null };
    else if (cur?.rule) custom[f.factor] = { ...cur, enabled: false };
    else delete custom[f.factor];   // nothing to keep: an unticked field with no rule is simply not listed
  }
  return { ...cfg, categories: { ...cfg.categories, [ck]: { ...cc, factors, custom_factors: custom } } };
}

const RULE_OPTS: Record<string, [string, string][]> = {
  bool: [['yes', 'risky if Yes'], ['no', 'risky if No']],
  enum: [['in', 'risky if one of…'], ['not_in', 'risky unless one of…'], ['empty', 'risky if empty']],
  number: [['above', 'risky above…'], ['below', 'risky below…']],
  date: [['older', 'risky if older than … days'], ['past', 'risky if the date has passed']],
  list: [['empty', 'risky if empty']],
};
const ruleKind = (r: TelRule | null): string => !r ? '' : 'when' in r ? (r.when ? 'yes' : 'no') : 'values' in r ? r.mode : 'empty' in r ? 'empty'
  : 'above' in r ? 'above' : 'below' in r ? 'below' : 'older_than_days' in r ? 'older' : 'past';
function makeRule(kind: string, prev: TelRule | null): TelRule | null {
  const values = prev && 'values' in prev ? prev.values : [];
  switch (kind) {
    case 'yes': return { when: true };
    case 'no': return { when: false };
    case 'in': case 'not_in': return { values, mode: kind };
    case 'empty': return { empty: true };
    case 'above': return { above: 0 };
    case 'below': return { below: 0 };
    case 'older': return { older_than_days: 30 };
    case 'past': return { past: true };
    default: return null;
  }
}

/** One-click rule for a plain field: a select by type, then its one parameter inline. */
function RuleControl({ f, rule, disabled, onChange }: { f: TelField; rule: TelRule | null; disabled: boolean; onChange: (r: TelRule | null) => void }) {
  const kind = ruleKind(rule);
  const opts = RULE_OPTS[f.type] ?? RULE_OPTS.enum;
  const sel = 'rounded border px-1 py-0.5 text-[10.5px] disabled:bg-slate-50 ' + (kind ? 'border-slate-300 text-slate-700' : 'border-amber-300 bg-amber-50 text-amber-800');
  const values = rule && 'values' in rule ? rule.values : [];
  const extra = values.filter((v) => !f.seen_values.includes(v));
  return (
    <span className="mt-0.5 flex flex-wrap items-center gap-1">
      <select value={kind} disabled={disabled} onChange={(e) => onChange(makeRule(e.target.value, rule))} className={sel} aria-label={`${f.label} rule`}>
        <option value="">set a rule…</option>
        {opts.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
      </select>
      {rule && 'values' in rule ? (
        <>
          {f.seen_values.map((v) => (
            <label key={v} className="flex items-center gap-0.5 rounded border border-slate-200 bg-white px-1 text-[10px] text-slate-600">
              <input type="checkbox" disabled={disabled} checked={values.includes(v)} aria-label={`${f.label} value ${v}`}
                onChange={(e) => onChange({ ...rule, values: e.target.checked ? [...values, v] : values.filter((x) => x !== v) })} />{v}
            </label>
          ))}
          <input key={extra.join('|')} defaultValue={extra.join(', ')} disabled={disabled} placeholder={f.seen_values.length ? 'other values, comma-separated' : 'values, comma-separated'}
            onBlur={(e) => onChange({ ...rule, values: [...values.filter((v) => f.seen_values.includes(v)), ...e.target.value.split(',').map((s) => s.trim()).filter(Boolean)] })}
            className="w-[150px] rounded border border-slate-300 px-1 py-0.5 text-[10.5px]" aria-label={`${f.label} values`} />
        </>
      ) : null}
      {rule && ('above' in rule || 'below' in rule) ? (
        <input type="number" disabled={disabled} value={'above' in rule ? rule.above : rule.below} className={num} aria-label={`${f.label} threshold`}
          onChange={(e) => onChange('above' in rule ? { above: Number(e.target.value) || 0 } : { below: Number(e.target.value) || 0 })} />
      ) : null}
      {rule && 'older_than_days' in rule ? (
        <input type="number" min={1} max={3650} disabled={disabled} value={rule.older_than_days} className={num} aria-label={`${f.label} days`}
          onChange={(e) => onChange({ older_than_days: clamp(e.target.value, 1, 3650) })} />
      ) : null}
    </span>
  );
}

export default function TelemetrySettings({ canEdit }: { canEdit: boolean }) {
  const qc = useQueryClient();
  const toast = useToast();
  const q = useQuery({ queryKey: ['risk-telemetry.config'], queryFn: telemetryApi.config });
  const fieldsQ = useQuery({ queryKey: ['risk-telemetry.fields'], queryFn: telemetryApi.fields });
  const [cfg, setCfg] = useState<TelConfig | null>(null);
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const [openConn, setOpenConn] = useState<Record<string, boolean>>({});
  useEffect(() => { if (q.data) setCfg(q.data.config); }, [q.data]);

  const editable = canEdit && !!q.data?.can_edit;
  const dirty = useMemo(() => !!cfg && !!q.data && JSON.stringify(cfg) !== JSON.stringify(q.data.config), [cfg, q.data]);
  // debounce the edited config before asking for a preview
  const [debounced, setDebounced] = useState<TelConfig | null>(null);
  useEffect(() => { const t = setTimeout(() => setDebounced(cfg), 400); return () => clearTimeout(t); }, [cfg]);
  const preview = useQuery({
    queryKey: ['risk-telemetry.preview', debounced],
    queryFn: () => telemetryApi.preview(debounced as TelConfig),
    enabled: !!debounced, staleTime: 0, placeholderData: (prev) => prev,
  });

  // ?addField=<provider>:<key>: open that connector and tick that field, once
  const [focus, setFocus] = useState<string | null>(null);
  useEffect(() => { setFocus(new URLSearchParams(window.location.search).get('addField')); }, []);
  useEffect(() => {
    if (!focus || !cfg || !fieldsQ.data) return;
    setFocus(null);
    const cut = focus.indexOf(':');
    const p = fieldsQ.data.providers.find((x) => x.provider === focus.slice(0, cut));
    const f = p?.fields.find((x) => x.key === focus.slice(cut + 1));
    if (!p || !f || !cfg.categories[p.category]) return;
    setOpen((o) => ({ ...o, [p.category]: true }));
    setOpenConn((o) => ({ ...o, [p.provider]: true }));
    if (editable) setCfg((c) => (c ? withTicks(c, p.category, [f], true) : c));
    setTimeout(() => document.querySelector(`[data-tel-field="${f.factor}"]`)?.scrollIntoView({ block: 'center', behavior: 'smooth' }), 80);
  }, [focus, cfg, fieldsQ.data, editable]);

  const save = useMutation({
    mutationFn: () => telemetryApi.save(cfg as TelConfig),
    onSuccess: () => {
      bustTelemetry();
      for (const key of ['risk-telemetry.config', 'risk-posture.telemetry', 'risk-posture.dashboard', 'risk-posture.asset']) qc.invalidateQueries({ queryKey: [key] });
      toast.toast({ title: 'Telemetry weights saved', message: 'Scores recompute with the new connector-telemetry weights. The change is in the audit log.', type: 'success' });
    },
    onError: (err: { response?: { data?: { detail?: string } } }) => {
      const detail = err?.response?.data?.detail;
      toast.toast({ title: 'Save failed', message: typeof detail === 'string' ? detail : 'The server rejected the telemetry weights.', type: 'error' });
    },
  });

  if (q.isLoading || !cfg || !q.data) return <p className="mt-6 text-[11px] text-slate-400">Loading connector telemetry weights…</p>;
  if (q.isError) return <p className="mt-6 text-[11px] text-rose-700">Connector telemetry weights did not load.</p>;
  const cat = q.data.catalog;
  const providers = fieldsQ.data?.providers ?? [];
  const builtinKeys = new Set(providers.flatMap((p) => p.fields.filter((f) => f.builtin_rule).map((f) => f.factor)));
  const setCat = (ck: string, patch: Partial<TelConfig['categories'][string]>) => setCfg({ ...cfg, categories: { ...cfg.categories, [ck]: { ...cfg.categories[ck], ...patch } } });
  const setFac = (ck: string, fk: string, patch: Partial<{ enabled: boolean; weight: number }>) =>
    setCat(ck, { factors: { ...cfg.categories[ck].factors, [fk]: { ...cfg.categories[ck].factors[fk], ...patch } } });
  const setCustom = (ck: string, fk: string, patch: Partial<{ weight: number; rule: TelRule | null }>) => {
    const custom = cfg.categories[ck].custom_factors ?? {};
    setCat(ck, { custom_factors: { ...custom, [fk]: { ...custom[fk], ...patch } } });
  };
  const ticked = (ck: string, f: TelField) => (f.builtin_rule ? !!cfg.categories[ck].factors[f.factor]?.enabled : !!cfg.categories[ck].custom_factors?.[f.factor]?.enabled);

  return (
    <section data-telemetry-settings className="mt-6">
      <div className="mb-2 flex items-center gap-2 text-[11px] font-semibold uppercase tracking-wide text-slate-500">
        <span className="flex-1">Connector telemetry</span>
        <label className="flex items-center gap-1.5 normal-case tracking-normal text-slate-700">
          <input type="checkbox" checked={cfg.enabled} disabled={!editable} onChange={(e) => setCfg({ ...cfg, enabled: e.target.checked })} aria-label="Count connector telemetry in the score" />
          Count in the score
        </label>
      </div>
      <div className="mb-3">
        <div className="mb-1 flex justify-between text-xs font-medium text-slate-700">
          <span>Telemetry uplift <span className="font-normal text-slate-400">· the most it can add: this % of an asset&apos;s headroom to 100. It never lowers a score.</span></span>
          <span className="font-semibold text-[#005B96]">{cfg.weight.toFixed(0)}%</span>
        </div>
        <input type="range" min="0" max="100" step="1" value={cfg.weight} disabled={!editable || !cfg.enabled} aria-label="Telemetry uplift, percent of headroom"
          onChange={(e) => setCfg({ ...cfg, weight: Number(e.target.value) })} style={{ accentColor: '#005B96', width: '100%' }} className="cursor-pointer disabled:cursor-not-allowed" />
      </div>

      <p className="mb-1.5 text-[10.5px] leading-[1.45] text-slate-500">Weights are independent strengths (0–100), not shares of a total: raising one never lowers another source&apos;s effect, and it only moves assets that source measures. Tick any connector field to count it; a field without a built-in rule counts once you set its rule.</p>
      <table className="w-full table-fixed border-collapse text-[11.5px]">
        <thead>
          <tr className="text-left text-[10.5px] text-slate-500">
            <th className="py-1 font-medium">Source · factor</th>
            <th className="w-[36px] py-1 text-center font-medium">On</th>
            <th className="w-[64px] py-1 text-right font-medium">Weight</th>
            <th className="w-[92px] py-1 text-right font-medium">Fresh (days)</th>
          </tr>
        </thead>
        <tbody>
          {Object.entries(cat).map(([ck, c]) => {
            const cc = cfg.categories[ck];
            if (!cc) return null;
            const isOpen = !!open[ck];
            const generic = Object.entries(c.factors).filter(([fk]) => !builtinKeys.has(fk));
            const conns = providers.filter((p) => p.category === ck);
            const nFactors = generic.length + conns.reduce((s, p) => s + p.fields.filter((f) => ticked(ck, f)).length, 0);
            return [
              <tr key={ck} data-tel-cat={ck} className="border-t border-slate-200">
                <td className="overflow-hidden py-1.5">
                  <button type="button" onClick={() => setOpen({ ...open, [ck]: !isOpen })} aria-expanded={isOpen} className="flex items-center gap-1 border-0 bg-transparent p-0 text-left font-semibold text-slate-800">
                    {isOpen ? <ChevronDown size={13} aria-hidden /> : <ChevronRight size={13} aria-hidden />}{c.label}
                    <span className="font-normal text-slate-400">· {nFactors} factor{nFactors === 1 ? '' : 's'}</span>
                  </button>
                  <span className="block truncate pl-[17px] text-[10px] text-slate-400" title={(c.providers ?? []).map((p) => p.label).join(', ')}>
                    {ck === 'easm_source' ? 'External assets already score TLS and transport: switching this on counts them twice' : (c.providers ?? []).map((p) => p.label).join(', ') || 'no provider registered'}
                  </span>
                </td>
                <td className="text-center"><input type="checkbox" checked={cc.enabled} disabled={!editable} onChange={(e) => setCat(ck, { enabled: e.target.checked })} aria-label={`${c.label} on`} /></td>
                <td className="text-right"><input type="number" min={0} max={100} value={cc.weight} disabled={!editable || !cc.enabled} onChange={(e) => setCat(ck, { weight: clamp(e.target.value, 0, 100) })} className={num} aria-label={`${c.label} weight`} /></td>
                <td className="text-right"><input type="number" min={1} max={365} value={cc.fresh_days} disabled={!editable || !cc.enabled} onChange={(e) => setCat(ck, { fresh_days: clamp(e.target.value, 1, 365) })} className={num} aria-label={`${c.label} freshness window in days`} /></td>
              </tr>,
              ...(isOpen ? generic.map(([fk, f]) => (
                <tr key={`${ck}.${fk}`} data-tel-factor-cfg={`${ck}.${fk}`} className="bg-slate-50">
                  <td className="py-1 pl-[17px] text-slate-700">{f.label}<span className="block text-[10px] text-slate-400">{f.points}</span></td>
                  <td className="text-center"><input type="checkbox" checked={cc.factors[fk].enabled} disabled={!editable || !cc.enabled} onChange={(e) => setFac(ck, fk, { enabled: e.target.checked })} aria-label={`${f.label} on`} /></td>
                  <td className="text-right"><input type="number" min={0} max={100} value={cc.factors[fk].weight} disabled={!editable || !cc.enabled || !cc.factors[fk].enabled} onChange={(e) => setFac(ck, fk, { weight: clamp(e.target.value, 0, 100) })} className={num} aria-label={`${f.label} weight`} /></td>
                  <td />
                </tr>
              )) : []),
              ...(isOpen ? conns.flatMap((p) => {
                const cOpen = !!openConn[p.provider];
                const n = p.fields.filter((f) => ticked(ck, f)).length;
                return [
                  <tr key={`${ck}:${p.provider}`} data-tel-connector={p.provider} className="bg-slate-50">
                    <td colSpan={4} className="py-1 pl-[17px]">
                      <span className="flex items-center gap-2">
                        <button type="button" onClick={() => setOpenConn({ ...openConn, [p.provider]: !cOpen })} aria-expanded={cOpen} className="flex items-center gap-1 border-0 bg-transparent p-0 text-left font-semibold text-slate-700">
                          {cOpen ? <ChevronDown size={12} aria-hidden /> : <ChevronRight size={12} aria-hidden />}{p.label}
                          <span className="font-normal text-slate-400">· {n} of {p.fields.length} fields ticked{p.connected ? '' : ' · not connected, not counted'}</span>
                        </button>
                        {editable && cOpen ? (
                          <span className="ml-auto flex gap-2 text-[10.5px]">
                            <button type="button" onClick={() => setCfg(withTicks(cfg, ck, p.fields, true))} className="border-0 bg-transparent p-0 text-[#005B96] hover:underline">Select all</button>
                            <button type="button" onClick={() => setCfg(withTicks(cfg, ck, p.fields, false))} className="border-0 bg-transparent p-0 text-[#005B96] hover:underline">Select none</button>
                          </span>
                        ) : null}
                      </span>
                    </td>
                  </tr>,
                  ...(cOpen ? p.fields.map((f) => {
                    const on = ticked(ck, f);
                    const custom = cc.custom_factors?.[f.factor];
                    const weight = f.builtin_rule ? cc.factors[f.factor]?.weight ?? f.weight : custom?.weight ?? DEFAULT_FIELD_WEIGHT;
                    return (
                      <tr key={`${ck}.${f.factor}`} data-tel-field={f.factor} className="bg-slate-50">
                        <td className="py-1 pl-[32px] text-slate-700">
                          {f.label}<span className="ml-1 text-[10px] text-slate-400">{f.type}</span>
                          {f.builtin_rule ? <span className="block text-[10px] text-slate-400">{f.rule_words}</span>
                            : on ? <RuleControl f={f} rule={custom?.rule ?? null} disabled={!editable || !cc.enabled} onChange={(rule) => setCustom(ck, f.factor, { rule })} /> : null}
                        </td>
                        <td className="text-center align-top pt-1"><input type="checkbox" checked={on} disabled={!editable || !cc.enabled} onChange={(e) => setCfg(withTicks(cfg, ck, [f], e.target.checked))} aria-label={`${p.label} ${f.label} counted`} /></td>
                        <td className="text-right align-top pt-1"><input type="number" min={0} max={100} value={weight} disabled={!editable || !cc.enabled || !on}
                          onChange={(e) => (f.builtin_rule ? setFac(ck, f.factor, { weight: clamp(e.target.value, 0, 100) }) : setCustom(ck, f.factor, { weight: clamp(e.target.value, 0, 100) }))} className={num} aria-label={`${p.label} ${f.label} weight`} /></td>
                        <td />
                      </tr>
                    );
                  }) : []),
                ];
              }) : []),
            ];
          })}
        </tbody>
      </table>
      {fieldsQ.isError ? <p className="mt-1 text-[10.5px] text-rose-700">Connector fields did not load: only the built-in factors are listed.</p> : null}

      {/* live preview: real assets, saved weights vs the edited ones, and what each connector adds */}
      <div data-telemetry-preview className="mt-3 rounded border border-slate-200 bg-slate-50 p-2.5">
        <div className="mb-1 flex items-center text-[11px] font-semibold text-slate-700">
          <span className="flex-1">Preview · {preview.data?.assets.length ?? 0} asset{preview.data?.assets.length === 1 ? '' : 's'} carrying the most telemetry</span>
          <span className="font-normal text-slate-400">{preview.isFetching ? 'computing…' : dirty ? 'not saved yet' : 'saved weights'}</span>
        </div>
        {preview.isError ? <p className="m-0 text-[11px] text-rose-700">Preview unavailable.</p> : (
          <table className="w-full table-fixed border-collapse text-[11.5px]">
            <thead><tr className="text-left text-[10.5px] text-slate-500"><th className="py-0.5 font-medium">Asset</th><th className="w-[70px] text-right font-medium">Current</th><th className="w-[70px] text-right font-medium">New</th><th className="w-[60px] text-right font-medium">Change</th></tr></thead>
            <tbody>
              {(preview.data?.assets ?? []).flatMap((a) => [
                <tr key={a.id} data-preview-row={a.id} className="border-t border-slate-200">
                  <td className="truncate py-1 text-slate-800" title={a.name}>{a.name}<span className="ml-1.5 text-[10px] text-slate-400">telemetry {a.telemetry_state.replace('_', ' ')}</span></td>
                  <td className="text-right tabular-nums text-slate-700">{a.current.score ?? '—'}</td>
                  <td className="text-right font-semibold tabular-nums text-slate-900">{a.proposed.score ?? '—'}</td>
                  <td className={`text-right font-semibold tabular-nums ${!a.delta ? 'text-slate-400' : a.delta > 0 ? 'text-rose-700' : 'text-emerald-700'}`}>{a.delta == null ? '—' : a.delta === 0 ? '0' : `${a.delta > 0 ? '+' : ''}${a.delta}`}</td>
                </tr>,
                ...groupByConnector(a.proposed.factors ?? []).map((g) => (
                  <tr key={`${a.id}:${g.label}`} data-preview-connector={g.label}>
                    <td colSpan={4} className="pb-0.5 pl-3 text-[10.5px] text-slate-500">
                      <b className="font-semibold text-slate-700">{g.label}</b> +{g.points} pts ·{' '}
                      {g.factors.map((f) => `${f.short} ${f.value ?? ''} (risk ${Math.round((f.score ?? 0) * 100)}%, weight ${f.factor_weight})`).join(' · ')}
                    </td>
                  </tr>
                )),
              ])}
            </tbody>
          </table>
        )}
      </div>

      <div className="mt-3 flex items-center justify-end gap-2">
        {editable && q.data.is_custom ? <span className="mr-auto text-[10.5px] text-slate-400">Custom weights in use</span> : null}
        {editable ? <button type="button" onClick={() => setCfg(q.data.defaults)} className="rounded-md border border-slate-300 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50">Reset to defaults</button> : null}
        <button type="button" onClick={() => save.mutate()} disabled={!editable || !dirty || save.isPending}
          className="rounded-md bg-primary-600 px-3 py-1.5 text-xs font-medium text-[#0a0a0a] hover:bg-primary-700 disabled:cursor-not-allowed disabled:opacity-50">
          {save.isPending ? 'Saving…' : 'Save telemetry weights'}
        </button>
      </div>
    </section>
  );
}
