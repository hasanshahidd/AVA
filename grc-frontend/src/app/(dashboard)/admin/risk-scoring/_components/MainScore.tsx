'use client';

/**
 * Main score: the per-tenant dimension weights (GET/PUT /risk-posture/weights), shown as two cards (MainCard): internal
 * assets (5 areas) and EASM websites (4 areas), each listing every area with its % and an Edit popup; each totals 100%.
 * ParamCard is the card shape the AI governance card uses too.
 */
import { useState } from 'react';
import { AnimatedModal } from '@/components/ui/AnimatedModal';

export type WeightsResponse = {
  weight_cis: number; weight_vuln: number; weight_cia: number; weight_ctrl: number; weight_risk: number;
  weight_easm_hygiene: number; weight_easm_exploit: number; weight_easm_exposure: number; weight_easm_business: number;
  preset_name: string; updated_at: string | null; is_custom: boolean;
  presets: Record<string, Record<string, number>>;
};
type Internal = { cis: number; vuln: number; cia: number; ctrl: number; risk: number };
type External = { hygiene: number; exploit: number; exposure: number; business: number };
export type Main = { w: Internal; ew: External; preset: string };

const DIM_LABEL: Record<keyof Internal, string> = {
  cis: 'CIS Benchmark gap', vuln: 'Open vulnerabilities', cia: 'CIA criticality', ctrl: 'Control coverage gap', risk: 'Linked-risk residual',
};
// one distinct hue per dimension: a categorical data scale, not brand chrome
const DIM_COLOR: Record<keyof Internal, string> = { cis: '#2563eb', vuln: '#dc2626', cia: '#9333ea', ctrl: '#059669', risk: '#d97706' };
// Websites are graded by the outside-in model, which uses these four instead of the internal five.
const EASM_LABEL: Record<keyof External, string> = { hygiene: 'Exposure hygiene', exploit: 'Exploitability', exposure: 'Internet exposure', business: 'Business impact' };
const EASM_COLOR: Record<keyof External, string> = { hygiene: '#0891b2', exploit: '#dc2626', exposure: '#d97706', business: '#9333ea' };

export const mainFrom = (d: WeightsResponse): Main => ({
  w: { cis: d.weight_cis, vuln: d.weight_vuln, cia: d.weight_cia, ctrl: d.weight_ctrl, risk: d.weight_risk },
  ew: { hygiene: d.weight_easm_hygiene, exploit: d.weight_easm_exploit, exposure: d.weight_easm_exposure, business: d.weight_easm_business },
  preset: d.preset_name || 'Custom',
});
export const mainBody = ({ w, ew, preset }: Main) => ({
  weight_cis: w.cis, weight_vuln: w.vuln, weight_cia: w.cia, weight_ctrl: w.ctrl, weight_risk: w.risk,
  weight_easm_hygiene: ew.hygiene, weight_easm_exploit: ew.exploit, weight_easm_exposure: ew.exposure, weight_easm_business: ew.business,
  preset_name: preset,
});
const sum = (o: Record<string, number>) => Math.round(Object.values(o).reduce((s, v) => s + v, 0) * 100) / 100;
const isHundred = (t: number) => Math.abs(t - 100) < 0.5;
export const mainValid = (m: Main) => isHundred(sum(m.w)) && isHundred(sum(m.ew));

function Slider({ label, color, value, disabled, onChange }: { label: string; color: string; value: number; disabled: boolean; onChange: (v: number) => void }) {
  return (
    <label className="grid grid-cols-[150px_1fr_38px] items-center gap-2 text-[12px] text-slate-700">
      <span className="truncate">{label}</span>
      <input type="range" min="0" max="100" step="1" value={value} disabled={disabled} aria-label={`${label} weight, percent`}
        onChange={(e) => onChange(Number(e.target.value))} style={{ accentColor: color }} className="h-1 w-full cursor-pointer disabled:cursor-not-allowed" />
      <span className="text-right font-semibold tabular-nums" style={{ color }}>{value.toFixed(0)}%</span>
    </label>
  );
}

