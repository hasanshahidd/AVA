'use client';

/**
 * "Connector telemetry" section of the Tune risk weights panel: the dimension's weight, each source
 * category (on/off, weight, freshness window), the factors inside it, and a live preview of real asset
 * scores with the saved vs the edited weights. Saves to PUT /risk-posture/telemetry/config (audited,
 * Administrator only on the server; `canEdit` mirrors the panel's own permission).
 */
import { useEffect, useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { useToast } from '@/components/ui/ToastProvider';
import { bustTelemetry, telemetryApi, type TelConfig } from '@/lib/interactive/telemetry';

const num = 'w-[58px] rounded border border-slate-300 px-1.5 py-0.5 text-right text-[11.5px] tabular-nums disabled:bg-slate-50 disabled:text-slate-400';
const clamp = (v: string, lo: number, hi: number) => Math.min(hi, Math.max(lo, Math.round(Number(v) || 0)));

export default function TelemetrySettings({ canEdit }: { canEdit: boolean }) {
  const qc = useQueryClient();
  const toast = useToast();
  const q = useQuery({ queryKey: ['risk-telemetry.config'], queryFn: telemetryApi.config });
  const [cfg, setCfg] = useState<TelConfig | null>(null);
  const [open, setOpen] = useState<Record<string, boolean>>({});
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
  const setCat = (ck: string, patch: Partial<TelConfig['categories'][string]>) => setCfg({ ...cfg, categories: { ...cfg.categories, [ck]: { ...cfg.categories[ck], ...patch } } });
  const setFac = (ck: string, fk: string, patch: Partial<{ enabled: boolean; weight: number }>) =>
    setCat(ck, { factors: { ...cfg.categories[ck].factors, [fk]: { ...cfg.categories[ck].factors[fk], ...patch } } });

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

      <p className="mb-1.5 text-[10.5px] leading-[1.45] text-slate-500">Weights are independent strengths (0–100), not shares of a total: raising one never lowers another source&apos;s effect, and it only moves assets that source measures.</p>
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
            return [
              <tr key={ck} data-tel-cat={ck} className="border-t border-slate-200">
                <td className="overflow-hidden py-1.5">
                  <button type="button" onClick={() => setOpen({ ...open, [ck]: !isOpen })} aria-expanded={isOpen} className="flex items-center gap-1 border-0 bg-transparent p-0 text-left font-semibold text-slate-800">
                    {isOpen ? <ChevronDown size={13} aria-hidden /> : <ChevronRight size={13} aria-hidden />}{c.label}
                    <span className="font-normal text-slate-400">· {Object.keys(c.factors).length} factor{Object.keys(c.factors).length === 1 ? '' : 's'}</span>
                  </button>
                  <span className="block truncate pl-[17px] text-[10px] text-slate-400" title={(c.providers ?? []).map((p) => p.label).join(', ')}>
                    {ck === 'easm_source' ? 'External assets already score TLS and transport: switching this on counts them twice' : (c.providers ?? []).map((p) => p.label).join(', ') || 'no provider registered'}
                  </span>
                </td>
                <td className="text-center"><input type="checkbox" checked={cc.enabled} disabled={!editable} onChange={(e) => setCat(ck, { enabled: e.target.checked })} aria-label={`${c.label} on`} /></td>
                <td className="text-right"><input type="number" min={0} max={100} value={cc.weight} disabled={!editable || !cc.enabled} onChange={(e) => setCat(ck, { weight: clamp(e.target.value, 0, 100) })} className={num} aria-label={`${c.label} weight`} /></td>
                <td className="text-right"><input type="number" min={1} max={365} value={cc.fresh_days} disabled={!editable || !cc.enabled} onChange={(e) => setCat(ck, { fresh_days: clamp(e.target.value, 1, 365) })} className={num} aria-label={`${c.label} freshness window in days`} /></td>
              </tr>,
              ...(isOpen ? Object.entries(c.factors).map(([fk, f]) => (
                <tr key={`${ck}.${fk}`} data-tel-factor-cfg={`${ck}.${fk}`} className="bg-slate-50">
                  <td className="py-1 pl-[17px] text-slate-700">{f.label}<span className="block text-[10px] text-slate-400">{f.points}</span></td>
                  <td className="text-center"><input type="checkbox" checked={cc.factors[fk].enabled} disabled={!editable || !cc.enabled} onChange={(e) => setFac(ck, fk, { enabled: e.target.checked })} aria-label={`${f.label} on`} /></td>
                  <td className="text-right"><input type="number" min={0} max={100} value={cc.factors[fk].weight} disabled={!editable || !cc.enabled || !cc.factors[fk].enabled} onChange={(e) => setFac(ck, fk, { weight: clamp(e.target.value, 0, 100) })} className={num} aria-label={`${f.label} weight`} /></td>
                  <td />
                </tr>
              )) : []),
            ];
          })}
        </tbody>
      </table>

      {/* live preview: real assets, saved weights vs the edited ones */}
      <div data-telemetry-preview className="mt-3 rounded border border-slate-200 bg-slate-50 p-2.5">
        <div className="mb-1 flex items-center text-[11px] font-semibold text-slate-700">
          <span className="flex-1">Preview · {preview.data?.assets.length ?? 0} asset{preview.data?.assets.length === 1 ? '' : 's'} carrying the most telemetry</span>
          <span className="font-normal text-slate-400">{preview.isFetching ? 'computing…' : dirty ? 'not saved yet' : 'saved weights'}</span>
        </div>
        {preview.isError ? <p className="m-0 text-[11px] text-rose-700">Preview unavailable.</p> : (
          <table className="w-full table-fixed border-collapse text-[11.5px]">
            <thead><tr className="text-left text-[10.5px] text-slate-500"><th className="py-0.5 font-medium">Asset</th><th className="w-[70px] text-right font-medium">Current</th><th className="w-[70px] text-right font-medium">New</th><th className="w-[60px] text-right font-medium">Change</th></tr></thead>
            <tbody>
              {(preview.data?.assets ?? []).map((a) => (
                <tr key={a.id} data-preview-row={a.id} className="border-t border-slate-200">
                  <td className="truncate py-1 text-slate-800" title={a.name}>{a.name}<span className="ml-1.5 text-[10px] text-slate-400">telemetry {a.telemetry_state.replace('_', ' ')}</span></td>
                  <td className="text-right tabular-nums text-slate-700">{a.current.score ?? '—'}</td>
                  <td className="text-right font-semibold tabular-nums text-slate-900">{a.proposed.score ?? '—'}</td>
                  <td className={`text-right font-semibold tabular-nums ${!a.delta ? 'text-slate-400' : a.delta > 0 ? 'text-rose-700' : 'text-emerald-700'}`}>{a.delta == null ? '—' : a.delta === 0 ? '0' : `${a.delta > 0 ? '+' : ''}${a.delta}`}</td>
                </tr>
              ))}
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
