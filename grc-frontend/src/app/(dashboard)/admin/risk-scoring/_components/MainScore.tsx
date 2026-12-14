'use client';

/**
 * "Main score": the per-tenant dimension weights (GET/PUT /risk-posture/weights). One compact card: the 5 internal
 * dimensions on the left, the 4 website (EASM) dimensions on the right; each side must total 100%. Presets set both.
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

export default function MainScore({ main, setMain, data, canEdit }: { main: Main; setMain: (m: Main) => void; data: WeightsResponse; canEdit: boolean }) {
  const applyPreset = (name: string) => {
    const p = data.presets[name];
    if (!p) return;
    setMain({
      w: { cis: p.cis, vuln: p.vuln, cia: p.cia, ctrl: p.ctrl, risk: p.risk },
      ew: p.easm_hygiene !== undefined ? { hygiene: p.easm_hygiene, exploit: p.easm_exploit, exposure: p.easm_exposure, business: p.easm_business } : main.ew,
      preset: name,
    });
  };
  const sub = `How much each area counts in an asset's score${data.updated_at ? ` · last changed ${new Date(data.updated_at).toLocaleString()}` : ''}`;
  const presets = (
    <div className="flex flex-wrap items-center gap-1" role="group" aria-label="Presets">
      {Object.keys(data.presets || {}).map((name) => (
        <button key={name} type="button" onClick={() => applyPreset(name)} disabled={!canEdit} aria-pressed={main.preset === name}
          className={`rounded-full border px-2 py-0.5 text-[11px] font-medium ${main.preset === name ? 'border-[#005B96] bg-[#EFF5FA] text-[#005B96]' : 'border-slate-300 bg-white text-slate-600 hover:bg-slate-50'} disabled:cursor-not-allowed disabled:opacity-50`}>
          {name}
        </button>
      ))}
    </div>
  );
  const head = 'mb-1 flex items-center justify-between gap-2 text-[12px] font-semibold text-slate-800';
  return (
    <Box title="Main score" sub={sub} right={presets} data-risk-main-score="">
      <div className="grid gap-x-10 gap-y-3 px-4 py-3 lg:grid-cols-2">
        <div className="min-w-0 space-y-1.5" data-main-group="internal">
          <div className={head}><span>Internal assets</span><MiniTotal label="Total" total={sum(main.w)} /></div>
          {(Object.keys(DIM_LABEL) as (keyof Internal)[]).map((dim) => (
            <Slider key={dim} label={DIM_LABEL[dim]} color={DIM_COLOR[dim]} value={main.w[dim]} disabled={!canEdit}
              onChange={(v) => setMain({ ...main, w: { ...main.w, [dim]: v }, preset: 'Custom' })} />
          ))}
        </div>
        <div className="min-w-0 space-y-1.5" data-main-group="external">
          <div className={head}><span>Websites</span><MiniTotal label="Total" total={sum(main.ew)} /></div>
          {(Object.keys(EASM_LABEL) as (keyof External)[]).map((dim) => (
            <Slider key={dim} label={EASM_LABEL[dim]} color={EASM_COLOR[dim]} value={main.ew[dim]} disabled={!canEdit}
              onChange={(v) => setMain({ ...main, ew: { ...main.ew, [dim]: v }, preset: 'Custom' })} />
          ))}
        </div>
      </div>
    </Box>
  );
}
