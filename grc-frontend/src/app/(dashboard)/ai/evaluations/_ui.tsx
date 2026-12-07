'use client';

/** Shared pieces of the LLM evaluations pages: the header with its sub-navigation, chips, buttons and states.
 *  Private file: not a route. */
import type { ReactNode } from 'react';
import Link from 'next/link';
import { usePathname } from 'next/navigation';
import { FlaskConical } from 'lucide-react';
import { focusRing, T } from '@/lib/interactive/tokens';
import { HowThisWorks } from '../../helpdesk/_how';
import { GATE_TONE, STATUS_TONE, type Gate, type Status } from './_api';

export const BTN = `inline-flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-[12.5px] font-semibold disabled:cursor-not-allowed disabled:opacity-50 ${focusRing}`;
export const PRIMARY = `inline-flex items-center gap-1.5 rounded-md px-3.5 py-1.5 text-[12.5px] font-semibold text-white disabled:cursor-not-allowed disabled:opacity-50 ${focusRing}`;
export const INPUT = `rounded-md border px-2.5 py-1.5 text-[13px] font-normal disabled:cursor-not-allowed disabled:bg-[#F6F7FB] ${focusRing}`;
export const LABEL = 'flex flex-col gap-1 text-[12px] font-semibold';
export const TH = 'ix-thead px-3 py-2';
export const TD = 'px-3 py-2 align-top text-[12px] text-[#334155]';
const CHIP = 'inline-flex items-center whitespace-nowrap rounded-full px-2 py-[1px] text-[10.5px] font-semibold';

const TABS = [
  { href: '/ai/evaluations', label: 'Experiments' },
  { href: '/ai/evaluations/datasets', label: 'Datasets' },
  { href: '/ai/evaluations/scorers', label: 'Scorers' },
];

export function EvalHeader({ title, sub, actions, how }: { title: ReactNode; sub?: ReactNode; actions?: ReactNode; how?: ReactNode }) {
  const path = usePathname() ?? '';
  const on = (href: string) => (href === '/ai/evaluations' ? !TABS.slice(1).some((t) => path.startsWith(t.href)) : path.startsWith(href));
  return (
    <div className="flex flex-col gap-2 pb-3">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="flex min-w-0 items-start gap-1">
          <div className="min-w-0">
            <h1 className="flex items-center gap-2 text-[20px] font-bold leading-tight" style={{ color: T.text }}>
              <FlaskConical size={20} style={{ color: T.base }} aria-hidden /> {title}
            </h1>
            {sub && <p className="mt-0.5 text-[12.5px]" style={{ color: T.muted }}>{sub}</p>}
          </div>
          {how && <HowThisWorks compact>{how}</HowThisWorks>}
        </div>
        {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
      </div>
      <nav aria-label="LLM evaluations" className="flex gap-1 border-b" style={{ borderColor: T.border }}>
        {TABS.map((t) => (
          <Link key={t.href} href={t.href} aria-current={on(t.href) ? 'page' : undefined}
            className={`-mb-px border-b-2 px-3 py-1.5 text-[12.5px] font-semibold ${focusRing}`}
            style={{ borderColor: on(t.href) ? T.base : 'transparent', color: on(t.href) ? T.base : T.muted }}>
            {t.label}
          </Link>
        ))}
      </nav>
    </div>
  );
}

export function StatusChip({ s, cancelling }: { s: Status; cancelling?: boolean }) {
  const t = STATUS_TONE[s];
  return <span className={CHIP} style={{ color: t.ink, background: t.bg }} data-status={s}>{cancelling && s === 'running' ? 'Cancelling…' : t.label}</span>;
}

export function GateChip({ g }: { g: Gate | null }) {
  if (!g) return <span className="text-[11.5px]" style={{ color: T.faint }}>—</span>;
  const t = GATE_TONE[g];
  return <span className={CHIP} style={{ color: t.ink, background: t.bg }} data-gate={g}>{t.label}</span>;
}

export function Chip({ children, ink, bg, title }: { children: ReactNode; ink: string; bg: string; title?: string }) {
  return <span className={CHIP} style={{ color: ink, background: bg }} title={title}>{children}</span>;
}

export function Progress({ done, total }: { done: number; total: number }) {
  const p = total ? Math.round((done / total) * 100) : 0;
  return (
    <div className="flex items-center gap-2" aria-label={`${done} of ${total} prompts`}>
      <div className="h-1.5 w-full min-w-[60px] overflow-hidden rounded-full" style={{ background: T.track }}>
        <div className="h-full rounded-full" style={{ width: `${p}%`, background: T.base }} />
      </div>
      <span className="shrink-0 text-[11px] tabular-nums" style={{ color: T.muted }}>{done}/{total}</span>
    </div>
  );
}

export const Loading = ({ what }: { what: string }) => <p className="p-4 text-[13px]" style={{ color: T.muted }} role="status">Loading {what}…</p>;
export const Failed = ({ text, retry }: { text: string; retry?: () => void }) => (
  <div className="flex items-center gap-3 p-4 text-[13px]" role="alert">
    <span style={{ color: T.danger }}>{text}</span>
    {retry && <button type="button" onClick={retry} className={BTN} style={{ borderColor: T.border, color: T.ink2 }}>Try again</button>}
  </div>
);
