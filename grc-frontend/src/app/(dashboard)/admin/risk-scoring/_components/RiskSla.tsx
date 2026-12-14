'use client';

/**
 * "SLA" tab: how many days an asset may stay at a risk level (or worse) before it is overdue
 * (GET/PUT /risk-posture/sla, Administrator only, audited; backend risk_posture/risk_sla.py).
 * Overdue assets are flagged on Risk Posture ("Where to act first").
 */
import apiClient from '@/lib/api';
import { BAND, Pill } from '../../../dashboard/_components/kit';
import { Box } from '../../ai-guardrails/_box';

export type SlaLevel = 'severe' | 'elevated' | 'watch';
export type SlaCfg = { enabled: boolean; days: Record<SlaLevel, number | null> };
export const slaApi = {
  get: () => apiClient.get('/risk-posture/sla').then((r) => r.data as { config: SlaCfg; defaults: SlaCfg; is_custom: boolean; can_edit: boolean }),
  save: (config: SlaCfg) => apiClient.put('/risk-posture/sla', { config }).then((r) => r.data as { config: SlaCfg }),
};

const LEVELS: { key: SlaLevel; range: string }[] = [
  { key: 'severe', range: 'score 75–100' }, { key: 'elevated', range: 'score 50–74' }, { key: 'watch', range: 'score 25–49' },
];
const MAX_DAYS = 3650;

/** What blocks Save on this tab. */
export const slaProblems = (c: SlaCfg): string[] =>
  LEVELS.filter(({ key }) => { const d = c.days[key]; return d !== null && (!Number.isInteger(d) || d < 1 || d > MAX_DAYS); })
    .map(({ key }) => `SLA: days for ${BAND[key].label} must be a whole number from 1 to ${MAX_DAYS}`);

export default function RiskSla({ cfg, setCfg, defaults, editable }: { cfg: SlaCfg; setCfg: (c: SlaCfg) => void; defaults: SlaCfg; editable: boolean }) {
  const setDays = (k: SlaLevel, v: number | null) => setCfg({ ...cfg, days: { ...cfg.days, [k]: v } });
  return (
    <Box title="Risk-level SLA" sub="How long an asset may stay at a risk level before it is overdue" data-risk-sla=""
      right={editable ? <button type="button" onClick={() => setCfg(defaults)} title="Puts the SLA back to CAIVA's defaults. Nothing changes until you press Save."
        className="rounded-md border border-slate-300 bg-white px-2.5 py-1 text-[11.5px] font-medium text-slate-700 hover:bg-slate-50">Reset SLA</button> : undefined}>
      <div className="space-y-3 p-4">
        <label className="flex items-center gap-2 text-[12.5px] font-semibold text-slate-800">
          <input type="checkbox" checked={cfg.enabled} disabled={!editable} onChange={(e) => setCfg({ ...cfg, enabled: e.target.checked })} />
          Track the risk-level SLA
        </label>
        <div className="overflow-hidden rounded-lg border border-slate-200">
          <table className="w-full border-collapse text-[12.5px]">
            <thead>
              <tr className="bg-slate-50 text-left text-[11px] text-slate-500">
                <th className="px-3 py-2 font-medium">Risk level</th><th className="px-3 py-2 font-medium">Means</th>
                <th className="px-3 py-2 font-medium">Must be brought down within</th>
              </tr>
            </thead>
            <tbody>
              {LEVELS.map(({ key, range }) => {
                const d = cfg.days[key];
                return (
                  <tr key={key} data-sla-level={key} className="border-t border-slate-100">
                    <td className="px-3 py-2"><Pill tone={BAND[key]} /> <span className="ml-1 text-[11px] text-slate-400">{range}</span></td>
                    <td className="px-3 py-2 text-slate-600">{BAND[key].desc}</td>
                    <td className="px-3 py-2">
                      <span className="flex flex-wrap items-center gap-3">
                        <span className="flex items-center gap-1.5">
                          <input type="number" min={1} max={MAX_DAYS} step={1} value={d ?? ''} disabled={!editable || !cfg.enabled || d === null}
                            aria-label={`Days allowed at ${BAND[key].label}`} onChange={(e) => setDays(key, e.target.value === '' ? 0 : Number(e.target.value))}
                            className="w-[76px] rounded border border-slate-300 px-2 py-1 text-right tabular-nums disabled:bg-slate-50 disabled:text-slate-400" />
                          <span className="text-slate-600">days</span>
                        </span>
                        <label className="flex items-center gap-1.5 text-[11.5px] text-slate-500">
                          <input type="checkbox" checked={d === null} disabled={!editable || !cfg.enabled}
                            onChange={(e) => setDays(key, e.target.checked ? null : (defaults.days[key] ?? 30))} />
                          No deadline
                        </label>
                      </span>
                    </td>
                  </tr>
                );
              })}
              <tr className="border-t border-slate-100">
                <td className="px-3 py-2"><Pill tone={BAND.contained} /> <span className="ml-1 text-[11px] text-slate-400">score 0–24</span></td>
                <td className="px-3 py-2 text-slate-600">{BAND.contained.desc}</td>
                <td className="px-3 py-2 text-slate-400">No deadline</td>
              </tr>
            </tbody>
          </table>
        </div>
        <p className="m-0 rounded-lg border border-slate-200 bg-slate-50 p-2.5 text-[11.5px] leading-[1.5] text-slate-600">
          <b>How the clock works:</b> it starts on the first day an asset reaches a level (or worse) and stops when its score drops below that level.
          An asset that gets worse keeps its first day. Example: Severe with 7 days → an asset Severe since Monday is overdue from the next Tuesday.
          Overdue assets are flagged on Risk Posture under &quot;Where to act first&quot;. This covers internal assets and websites alike.
        </p>
      </div>
    </Box>
  );
}
