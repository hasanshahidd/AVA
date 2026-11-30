'use client';

/**
 * Risk Posture → "Connector telemetry" tile: hosts measured / stale / not measured, coverage by source,
 * and the factors that add the most risk. Every number is counted with applyTelemetryFilters /
 * applyRecordFilters from the same rows its drill opens (number = drawer total), under the page cross-filter.
 */
import { useQuery } from '@tanstack/react-query';
import { Radio } from 'lucide-react';
import { Drill, TileMenu, merge, usePageFilters, type Filters } from '@/components/interactive';
import { loadRisk } from '@/lib/interactive/entities/riskAssets';
import { applyRecordFilters, applyTelemetryFilters } from '@/lib/interactive/entities/telemetry';
import { loadTelemetry, TEL_STATE, TEL_STATES } from '@/lib/interactive/telemetry';
import { Card, Empty, Eyebrow, Loading, nfmt } from '../../dashboard/_components/kit';

export default function TelemetryCard() {
  const pf = usePageFilters();
  const q = useQuery({ queryKey: ['risk-posture.telemetry'], queryFn: loadTelemetry, staleTime: 30_000 });
  const risk = useQuery({ queryKey: ['risk-posture.telemetry.risk'], queryFn: () => loadRisk(), enabled: pf.active, staleTime: 30_000 });
  const s = q.data;
  const n = (datum: Filters) => (s ? applyTelemetryFilters(s.assets, merge(pf.filters, datum), risk.data ?? []).length : 0);
  const inScope = s ? new Set(applyTelemetryFilters(s.assets, pf.filters, risk.data ?? []).map((a) => a.id)) : new Set<number>();
  const hosts = inScope.size;

  return (
    <Card className="lg:col-span-2" title="Connector telemetry" sub="Hosts measured by connected platforms, and what their telemetry adds to risk"
      menu={<TileMenu entity="telemetryAssets" filters={{}} title="Hosts by connector telemetry" />}>
      {q.isLoading ? <Loading rows={3} /> : q.isError || !s ? (
        <Empty icon={<Radio size={16} />} title="Telemetry didn't load" body="The scoring service didn't respond. Try again in a moment." />
      ) : (
        <div className="grid flex-1 grid-cols-1 gap-4 lg:grid-cols-[220px_minmax(0,1.5fr)_minmax(0,1fr)]">
          {/* hosts by telemetry state */}
          <div className="flex flex-col gap-2">
            <Eyebrow>Hosts by telemetry state</Eyebrow>
            {TEL_STATES.map((st) => (
              <Drill key={st} entity="telemetryAssets" filters={{ state: st }} count={n({ state: st })} label={`Hosts with telemetry ${TEL_STATE[st].label.toLowerCase()}`} variant="cell" as="div"
                className="flex items-center gap-2 rounded-[10px] border border-[#E7EBF0] bg-[#F8FAFC] px-3 py-2">
                <i aria-hidden className="h-[8px] w-[8px] rounded-full" style={{ background: TEL_STATE[st].c }} />
                <span className="flex-1 text-[12px] text-[#334155]">{TEL_STATE[st].label}</span>
                <b className="text-[17px] tabular-nums text-[#0F172A]">{nfmt(n({ state: st }))}</b>
              </Drill>
            ))}
            <p className="m-0 text-[10.5px] leading-[1.45] text-[#94A3B8]">of {nfmt(hosts)} scored hosts. Stale telemetry is shown but not counted; not measured is never treated as safe.</p>
          </div>

          {/* coverage by source */}
          <div className="min-w-0">
            <Eyebrow>Coverage by source · hosts</Eyebrow>
            <table className="mt-1.5 w-full border-collapse text-[12px]">
              <thead>
                <tr className="text-left text-[10.5px] text-[#64748B]">
                  <th className="py-1 pr-2 font-medium">Source</th>
                  {TEL_STATES.map((st) => <th key={st} className="w-[74px] py-1 text-right font-medium">{TEL_STATE[st].label}</th>)}
                  <th className="w-[150px] py-1 pl-3 text-right font-medium">Records on a scored host</th>
                </tr>
              </thead>
              <tbody>
                {s.categories.map((c) => {
                  const recs = applyRecordFilters(s.records, { source: c.key });
                  // on a scored host; under a page filter: on one of the filtered hosts (the drill carries them)
                  const matched = recs.filter((r) => (pf.active ? r.asset_id != null && inScope.has(r.asset_id) : r.scored)).length;
                  const names = c.connections.map((x) => c.providers.find((p) => p.provider === x.provider)?.label ?? x.provider);
                  return (
                    <tr key={c.key} className="border-t border-[#F0F3F5]" style={{ opacity: c.enabled ? 1 : 0.55 }}>
                      <td className="py-[5px] pr-2">
                        <span className="block truncate font-medium text-[#0F172A]">{c.label}{!c.enabled && <span className="ml-1.5 rounded bg-[#F1F5F9] px-1 text-[9.5px] font-semibold uppercase text-[#64748B]">off</span>}</span>
                        <span className="block truncate text-[10.5px] text-[#94A3B8]" title={names.join(', ')}>
                          {names.length ? `${Array.from(new Set(names)).join(', ')} · fresh for ${c.fresh_days} days` : `not connected · ${c.providers.length} provider${c.providers.length === 1 ? '' : 's'} available`}
                        </span>
                      </td>
                      {TEL_STATES.map((st) => (
                        <td key={st} className="py-[5px] text-right">
                          <Drill entity="telemetryAssets" filters={{ source: c.key, state: st }} count={n({ source: c.key, state: st })} label={`${c.label}: hosts ${TEL_STATE[st].label.toLowerCase()}`} variant="text"
                            className="font-semibold tabular-nums" style={{ color: st === 'not_measured' || !n({ source: c.key, state: st }) ? '#94A3B8' : TEL_STATE[st].ink }}>{nfmt(n({ source: c.key, state: st }))}</Drill>
                        </td>
                      ))}
                      <td className="py-[5px] pl-3 text-right text-[#64748B]">
                        {recs.length === 0 ? <span className="text-[#94A3B8]">no records</span> : (
                          <>
                            <Drill entity="telemetryRecords" scope="none" filters={{ source: c.key, scored: '1', ...(pf.active ? { asset: Array.from(inScope).join(',') || 'none' } : {}) }} count={matched}
                              label={`${c.label} records on a scored host`} variant="text" className="font-semibold tabular-nums text-[#0F172A]">{nfmt(matched)}</Drill>
                            {' of '}
                            <Drill entity="telemetryRecords" scope="none" filters={{ source: c.key }} count={recs.length} label={`All ${c.label} records`} variant="text" className="font-semibold tabular-nums text-[#0F172A]">{nfmt(recs.length)}</Drill>
                          </>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          {/* top drivers */}
          <div className="min-w-0">
            <Eyebrow>Top telemetry drivers · hosts affected</Eyebrow>
            {s.drivers.filter((d) => n({ factor: d.key }) > 0).length === 0 ? (
              <p className="m-0 mt-2 text-[11.5px] leading-[1.5] text-[#64748B]">No connector telemetry is adding risk{pf.active ? ' to the filtered hosts' : ''}. Connect an EDR, SIEM, identity, pentest or CMDB platform to measure it.</p>
            ) : (
              <ul className="m-0 mt-1.5 flex list-none flex-col gap-[3px] p-0">
                {s.drivers.filter((d) => n({ factor: d.key }) > 0).slice(0, 6).map((d) => (
                  <Drill key={d.key} as="li" variant="row" entity="telemetryAssets" filters={{ factor: d.key }} count={n({ factor: d.key })}
                    label={`${d.label}: hosts where it adds risk`} title={`Hosts where "${d.label}" (${d.category_label}) adds risk`} className="flex items-center gap-2.5 py-[4px] text-[12px]">
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-[#334155]">{d.label}</span>
                      <span className="block truncate text-[10.5px] text-[#94A3B8]">{d.category_label} · avg {d.avg_points} of 100 telemetry points</span>
                    </span>
                    <span className="relative block h-[8px] w-[70px] shrink-0 rounded-[4px] bg-[#EEF1F5]"><i className="absolute inset-y-0 left-0 block rounded-[4px] bg-[#005B96]" style={{ width: `${Math.min(100, d.avg_points)}%` }} /></span>
                    <b className="w-[26px] shrink-0 text-right font-semibold tabular-nums text-[#0F172A]">{nfmt(n({ factor: d.key }))}</b>
                  </Drill>
                ))}
              </ul>
            )}
          </div>
        </div>
      )}
    </Card>
  );
}