/** A block's parent bar, in its card header: how much the block counts next to the others (Guide: the formula). */
export function ParentBar({ label, value, disabled, onChange }: { label: string; value: number; disabled: boolean; onChange: (v: number) => void }) {
  return (
    <label className="flex shrink-0 items-center gap-2 rounded-md bg-[#EFF5FA] px-2 py-1 text-[11.5px] font-semibold text-[#005B96]"
      title="How much this block counts in the final score next to the other blocks. See Guide for the formula." data-parent-bar={label}>
      <span>Weight</span>
      <input type="range" min="0" max="100" step="1" value={value} disabled={disabled} aria-label={`${label} weight in the final score, percent`}
        onChange={(e) => onChange(Number(e.target.value))} style={{ accentColor: '#005B96' }} className="h-1 w-[120px] cursor-pointer disabled:cursor-not-allowed" />
      <span className="w-[34px] text-right tabular-nums">{value.toFixed(0)}%</span>
    </label>
  );
}

/** A small running total: green at 100%, red otherwise. `zeroOk`: 0% is allowed too (nothing counted), shown grey. */
export function MiniTotal({ label, total, zeroOk = false }: { label: string; total: number; zeroOk?: boolean }) {
  const ok = isHundred(total);
  const none = zeroOk && total === 0;
  return (
    <span data-share-total={total} title={ok ? 'Adds up to 100%' : none ? 'Nothing counted' : 'Must add up to 100%'}
      className={`whitespace-nowrap rounded px-1.5 py-0.5 text-[11.5px] font-semibold tabular-nums ${ok ? 'bg-emerald-50 text-emerald-700' : none ? 'bg-slate-100 text-slate-500' : 'bg-rose-50 text-rose-700'}`}>
      {label} {total.toFixed(0)}%{ok ? ' ✓' : none ? '' : ' (needs 100)'}
    </span>
  );
}

/** A running total, green at 100% and red otherwise (inside a connector's popup). */
export function Total({ label, total, zeroOk = false }: { label: string; total: number; zeroOk?: boolean }) {
  const ok = isHundred(total);
  const none = zeroOk && total === 0;
  const tone = ok ? 'border-emerald-200 bg-emerald-50' : none ? 'border-slate-200 bg-slate-50' : 'border-rose-200 bg-rose-50';
  return (
    <div className={`mt-2 flex items-center justify-between gap-3 rounded border p-2 ${tone}`} data-share-total={total}>
      <span className="text-xs text-slate-600">{label}</span>
      <span className={`text-[13px] font-bold ${ok ? 'text-emerald-700' : none ? 'text-slate-500' : 'text-rose-700'}`}>{total.toFixed(1)}% {ok ? '✓' : none ? '(nothing counted)' : '(must be 100%)'}</span>
    </div>
  );
}

/** One asset kind's main score as a card: every area with its %, the total, and Edit (a popup with the sliders and presets). */
export function MainCard({ group, main, setMain, data, canEdit, parent, setParent, parentEditable }:
  { group: 'internal' | 'external'; main: Main; setMain: (m: Main) => void; data: WeightsResponse; canEdit: boolean;
    parent: number; setParent: (v: number) => void; parentEditable: boolean }) {
  const [open, setOpen] = useState(false);
  const internal = group === 'internal';
  const vals: Record<string, number> = internal ? main.w : main.ew;
  const labels: Record<string, string> = internal ? DIM_LABEL : EASM_LABEL;
  const colors: Record<string, string> = internal ? DIM_COLOR : EASM_COLOR;
  const set = (dim: string, v: number) => setMain(internal ? { ...main, w: { ...main.w, [dim]: v }, preset: 'Custom' } : { ...main, ew: { ...main.ew, [dim]: v }, preset: 'Custom' });
  const applyPreset = (name: string) => {
    const p = data.presets[name];
    if (!p) return;
    setMain({
      w: { cis: p.cis, vuln: p.vuln, cia: p.cia, ctrl: p.ctrl, risk: p.risk },
      ew: p.easm_hygiene !== undefined ? { hygiene: p.easm_hygiene, exploit: p.easm_exploit, exposure: p.easm_exposure, business: p.easm_business } : main.ew,
      preset: name,
    });
  };
  const items = Object.keys(labels).map((k) => ({ key: k, label: labels[k], pct: vals[k], color: colors[k] }));
  return (
    <>
      <ParamCard data-main-group={group}
        title={internal ? 'Internal assets' : 'EASM (websites)'}
        parent={<ParentBar label={internal ? 'Internal assets' : 'EASM'} value={parent} disabled={!parentEditable} onChange={setParent} />}
        sub={internal ? `Servers, PCs and other internal assets · ${items.length} areas · preset: ${main.preset}` : `Websites found by EASM · ${items.length} areas · preset: ${main.preset}`}
        items={items} total={sum(vals)} onEdit={() => setOpen(true)} editLabel={canEdit ? 'Edit' : 'View'} />
      <AnimatedModal isOpen={open} onClose={() => setOpen(false)} size="xl" title={internal ? 'Internal assets: main score' : 'EASM (websites): main score'}
        subtitle="How much each area counts in the score. They must add up to 100%."
        footer={
          <div className="flex items-center justify-between gap-3">
            <span className="text-[11.5px] text-slate-500">Changes count once you press <b>Save</b> at the top of the page.</span>
            <button type="button" onClick={() => setOpen(false)} className="rounded-md px-3 py-1.5 text-[12.5px] font-semibold text-white" style={{ background: '#005B96' }}>Done</button>
          </div>
        }>
        <div className="space-y-3 p-4">
          <div className="flex flex-wrap items-center gap-1" role="group" aria-label="Presets">
            <span className="mr-1 text-[11.5px] text-slate-500">Presets:</span>
            {Object.keys(data.presets || {}).map((name) => (
              <button key={name} type="button" onClick={() => applyPreset(name)} disabled={!canEdit} aria-pressed={main.preset === name}
                className={`rounded-full border px-2 py-0.5 text-[11px] font-medium ${main.preset === name ? 'border-[#005B96] bg-[#EFF5FA] text-[#005B96]' : 'border-slate-300 bg-white text-slate-600 hover:bg-slate-50'} disabled:cursor-not-allowed disabled:opacity-50`}>
                {name}
              </button>
            ))}
          </div>
          <div className="space-y-2">
            {items.map((it) => <Slider key={it.key} label={it.label} color={it.color} value={it.pct} disabled={!canEdit} onChange={(v) => set(it.key, v)} />)}
          </div>
          <Total label="Total" total={sum(vals)} />
        </div>
      </AnimatedModal>
    </>
  );
}

