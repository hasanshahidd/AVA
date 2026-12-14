'use client';

/**
 * One connector's panel (opened from its box): (a) "Alarms and coverage", the built-in checks of its type that it
 * provides, and (b) "Fields", every template field of the connector. Ticked checks and fields each take a share of
 * this connector's score; the ticked shares must add up to 100% (or 0%: nothing counted).
 * `fields`: undefined while loading, null when the connector has no template fields.
 */
import Link from 'next/link';
import type { TelConfig, TelField, TelFieldProvider, TelSource, TelType } from '@/lib/interactive/telemetry';
import { DENSE } from '../../ai-guardrails/_box';
import { Total } from './MainScore';
import RuleControl from './RuleControl';
import { clamp, num, sourceCfg, sourceTotal, splitEvenly, withItem, withTicks } from './edit';

type Props = { ty: TelType; s: TelSource; fields?: TelFieldProvider | null; cfg: TelConfig; setCfg: (c: TelConfig) => void; editable: boolean };

const link = 'border-0 bg-transparent p-0 font-semibold text-[#005B96] hover:underline disabled:text-slate-400';
/** The asset's Overview opened on this connector's section: every value it sent for that asset. */
const onAsset = (id: number, provider: string) => `/assets/${id}?tab=overview&a.ov=c:${encodeURIComponent(provider)}`;

