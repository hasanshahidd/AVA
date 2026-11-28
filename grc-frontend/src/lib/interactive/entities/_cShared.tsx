/** Small render helpers shared by the operational entities (pentest, advisories, agents, connectors, reports). */
import type { ReactNode } from 'react';
import { Mark } from '../mark';
import { SEV, sevOf, utc } from '../tokens';

export const cap = (s?: string | null) => (s ? s.replace(/[_-]/g, ' ').replace(/^./, (c) => c.toUpperCase()) : '—');
export const Sev = ({ s }: { s?: string | null }) => {
  if (!s || s === 'none') return <span className="text-[#94A3B8]">Not rated</span>;
  const t = SEV[sevOf(s)];
  return <span className="inline-block rounded-[5px] px-1.5 py-[1px] text-[10.5px] font-semibold" style={{ background: t.bg, color: t.ink }}>{t.label}</span>;
};
export const Two = ({ a, b, q }: { a: string; b?: string | null; q: string }) => (
  <span className="block min-w-0">
    <span className="block truncate font-medium text-[#0F172A]" title={a}><Mark text={a} q={q} /></span>
    {b ? <span className="block truncate text-[10.5px] text-[#94A3B8]"><Mark text={b} q={q} /></span> : null}
  </span>
);
export const Num = ({ n }: { n: number }) => <b className="font-semibold tabular-nums text-[#0F172A]">{n.toLocaleString()}</b>;
export const Muted = ({ children }: { children: ReactNode }) => <span className="text-[#334155]">{children}</span>;
export const ago = (iso?: string | null) => {
  const d = utc(iso);
  if (!d) return 'never';
  const m = Math.max(0, Math.round((Date.now() - d.getTime()) / 60000));
  if (m < 60) return `${m}m ago`;
  if (m < 1440) return `${Math.round(m / 60)}h ago`;
  return `${Math.round(m / 1440)}d ago`;
};
export const day = (iso?: string | null) => { const d = utc(iso); return d && !isNaN(d.getTime()) ? d.toISOString().slice(0, 10) : '—'; };
export const time = (iso?: string | null) => utc(iso)?.getTime() || 0;
export const SEV_OPTIONS = (['critical', 'high', 'medium', 'low', 'info'] as const).map((s) => ({ value: s as string, label: SEV[s].label, color: SEV[s].c }));
export const SEV_RANK = (s?: string | null) => ['info', 'low', 'medium', 'high', 'critical'].indexOf(sevOf(s));
/** "Critical or High" wording for an enum filter value, used in drawer titles. */
export const words = (v: string | undefined, label: (x: string) => string = cap) =>
  (v ? v.split(',').map((x) => (x.startsWith('!') ? `not ${label(x.slice(1))}` : label(x))).join(' or ') : '');
