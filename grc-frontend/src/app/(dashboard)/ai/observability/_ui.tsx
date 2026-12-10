'use client';

/** Shared pieces of the AI Observability page (the gateway page's kit plus KPI tiles, chart frame, source marks and
 *  the AI item / host links every session and source carries). Private. */
import type { ReactElement } from 'react';
import Link from 'next/link';
import { ResponsiveContainer } from 'recharts';
import { ArrowDownRight, ArrowUpRight, Boxes, Server } from 'lucide-react';
import { BrandLogo } from '@/components/ui/BrandLogo';
import { SEV, T, sevOf, utc } from '@/lib/interactive/tokens';
import { aiItemHref, hostHref, type Range } from './_api';

export { Empty, Failed, Loading, Segmented, TD, TH, btn, compact, input, label, ms, pct, primary, usd, when } from '@/components/ai/ui';
export { Box, DENSE } from '../../admin/ai-guardrails/_box';

export const PALETTE = ['#005B96', '#0EA5E9', '#7C3AED', '#F59E0B', '#10B981', '#DB2777'];
export const AXIS = { fontSize: 11, fill: '#64748B' };
export const TIP = { fontSize: 12, borderRadius: 8 };
export const KIND_COLOR = { invoke_agent: '#7C3AED', chat: '#005B96', execute_tool: '#F59E0B', other: '#94A3B8' } as const;
export const KIND_LABEL = { invoke_agent: 'Agent', chat: 'Model call', execute_tool: 'Tool', other: 'Other' } as const;

export type Kpi = { label: string; value: string; now?: number | null; before?: number | null; goodUp?: boolean | null; hint?: string; sub?: string };

export function KpiTile({ k }: { k: Kpi }) {
  const d = k.now == null || k.before == null || k.before === 0 ? null : (k.now - k.before) / k.before;
  const good = d == null || d === 0 || k.goodUp == null ? null : (d > 0) === k.goodUp;
  return (
    <div className="flex min-w-0 flex-col gap-0.5 rounded-xl border bg-white px-3 py-2" style={{ borderColor: T.border }} data-kpi={k.label} title={k.hint}>
      <span className="truncate text-[11px] font-semibold uppercase tracking-[.04em]" style={{ color: T.muted }}>{k.label}</span>
      <span className="truncate text-[19px] font-bold leading-tight tabular-nums" style={{ color: T.text }}>{k.value}</span>
      {k.sub ? (
        <span className="line-clamp-2 text-[11px] leading-snug tabular-nums" style={{ color: T.muted }} title={k.sub}>{k.sub}</span>
      ) : (
        <span className="flex items-center gap-0.5 truncate text-[11px] tabular-nums" style={{ color: good == null ? T.muted : good ? T.success : T.danger }}>
          {d == null ? 'no earlier data' : <>{d > 0 ? <ArrowUpRight size={12} aria-hidden /> : <ArrowDownRight size={12} aria-hidden />}
            {Math.abs(d * 100).toFixed(d !== 0 && Math.abs(d) < 0.1 ? 1 : 0)}% vs previous</>}
        </span>
      )}
    </div>
  );
}

export function Chart({ name, children, h = 180 }: { name: string; children: ReactElement; h?: number }) {
  return <div className="min-w-0 px-1 pb-2" style={{ height: h }} data-chart={name}><ResponsiveContainer width="100%" height="100%">{children}</ResponsiveContainer></div>;
}

export function Legend({ items }: { items: { label: string; color: string }[] }) {
  return (
    <ul className="flex flex-wrap gap-x-3 gap-y-1 px-4 pt-2 text-[11.5px]" style={{ color: T.ink2 }}>
      {items.map((i) => (
        <li key={i.label} className="flex min-w-0 items-center gap-1.5">
          <span className="h-2 w-2 shrink-0 rounded-sm" style={{ background: i.color }} aria-hidden />
          <span className="max-w-[180px] truncate" title={i.label}>{i.label}</span>
        </li>
      ))}
    </ul>
  );
}

export const tickOf = (bucket: string, range: Range) => (v: string) => {
  const d = utc(v);
  if (!d) return '';
  return bucket === 'day' || range === '7d' || range === '30d'
    ? d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
    : d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
};
export const tipLabel = (v: unknown) => utc(String(v))?.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) ?? '';

/** The tool's own mark: its AI catalogue logo, else its maker's by the agent's name, else the lettermark. */
export function SourceMark({ catalogueKey, name, size = 22 }: { catalogueKey?: string | null; name: string; size?: number }) {
  return <BrandLogo kind={catalogueKey ? 'ai' : 'model'} id={catalogueKey ?? name} name={name} size={size} />;
}

/** Links to the source's AI item (AI inventory) and its host asset; plain text when not linked. */
export function ItemLinks({ aiItemRef, hostId, hostName }: { aiItemRef?: string | null; hostId?: number | null; hostName?: string | null }) {
  const item = aiItemHref(aiItemRef);
  const host = hostHref(hostId);
  return (
    <span className="inline-flex min-w-0 flex-wrap items-center gap-x-2.5 gap-y-0.5 text-[11.5px]">
      {item ? (
        <Link href={item} className="inline-flex items-center gap-1 font-semibold hover:underline" style={{ color: T.base }} data-ai-item-link>
          <Boxes size={12} aria-hidden /> {aiItemRef?.startsWith('otel:') ? 'Unregistered AI item' : 'AI item'}
        </Link>
      ) : null}
      {host ? (
        <Link href={host} className="inline-flex min-w-0 items-center gap-1 font-semibold hover:underline" style={{ color: T.base }} data-host-link>
          <Server size={12} aria-hidden /> <span className="truncate">{hostName || 'Host'}</span>
        </Link>
      ) : hostName ? <span className="inline-flex items-center gap-1" style={{ color: T.muted }} title="Not linked to an inventory asset: no asset matches, or a match waits for an admin to confirm it in Rules & findings">
        <Server size={12} aria-hidden /> {hostName} (not linked)</span> : null}
    </span>
  );
}

export function SevChip({ severity }: { severity: string }) {
  const s = SEV[sevOf(severity)];
  return <span className="inline-flex rounded px-1.5 py-0.5 text-[11px] font-semibold" style={{ color: s.ink, background: s.bg }}>{s.label}</span>;
}

export function StatusDot({ status }: { status: 'ok' | 'error' }) {
  return (
    <span className="inline-flex items-center gap-1 text-[11.5px] font-semibold" style={{ color: status === 'ok' ? T.success : T.danger }}>
      <span className="h-1.5 w-1.5 rounded-full" style={{ background: status === 'ok' ? T.success : T.danger }} aria-hidden />
      {status === 'ok' ? 'OK' : 'Error'}
    </span>
  );
}
