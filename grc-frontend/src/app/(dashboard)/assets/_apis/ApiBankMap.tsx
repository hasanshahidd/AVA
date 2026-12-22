'use client';

/*
 * Bank API map: who calls (channels, left) -> the API gateway (middle) -> what the APIs do (domains, right),
 * each box with its API count and open findings; a click filters the catalogue table. Plain boxes, no chart
 * library. Data: GET /api-security/map (via useCategorised).
 */
import { ArrowRight, Loader2 } from 'lucide-react';
import type { MapGroup, useCategorised } from './apiCategories';

type Ctl = ReturnType<typeof useCategorised>;

function Box({ g, active, onClick }: { g: MapGroup; active: boolean; onClick: () => void }) {
  return (
    <button type="button" onClick={onClick} aria-pressed={active} data-map-box={g.key}
      className={`flex w-full cursor-pointer items-center justify-between gap-2 rounded-[9px] border px-2.5 py-1.5 text-left text-[12px] ${active ? 'border-[#005B96] bg-[#EFF5FA]' : 'border-[#E2E5EC] bg-white hover:border-[#9FB8CC]'} ${g.count ? 'text-[#0F172A]' : 'text-[#94A3B8]'}`}>
      <span className="font-semibold">{g.label}</span>
      <span className="whitespace-nowrap tabular-nums text-[11px]">{g.count} API{g.count === 1 ? '' : 's'}
        {g.open_findings > 0 && <span className="ml-1.5 font-semibold text-[#B23A3A]">{g.open_findings} open</span>}</span>
    </button>
  );
}

export default function ApiBankMap({ ctl }: { ctl: Ctl }) {
  const m = ctl.map.data;
  if (ctl.map.isLoading) return <div className="flex items-center gap-2 py-4 text-[12px] text-[#64748B]"><Loader2 className="h-4 w-4 animate-spin" />Drawing the bank API map…</div>;
  if (!m) return <div className="py-4 text-[12px] text-[#B23A3A]">The bank API map could not be loaded.</div>;
  const f = ctl.filters;
  const toggle = (cur: string, set: (v: string | null) => void, key: string) => set(cur === key ? null : key);
  const channels = m.channels.filter((g) => g.count || g.key !== 'unknown');
  const domains = [...m.domains].sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
  return (
    <div className="grid grid-cols-[minmax(170px,1fr)_28px_minmax(150px,0.8fr)_28px_minmax(260px,2fr)] items-center gap-1 rounded-[10px] border border-[#E2E5EC] bg-[#F8FAFC] p-3" data-bank-api-map>
      <div className="flex flex-col gap-1.5">
        <h4 className="m-0 text-[10.5px] font-semibold uppercase tracking-[.05em] text-[#64748B]">Who calls (channel)</h4>
        {channels.map((g) => <Box key={g.key} g={g} active={f.channel === g.key} onClick={() => toggle(f.channel, ctl.set.channel, g.key)} />)}
      </div>
      <ArrowRight className="h-4 w-4 justify-self-center text-[#94A3B8]" aria-hidden />
      <div className="flex flex-col gap-1.5 self-center rounded-[10px] border-2 border-dashed border-[#9FB8CC] bg-white p-2.5 text-center" data-map-gateway>
        <span className="text-[12.5px] font-semibold text-[#0F172A]">API gateway</span>
        <span className="text-[11.5px] text-[#475569]">{m.gateway.count} of {m.apis.length} API{m.apis.length === 1 ? '' : 's'} behind a gateway</span>
        {m.gateway.names.length > 0 && <span className="text-[11px] text-[#64748B]">{m.gateway.names.join(', ')}</span>}
        {m.gateway.open_findings > 0 && <span className="text-[11px] font-semibold text-[#B23A3A]">{m.gateway.open_findings} open findings</span>}
        <span className="mt-1 border-t border-[#EEF1F4] pt-1.5 text-[10.5px] uppercase tracking-[.05em] text-[#64748B]">Exposure</span>
        {m.exposures.map((g) => (
          <button key={g.key} type="button" aria-pressed={f.exposure === g.key} onClick={() => toggle(f.exposure, ctl.set.exposure, g.key)}
            className={`flex justify-between rounded-[6px] px-1.5 py-0.5 text-[11.5px] ${f.exposure === g.key ? 'bg-[#EFF5FA] font-semibold text-[#005B96]' : 'text-[#334155] hover:bg-[#F1F5F9]'}`}>
            <span>{g.label}</span><span className="tabular-nums">{g.count}</span></button>
        ))}
      </div>
      <ArrowRight className="h-4 w-4 justify-self-center text-[#94A3B8]" aria-hidden />
      <div className="flex flex-col gap-1.5">
        <h4 className="m-0 text-[10.5px] font-semibold uppercase tracking-[.05em] text-[#64748B]">What the APIs do (domain)</h4>
        <div className="grid grid-cols-2 gap-1.5">
          {domains.map((g) => <Box key={g.key} g={g} active={f.domain === g.key} onClick={() => toggle(f.domain, ctl.set.domain, g.key)} />)}
        </div>
      </div>
    </div>
  );
}