export default function ConnectorDetail({ ty, s, fields, cfg, setCfg, editable }: Props) {
  const ck = ty.key;
  const items = sourceCfg(cfg, ck, s.key).items;
  const off = !editable;
  const share = (key: string) => items[key]?.share ?? 0;
  const ticked = (key: string) => !!items[key]?.enabled;
  const setShare = (key: string, v: string) => setCfg(withItem(cfg, ck, s.key, key, { share: clamp(v, 0, 100) }));
  const flds = fields?.fields ?? [];
  const total = sourceTotal(cfg, ck, s.key);

  return (
    <div data-connector-detail={s.key} className="bg-white">
      <div className="flex flex-wrap items-start gap-x-4 gap-y-2 border-b border-slate-200 px-4 py-3">
        <div className="min-w-0 flex-1">
          <p className="text-[11.5px] text-slate-500">
            {ty.label} · {s.connected ? <span className="font-semibold text-emerald-700">Connected</span> : <span className="font-semibold text-slate-500">Not reporting yet</span>}
            {fields ? <> · reports {fields.assets_reported ?? '—'} device{fields.assets_reported === 1 ? '' : 's'}</> : null}
          </p>
          {fields?.example_assets?.length ? (
            <p className="mt-1 text-[11.5px] text-slate-600" data-see-on-asset>
              See it on an asset:{' '}
              {fields.example_assets.map((a, i) => (
                <span key={a.id}>{i ? ', ' : ''}<Link href={onAsset(a.id, fields.provider)} target="_blank" title={`Every value ${s.label} sent for ${a.name}`} className={link}>{a.name}</Link></span>
              ))}
            </p>
          ) : null}
          <p className="mt-1 max-w-[680px] text-[11px] leading-[1.45] text-slate-600">
            <b>How it counts:</b> the ticked checks and fields below add up to 100% and give {s.label} a score of 0–100 on each
            asset it reports. Its bar on the page sets how much that score counts next to the other connectors that report the same asset.
          </p>
        </div>
        <div className="w-[300px] max-w-full">
          <Total label="This connector's total" total={total} zeroOk />
          {editable ? <button type="button" onClick={() => setCfg(splitEvenly(cfg, ck, s.key))} className={`${link} mt-1 text-[11px]`}>Split the ticked shares evenly</button> : null}
        </div>
      </div>

      <div className="px-4 pt-3">
        <h4 className="text-[12px] font-semibold uppercase tracking-wide text-slate-600">Alarms and coverage</h4>
        <p className="text-[11px] text-slate-500">The built-in {ty.label} checks {s.label} provides.</p>
        {s.checks.length ? (
          <table className={`mt-1 w-full border-collapse text-[11.5px] ${DENSE}`}>
            <tbody>
              {s.checks.map((c) => (
                <tr key={c.key} data-tel-check={`${ck}.${s.key}.${c.key}`} className="border-b border-slate-100 align-top">
                  <td className="w-[34px]"><input type="checkbox" checked={ticked(c.key)} disabled={off} aria-label={`${s.label} ${c.label} counted`}
                    onChange={(e) => setCfg(withItem(cfg, ck, s.key, c.key, { enabled: e.target.checked }))} /></td>
                  <td className="text-slate-800">{c.label}{!c.default_enabled ? <span className="ml-1.5 text-[10px] text-slate-400">optional, off by default</span> : null}
                    <span className="block text-[10.5px] text-slate-500">{c.points}</span></td>
                  <td className="w-[110px] whitespace-nowrap text-right">
                    <input type="number" min={0} max={100} value={share(c.key)} disabled={off || !ticked(c.key)} className={num} aria-label={`${s.label} ${c.label} share, percent`}
                      onChange={(e) => setShare(c.key, e.target.value)} /> <span className="text-slate-500">%</span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : <p className="py-1 text-[11px] text-slate-400">No built-in check of its own: the fields below are what it measures.</p>}
      </div>

      <div className={`px-4 pb-3 pt-3${s.builtin ? ' hidden' : ''}`}>
          <div className="flex flex-wrap items-baseline gap-3">
            <h4 className="text-[12px] font-semibold uppercase tracking-wide text-slate-600">Fields</h4>
            {editable && flds.length ? (
              <span className="flex gap-3 text-[11.5px]">
                <button type="button" onClick={() => setCfg(withTicks(cfg, ck, s.key, flds, true))} className={link}>Select all</button>
                <button type="button" onClick={() => setCfg(withTicks(cfg, ck, s.key, flds, false))} className={link}>Select none</button>
              </span>
            ) : null}
          </div>
          <div className="overflow-x-auto">
            <table className={`w-full border-collapse text-[11.5px] ${DENSE}`}>
              <thead>
                <tr className="border-b border-slate-200 text-left text-[10.5px] text-slate-500">
                  <th className="w-[34px] font-medium"><span className="sr-only">Counted</span></th>
                  <th className="font-medium">Field</th>
                  <th className="min-w-[220px] font-medium">Bad when</th>
                  <th className="w-[96px] text-right font-medium">Share</th>
                  <th className="w-[72px] text-right font-medium leading-tight" title="How many of your assets received this field">Assets with it</th>
                </tr>
              </thead>
              <tbody>
                {flds.map((f: TelField) => {
                  const on = ticked(f.factor);
                  const rule = items[f.factor]?.rule ?? null;
                  return (
                    <tr key={f.factor} data-tel-field={f.factor} className="border-b border-slate-100 align-top">
                      <td><input type="checkbox" checked={on} disabled={off} onChange={(e) => setCfg(withTicks(cfg, ck, s.key, [f], e.target.checked))} aria-label={`${s.label} ${f.label} counted`} /></td>
                      <td className="text-slate-800">{f.label}<span className="ml-1 text-[10px] text-slate-400">{f.type}</span></td>
                      <td className="min-w-[220px]">
                        {f.builtin_rule ? <span className="text-slate-600">{f.rule_words}</span>
                          : on || rule ? <RuleControl f={f} rule={rule} disabled={off} onChange={(r) => setCfg(withItem(cfg, ck, s.key, f.factor, { rule: r }))} />
                            : <span className="text-slate-400">Information only</span>}
                      </td>
                      <td className="whitespace-nowrap text-right">
                        <input type="number" min={0} max={100} value={on ? share(f.factor) : 0} disabled={off || !on} className={num} aria-label={`${s.label} ${f.label} share, percent`}
                          onChange={(e) => setShare(f.factor, e.target.value)} /> <span className="text-slate-500">%</span>
                      </td>
                      <td className="whitespace-nowrap text-right tabular-nums text-slate-600">
                        {f.assets_with_value ?? '—'}
                        {f.example_asset && fields ? <Link href={onAsset(f.example_asset.id, fields.provider)} target="_blank" title={`See ${f.label} on ${f.example_asset.name}`} className={`${link} ml-1.5`}>see ›</Link> : null}
                      </td>
                    </tr>
                  );
                })}
                {!flds.length ? <tr><td colSpan={5} className="py-3 text-center text-slate-400">{fields === undefined ? 'Loading fields…' : 'This connector has no template fields.'}</td></tr> : null}
              </tbody>
            </table>
          </div>
        </div>
    </div>
  );
}
