'use client';

/**
 * "Main score": the per-tenant dimension weights (GET/PUT /risk-posture/weights), moved from the old
 * Tune risk weights popup. Internal and external assets use separate dimensions; each group must total 100%.
 * Each tab of the page shows one group (`group`); the presets set both.
 */
import { Box } from '../../ai-guardrails/_box';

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
// External (EASM) dimensions: external assets are graded by the outside-in model, which uses these four instead of the internal five.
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
/** The group whose total is off, for the tab marker. */
export const mainGroupOk = (m: Main, group: 'internal' | 'external') => isHundred(sum(group === 'internal' ? m.w : m.ew));

function Slider({ label, color, value, disabled, onChange }: { label: string; color: string; value: number; disabled: boolean; onChange: (v: number) => void }) {
  return (
    <div className="mb-2.5">
      <div className="mb-1 flex justify-between text-xs font-medium text-slate-700">
        <span>{label}</span>
        <span style={{ color }} className="font-semibold">{value.toFixed(0)}%</span>
      </div>
      <input type="range" min="0" max="100" step="1" value={value} disabled={disabled} aria-label={`${label} weight, percent`}
        onChange={(e) => onChange(Number(e.target.value))} style={{ accentColor: color, width: '100%' }} className="cursor-pointer disabled:cursor-not-allowed" />
    </div>
  );
}

/** A running total, green at 100% and red otherwise. `zeroOk`: 0% is allowed too (nothing counted), shown grey. */
export function Total({ label, total, zeroOk = false }: { label: string; total: number; zeroOk?: boolean }) {
  const ok = isHundred(total);
  const none = zeroOk && total === 0;
  const tone = ok ? 'border-emerald-200 bg-emerald-50' : none ? 'border-slate-200 bg-slate-50' : 'border-rose-200 bg-rose-50';
  return (
    <div className={`mt-2 flex items-center justify-between gap-3 rounded border p-2.5 ${tone}`} data-share-total={total}>
      <span className="text-xs text-slate-600">{label}</span>
      <span className={`text-sm font-bold ${ok ? 'text-emerald-700' : none ? 'text-slate-500' : 'text-rose-700'}`}>{total.toFixed(1)}% {ok ? '✓' : none ? '— nothing counted' : '— must equal 100%'}</span>
    </div>
  );
}

export default function MainScore({ main, setMain, data, canEdit, group }:
  { main: Main; setMain: (m: Main) => void; data: WeightsResponse; canEdit: boolean; group: 'internal' | 'external' }) {
  const applyPreset = (name: string) => {
    const p = data.presets[name];
    if (!p) return;
    setMain({
      w: { cis: p.cis, vuln: p.vuln, cia: p.cia, ctrl: p.ctrl, risk: p.risk },
      ew: p.easm_hygiene !== undefined ? { hygiene: p.easm_hygiene, exploit: p.easm_exploit, exposure: p.easm_exposure, business: p.easm_business } : main.ew,
      preset: name,
    });
  };
  const sub = data.updated_at ? `How much each dimension drives the composite score · last changed ${new Date(data.updated_at).toLocaleString()}` : 'How much each dimension drives the composite score';
  return (
    <Box title="Main score" sub={sub} data-risk-main-score="">
      <div className="p-4">
        <div className="mb-4 flex flex-wrap items-center gap-1.5" role="group" aria-label="Quick presets">
          <span className="mr-1 text-[11px] font-semibold text-slate-700">Quick presets</span>
          {Object.keys(data.presets || {}).map((name) => (
            <button key={name} type="button" onClick={() => applyPreset(name)} disabled={!canEdit} aria-pressed={main.preset === name}
              className={`rounded-full border px-2.5 py-1 text-[11px] font-medium ${main.preset === name ? 'border-primary-300 bg-primary-100 text-primary-800' : 'border-slate-300 bg-white text-slate-700 hover:bg-slate-50'} disabled:cursor-not-allowed disabled:opacity-50`}>
              {name}
            </button>
          ))}
        </div>
        <div className="rounded-lg border border-slate-200 p-3">
          <div className="mb-2 text-[11px] font-semibold uppercase tracking-wide text-slate-500">
            {group === 'internal' ? 'Internal assets · 5 dimensions' : 'External assets (websites, EASM) · 4 dimensions'}
          </div>
          <div className="grid gap-x-8 md:grid-cols-2">
            {group === 'internal'
              ? (Object.keys(DIM_LABEL) as (keyof Internal)[]).map((dim) => (
                <Slider key={dim} label={DIM_LABEL[dim]} color={DIM_COLOR[dim]} value={main.w[dim]} disabled={!canEdit}
                  onChange={(v) => setMain({ ...main, w: { ...main.w, [dim]: v }, preset: 'Custom' })} />
              ))
              : (Object.keys(EASM_LABEL) as (keyof External)[]).map((dim) => (
                <Slider key={dim} label={EASM_LABEL[dim]} color={EASM_COLOR[dim]} value={main.ew[dim]} disabled={!canEdit}
                  onChange={(v) => setMain({ ...main, ew: { ...main.ew, [dim]: v }, preset: 'Custom' })} />
              ))}
          </div>
          <Total label={group === 'internal' ? 'Internal total' : 'External total'} total={sum(group === 'internal' ? main.w : main.ew)} />
        </div>
      </div>
    </Box>
  );
}
