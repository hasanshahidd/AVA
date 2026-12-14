'use client';

/**
 * Risk Posture → "Scoring policy": the four blocks of Risk scoring (Internal / EASM main score, Connector data,
 * AI governance), their weights and the formula. Reads the same two settings the Risk scoring page saves,
 * so a Save there shows here on the next load.
 */
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { SlidersHorizontal } from 'lucide-react';
import { riskPostureApi } from '@/lib/api';
import { telemetryApi } from '@/lib/interactive/telemetry';
import { Card, Loading } from '../../dashboard/_components/kit';

const SETTINGS = '/admin/risk-scoring';
const pct = (v?: number) => (v == null ? '—' : `${Math.round(v <= 1 ? v * 100 : v)}%`);   // weights arrive as 0..1

export default function ScoringPolicy() {
  // same query keys as the Risk scoring page: one cache, one source
  const wq = useQuery({ queryKey: ['risk-weights'], queryFn: () => riskPostureApi.getWeights() });
  const cq = useQuery({ queryKey: ['risk-telemetry.config'], queryFn: telemetryApi.config });
  const w = (wq.data as any)?.data;
  const c = cq.data?.config;
  const blocks = c ? [
    { key: 'internal', label: 'Internal assets', v: c.internal_weight ?? 40, parts: w && `CIS ${pct(w.weight_cis)} · Vulns ${pct(w.weight_vuln)} · CIA ${pct(w.weight_cia)} · Controls ${pct(w.weight_ctrl)} · Risks ${pct(w.weight_risk)}` },
    { key: 'easm', label: 'EASM (websites)', v: c.easm_weight ?? 40, parts: w && `Hygiene ${pct(w.weight_easm_hygiene)} · Exploit ${pct(w.weight_easm_exploit)} · Exposure ${pct(w.weight_easm_exposure)} · Business ${pct(w.weight_easm_business)}` },
    { key: 'ai', label: 'AI governance', v: c.ai_weight ?? 10, parts: 'PCs with AI use only · 10 checks' },
    { key: 'connector', label: 'Connector data', v: c.enabled ? c.weight : 0, parts: c.enabled ? 'any asset a connector reports' : 'switched off' },
  ] : [];
  const max = Math.max(100, ...blocks.map((b) => b.v));
  return (
    <Card title="Scoring policy" sub="The four blocks of Risk scoring and their weights">
      {wq.isLoading || cq.isLoading ? <Loading rows={3} /> : !c ? (
        <p className="m-0 text-[12px] text-[#64748B]">The scoring settings didn't load.</p>
      ) : (
        <div className="flex flex-1 flex-col" data-scoring-policy>
          <ul className="m-0 flex list-none flex-col gap-2 p-0">
            {blocks.map((b) => (
              <li key={b.key} data-policy-block={b.key}>
                <Link href={SETTINGS} title="Open Risk scoring" className="flex items-center gap-2.5 text-[12px] text-[#334155] no-underline hover:text-[#005B96]">
                  <span className="w-[120px] shrink-0 font-semibold">{b.label}</span>
                  <span className="relative block h-[8px] min-w-0 flex-1 rounded-[4px] bg-[#EEF1F5]"><i className="absolute inset-y-0 left-0 block rounded-[4px] bg-[#005B96]" style={{ width: `${(b.v / max) * 100}%` }} /></span>
                  <b className="w-[30px] shrink-0 text-right tabular-nums text-[#0F172A]">{b.v}</b>
                </Link>
                {b.parts ? <div className="pl-[130px] text-[10.5px] leading-[1.4] text-[#94A3B8]">{b.parts}</div> : null}
              </li>
            ))}
          </ul>
          <p className="m-0 mt-3 rounded-[8px] bg-[#F6F7FB] px-3 py-2 text-[11px] leading-[1.5] text-[#64748B]" data-policy-formula>
            <b className="font-medium text-[#334155]">final = main + (100 − main) × (C × connector + A × AI) ÷ (M + C + A)</b><br />
            M = Internal or EASM weight (by asset kind), C = Connector data, A = AI governance. A block with no data on an asset is left out; websites have no AI block.
          </p>
          <Link href={SETTINGS} className="mt-2.5 inline-flex h-9 items-center justify-center gap-1.5 rounded-[9px] border border-[#E2E5EC] bg-white text-[12px] font-semibold text-[#334155] no-underline hover:bg-[#F6F7FB]">
            <SlidersHorizontal size={13} aria-hidden className="text-[#005B96]" />Risk scoring settings
          </Link>
        </div>
      )}
    </Card>
  );
}
