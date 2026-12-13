'use client';

/**
 * The selected connector: its own weight, and every template field with a tick box. A field with a built-in
 * rule is the existing `<provider>__<key>` factor (ticked = enabled); any other field is a `custom_factors`
 * entry that counts once the admin sets its rule.
 */
import type { TelConfig, TelField, TelFieldProvider, TelRule } from '@/lib/interactive/telemetry';
import { DENSE } from '../../ai-guardrails/_box';
import RuleControl from './RuleControl';
import { clamp, connectorWeight, DEFAULT_FIELD_WEIGHT, num, withConnectorWeight, withTicks } from './edit';

type Props = { p: TelFieldProvider; categoryLabel: string; cfg: TelConfig; setCfg: (c: TelConfig) => void; editable: boolean };

export default function ConnectorDetail({ p, categoryLabel, cfg, setCfg, editable }: Props) {
  const ck = p.category;
  const cc = cfg.categories[ck];
  if (!cc) return <p className="p-4 text-[12px] text-slate-500">{p.label}&apos;s category ({categoryLabel}) has no telemetry settings yet.</p>;
  const off = !editable || !cc.enabled;
  const custom = (f: TelField) => cc.custom_factors?.[f.factor];
  const ticked = (f: TelField) => (f.builtin_rule ? !!cc.factors[f.factor]?.enabled : !!custom(f)?.enabled);
  const counted = p.fields.filter((f) => ticked(f) && (f.builtin_rule || !!custom(f)?.rule)).length;
  const setFac = (fk: string, weight: number) =>
    setCfg({ ...cfg, categories: { ...cfg.categories, [ck]: { ...cc, factors: { ...cc.factors, [fk]: { ...cc.factors[fk], weight } } } } });
  const setCustom = (fk: string, patch: Partial<{ weight: number; rule: TelRule | null }>) => {
    const cf = cc.custom_factors ?? {};
    setCfg({ ...cfg, categories: { ...cfg.categories, [ck]: { ...cc, custom_factors: { ...cf, [fk]: { ...cf[fk], ...patch } } } } });
  };
  const cw = connectorWeight(cfg, ck, p.provider);

  return (
    <div data-connector-detail={p.provider} className="flex min-w-0 flex-col">
      <div className="flex flex-wrap items-start gap-x-4 gap-y-2 border-b border-slate-200 px-4 py-3">
        <div className="min-w-0 flex-1">
          <h3 className="text-[15px] font-bold text-slate-900">{p.label}</h3>
          <p className="mt-0.5 text-[11.5px] text-slate-500">
            {categoryLabel} ·{' '}
            <span className={p.connected ? 'font-semibold text-emerald-700' : 'font-semibold text-amber-700'}>{p.connected ? 'Connected' : 'Not connected, not counted'}</span>
            {' '}· reports {p.assets_reported ?? '—'} device{p.assets_reported === 1 ? '' : 's'} · {counted} of {p.fields.length} fields counted
          </p>
        </div>
        <label className="flex items-center gap-2 text-[12px] font-semibold text-slate-700">
          This connector
          <input type="number" min={0} max={100} value={cw} disabled={off} className={num} aria-label={`${p.label} connector weight, percent`}
            onChange={(e) => setCfg(withConnectorWeight(cfg, ck, p.provider, clamp(e.target.value, 0, 100)))} />
          <span className="font-normal text-slate-500">%</span>
        </label>
      </div>
      {!cc.enabled ? <p className="mx-4 mt-2 rounded border border-amber-200 bg-amber-50 px-2 py-1 text-[11px] text-amber-800">{categoryLabel} is switched off, so none of these fields count.</p> : null}
      {editable ? (
        <div className="flex gap-3 px-4 pt-2 text-[11.5px]">
          <button type="button" disabled={!cc.enabled} onClick={() => setCfg(withTicks(cfg, ck, p.fields, true))} className="border-0 bg-transparent p-0 font-semibold text-[#005B96] hover:underline disabled:text-slate-400">Select all</button>
          <button type="button" disabled={!cc.enabled} onClick={() => setCfg(withTicks(cfg, ck, p.fields, false))} className="border-0 bg-transparent p-0 font-semibold text-[#005B96] hover:underline disabled:text-slate-400">Select none</button>
        </div>
      ) : null}
      <div className="overflow-x-auto px-4 pb-3 pt-1">
        <table className={`w-full border-collapse text-[11.5px] ${DENSE}`}>
          <thead>
            <tr className="border-b border-slate-200 text-left text-[10.5px] text-slate-500">
              <th className="w-[34px] font-medium"><span className="sr-only">Counted</span></th>
              <th className="font-medium">Field</th>
              <th className="font-medium">Bad when</th>
              <th className="w-[70px] text-right font-medium">Weight</th>
              <th className="w-[96px] text-right font-medium">Assets with a value</th>
            </tr>
          </thead>
          <tbody>
            {p.fields.map((f) => {
              const on = ticked(f);
              const cf = custom(f);
              const weight = f.builtin_rule ? cc.factors[f.factor]?.weight ?? f.weight : cf?.weight ?? DEFAULT_FIELD_WEIGHT;
              return (
                <tr key={f.factor} data-tel-field={f.factor} className="border-b border-slate-100 align-top">
                  <td><input type="checkbox" checked={on} disabled={off} onChange={(e) => setCfg(withTicks(cfg, ck, [f], e.target.checked))} aria-label={`${p.label} ${f.label} counted`} /></td>
                  <td className="text-slate-800">{f.label}<span className="ml-1 text-[10px] text-slate-400">{f.type}</span></td>
                  <td>
                    {f.builtin_rule ? <span className="text-slate-600">{f.rule_words}</span>
                      : on || cf?.rule ? <RuleControl f={f} rule={cf?.rule ?? null} disabled={off} onChange={(rule) => setCustom(f.factor, { rule })} />
                        : <span className="text-slate-400">Information only</span>}
                  </td>
                  <td className="text-right">
                    <input type="number" min={0} max={100} value={weight} disabled={off || !on} className={num} aria-label={`${p.label} ${f.label} weight`}
                      onChange={(e) => (f.builtin_rule ? setFac(f.factor, clamp(e.target.value, 0, 100)) : setCustom(f.factor, { weight: clamp(e.target.value, 0, 100) }))} />
                  </td>
                  <td className="text-right tabular-nums text-slate-600">{f.assets_with_value ?? '—'}</td>
                </tr>
              );
            })}
            {!p.fields.length ? <tr><td colSpan={5} className="py-3 text-center text-slate-400">This connector has no template fields.</td></tr> : null}
          </tbody>
        </table>
      </div>
    </div>
  );
}
