'use client';

/** "Final score per asset": real assets with the edited settings: main score, connector score, what connector data adds, the
    final score and the change from the saved settings, and what each connector adds. */
import { useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { groupByConnector, telemetryApi, type TelConfig, type TelGroup } from '@/lib/interactive/telemetry';
import { Box, DENSE } from '../../ai-guardrails/_box';

export default function Preview({ cfg, dirty, group }: { cfg: TelConfig; dirty: boolean; group: TelGroup }) {
  // debounce the edited config before asking for a preview
  const [debounced, setDebounced] = useState<TelConfig>(cfg);
  useEffect(() => { const t = setTimeout(() => setDebounced(cfg), 400); return () => clearTimeout(t); }, [cfg]);
  const preview = useQuery({
    queryKey: ['risk-telemetry.preview', group, debounced],
    queryFn: () => telemetryApi.preview(debounced, group),
    staleTime: 0, placeholderData: (prev) => prev,
  });
  const rows = preview.data?.assets ?? [];
  const status = preview.isFetching ? 'computing…' : dirty ? 'with your unsaved changes' : 'with the saved settings';

  return (
    <Box title={group === 'external' ? 'Final score per website' : 'Final score per internal asset'}
      sub={`${rows.length} ${group === 'external' ? 'website' : 'asset'}${rows.length === 1 ? '' : 's'} carrying the most connector data · ${status}`} data-telemetry-preview="">
      {preview.isError ? <p className="m-0 p-4 text-[12px] text-rose-700">Preview unavailable.</p> : (
        <div className="overflow-x-auto px-4 py-2">
          <table className={`w-full table-fixed border-collapse text-[11.5px] ${DENSE}`}>
            <thead>
              <tr className="text-left text-[10.5px] text-slate-500">
                <th className="font-medium">Asset</th>
                <th className="w-[84px] text-right font-medium">Main score</th>
                <th className="w-[96px] text-right font-medium">Connector score</th>
                <th className="w-[96px] text-right font-medium">Connector adds</th>
                <th className="w-[84px] text-right font-medium">Final score</th>
                <th className="w-[104px] text-right font-medium">Change vs saved</th>
              </tr>
            </thead>
            <tbody>
              {rows.flatMap((a) => [
                <tr key={a.id} data-preview-row={a.id} className="border-t border-slate-200">
                  <td className="truncate text-slate-800" title={a.name}>{a.name}<span className="ml-1.5 text-[10px] text-slate-400">{a.is_external ? 'website' : 'internal'}</span></td>
                  <td className="text-right tabular-nums text-slate-700">{a.base_score ?? '—'}</td>
                  <td className="text-right tabular-nums text-slate-700">{a.proposed.connector_score ?? <span className="text-slate-400">no connector data</span>}</td>
                  <td className="text-right tabular-nums text-slate-700">{a.proposed.telemetry_points ? `+${a.proposed.telemetry_points}` : '0'}</td>
                  <td className="text-right font-semibold tabular-nums text-slate-900">{a.proposed.score ?? '—'}</td>
                  <td className={`text-right font-semibold tabular-nums ${!a.delta ? 'text-slate-400' : a.delta > 0 ? 'text-rose-700' : 'text-emerald-700'}`}>{a.delta == null ? '—' : a.delta === 0 ? '0' : `${a.delta > 0 ? '+' : ''}${a.delta}`}</td>
                </tr>,
                ...groupByConnector(a.proposed.factors ?? []).map((g) => (
                  <tr key={`${a.id}:${g.label}`} data-preview-connector={g.label}>
                    <td colSpan={6} className="pl-3 text-[10.5px] text-slate-500">
                      <b className="font-semibold text-slate-700">{g.label}</b> +{g.points} pts ·{' '}
                      {g.factors.map((f) => `${f.short} ${f.value ?? ''} (risk ${Math.round((f.score ?? 0) * 100)}%, share ${f.share}%)`).join(' · ')}
                    </td>
                  </tr>
                )),
              ])}
              {!rows.length && !preview.isFetching ? <tr><td colSpan={6} className="py-3 text-center text-slate-400">No asset carries connector data yet.</td></tr> : null}
            </tbody>
          </table>
        </div>
      )}
    </Box>
  );
}
