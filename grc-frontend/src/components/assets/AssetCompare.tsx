'use client';

/**
 * AssetCompare — two to six assets side by side: identity, ownership, exposure, open findings, risk
 * score and CIS hardening. Rows where the assets differ are marked; the figures are the same ones
 * the register, Risk Posture and the CIS dashboard show (same loaders), and the counts drill.
 * Open it with ?compare=<id>,<id> (the Inventory register's "Compare" button writes that).
 */
import { useEffect, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { X } from 'lucide-react';
import { Drill } from '@/components/interactive';
import { LANE_LABEL, critOf, exposed, laneOf, type AssetRec } from '@/lib/interactive/assetBasis';
import { cisRateOf, loadCisAssets, type CisAssetRow } from '@/lib/interactive/entities/cis';
import { loadRisk, type RiskRow } from '@/lib/interactive/entities/riskAssets';

export const COMPARE_MAX = 6;
const day = (iso?: string | null) => (iso ? new Date(/[zZ]$|[+-]\d\d:?\d\d$/.test(iso) ? iso : `${iso}Z`).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' }) : 'Never');
const cap = (s?: string | null) => (s ? s.charAt(0).toUpperCase() + s.slice(1) : '—');

type Row = { label: string; text: (a: AssetRec) => string; cell?: (a: AssetRec) => ReactNode };

export default function AssetCompare({ assets, onClose }: { assets: AssetRec[]; onClose: () => void }) {
  const shown = assets.slice(0, COMPARE_MAX);
  const risk = useQuery({ queryKey: ['compare', 'risk'], queryFn: () => loadRisk(true), staleTime: 30_000 });
  const cis = useQuery({ queryKey: ['compare', 'cis'], queryFn: loadCisAssets, staleTime: 60_000 });
  const riskOf = (a: AssetRec): RiskRow | undefined => (risk.data ?? []).find((r) => r.id === a.id);
  const cisOf = (a: AssetRec): CisAssetRow | undefined => (cis.data ?? []).find((r) => r.id === a.id);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose(); };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [onClose]);

  const rows: Row[] = [
    { label: 'Type', text: (a) => LANE_LABEL[laneOf(a)] },
    { label: 'Class', text: (a) => [a.tags?.cls, a.tags?.sub].filter(Boolean).join(' · ') || '—' },
    { label: 'Exposure', text: (a) => (exposed(a) ? 'Internet-facing' : 'Internal') },
    { label: 'Criticality', text: (a) => cap(critOf(a)) },
    { label: 'Owner', text: (a) => a.owner_name || 'No owner' },
    { label: 'Team / department', text: (a) => a.tags?.team || a.department || '—' },
    { label: 'Operating system', text: (a) => a.tags?.os_line || a.os_normalized || a.os_family || '—' },
    { label: 'IP address', text: (a) => a.ip_address || '—' },
    { label: 'Lifecycle', text: (a) => cap(a.tags?.life || a.lifecycle_state || a.status) },
    { label: 'Last seen', text: (a) => day(a.last_seen_at) },
    { label: 'PCI scope', text: (a) => (a.cde_environment ? 'In scope' : 'Not in scope') },
    {
      label: 'Open findings', text: (a) => String(a.open_findings ?? 0),
      cell: (a) => <Drill entity="assetFindings" scope="none" variant="text" as="span" filters={{ asset: String(a.id) }} count={a.open_findings ?? 0} label={`Open findings on ${a.name}`} title={`Open findings on ${a.name}`} className="font-semibold tabular-nums">{(a.open_findings ?? 0).toLocaleString()}</Drill>,
    },
    {
      label: 'Risk score', text: (a) => { const r = riskOf(a); return r?.score == null ? (risk.isLoading ? '…' : 'Not scored') : `${r.score} · ${r.band?.label ?? ''}`; },
      cell: (a) => { const r = riskOf(a); return r?.score == null ? <span className="text-[#94A3B8]">{risk.isLoading ? '…' : 'Not scored'}</span> : <Link href={`/risk-posture/asset/${a.id}`} className="font-semibold tabular-nums text-[#005B96] hover:underline" title="Open the score breakdown">{r.score} · {cap(r.band?.label)}</Link>; },
    },
    {
      label: 'CIS pass rate', text: (a) => { const c = cisOf(a); const r = c ? cisRateOf(c) : null; return r == null ? (cis.isLoading ? '…' : 'Not scanned') : `${r}%`; },
      cell: (a) => {
        const c = cisOf(a); const r = c ? cisRateOf(c) : null;
        if (!c || r == null) return <span className="text-[#94A3B8]">{cis.isLoading ? '…' : 'Not scanned'}</span>;
        return <span className="font-semibold tabular-nums">{r}% · <Drill entity="cisResults" scope="none" variant="text" as="span" filters={{ asset: String(a.id), status: 'failed' }} count={c.failed || 0} label={`Failing CIS checks on ${a.name}`}>{(c.failed || 0).toLocaleString()} failing</Drill></span>;
      },
    },
  ];

  if (typeof document === 'undefined') return null;
  return createPortal(
    <div data-asset-compare role="presentation" onClick={onClose} style={{ position: 'fixed', inset: 0, zIndex: 1100, background: 'rgba(15,23,42,0.4)', display: 'grid', placeItems: 'center', padding: 24 }}>
      <div role="dialog" aria-modal="true" aria-label="Compare assets" onClick={(e) => e.stopPropagation()}
        className="flex max-h-full w-full max-w-[1180px] flex-col overflow-hidden rounded-[14px] bg-white text-[#0F172A] shadow-2xl">
        <header className="flex items-center gap-3 border-b border-[#EEF1F5] px-5 py-3">
          <h2 className="m-0 text-[15px] font-semibold">Compare assets</h2>
          <span className="text-[12px] text-[#64748B]">{shown.length} side by side{assets.length > COMPARE_MAX ? ` · first ${COMPARE_MAX} of ${assets.length} selected` : ''} · rows that differ are marked</span>
          <button type="button" onClick={onClose} aria-label="Close" className="ml-auto grid h-[30px] w-[30px] cursor-pointer place-items-center rounded-[8px] border border-[#E2E5EC] bg-white text-[#334155]"><X size={16} aria-hidden /></button>
        </header>
        <div className="overflow-auto">
          <table className="w-full border-collapse text-[12.5px]">
            <thead>
              <tr>
                <th className="sticky left-0 z-[1] w-[150px] bg-[#F8FAFC] px-4 py-2.5 text-left text-[11px] font-semibold uppercase tracking-[.05em] text-[#64748B]">Figure</th>
                {shown.map((a) => (
                  <th key={a.id} className="min-w-[160px] bg-[#F8FAFC] px-3 py-2.5 text-left align-bottom">
                    <Link href={`/assets/${a.id}`} className="block truncate text-[13px] font-semibold text-[#005B96] hover:underline" title={a.name}>{a.name}</Link>
                    <span className="block truncate text-[11px] font-normal text-[#94A3B8]">{a.host_name || a.ip_address || `Asset ${a.id}`}</span>
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => {
                const differs = new Set(shown.map(r.text)).size > 1;
                return (
                  <tr key={r.label} data-differs={differs || undefined} className="border-t border-[#F1F3F7]" style={differs ? { background: '#FFFBEB' } : undefined}>
                    <th scope="row" className="sticky left-0 z-[1] px-4 py-2 text-left font-medium text-[#475569]" style={{ background: differs ? '#FFFBEB' : '#fff', boxShadow: differs ? 'inset 3px 0 0 #F59E0B' : undefined }}>{r.label}</th>
                    {shown.map((a) => <td key={a.id} className="px-3 py-2 align-top text-[#0F172A]">{r.cell ? r.cell(a) : r.text(a)}</td>)}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>
    </div>,
    document.body,
  );
}