export type ParamItem = { key: string; label: string; pct: number; color?: string; off?: boolean };

/** The card shape every scoring block uses: title, every parameter with its %, a total, an Edit button and optional extra row. */
export function ParamCard({ title, sub, items, total, onEdit, editLabel = 'Edit', extra, wide = false, parent, ...rest }:
  { title: string; sub: string; items: ParamItem[]; total?: number; onEdit: () => void; editLabel?: string; extra?: React.ReactNode; wide?: boolean;
    parent?: React.ReactNode } & Record<`data-${string}`, string>) {
  return (
    <section {...rest} className="flex min-w-0 flex-col rounded-xl border border-slate-200 bg-white">
      <header className="flex items-start gap-3 border-b border-slate-100 px-4 py-2.5">
        <div className="min-w-0 flex-1">
          <h3 className="text-[13.5px] font-semibold text-slate-900">{title}</h3>
          <p className="text-[11.5px] text-slate-500">{sub}</p>
        </div>
        {parent}
        <button type="button" onClick={onEdit} className="rounded-md border border-slate-300 bg-white px-2.5 py-1 text-[11.5px] font-semibold text-slate-700 hover:bg-slate-50">{editLabel}</button>
      </header>
      <ul className={`m-0 grid list-none gap-x-6 gap-y-1.5 px-4 py-2.5 ${wide ? 'sm:grid-cols-2 lg:grid-cols-3' : 'sm:grid-cols-2'}`}>
        {items.map((it) => (
          <li key={it.key} className={`min-w-0 ${it.off ? 'opacity-50' : ''}`} data-param={it.key}>
            <div className="flex items-baseline justify-between gap-2 text-[12px]">
              <span className="truncate text-slate-700" title={it.label}>{it.label}</span>
              <span className="shrink-0 font-semibold tabular-nums" style={{ color: it.off ? '#94a3b8' : it.color ?? '#005B96' }}>{it.off ? 'off' : `${it.pct.toFixed(0)}%`}</span>
            </div>
            <div className="mt-0.5 h-1 rounded-full bg-slate-100">
              <div className="h-1 rounded-full" style={{ width: `${it.off ? 0 : Math.min(100, it.pct)}%`, background: it.color ?? '#005B96' }} />
            </div>
          </li>
        ))}
      </ul>
      {total !== undefined ? (
        <div className="flex items-center gap-2 px-4 pb-2 text-[11px] text-slate-500" data-fields-total>
          <MiniTotal label="Fields" total={total} zeroOk /> <span>the fields above share this card&apos;s weight</span>
        </div>
      ) : null}
      {extra ? <div className="mt-auto border-t border-slate-100 px-4 py-2">{extra}</div> : null}
    </section>
  );
}
