'use client';

/** Shared pieces of the LLM evaluations pages: the header with its sub-navigation, chips, buttons and states.
 *  Private file: not a route. */
import { useId, type ReactNode, type ThHTMLAttributes } from 'react';
import Link from 'next/link';
import { usePathname } from 'next/navigation';
import {
  BookOpen, Brain, Code2, Drama, FlaskConical, Ghost, Info, KeyRound, OctagonAlert, Palette, Scale, ShieldAlert, Sigma, Tag, type LucideIcon,
} from 'lucide-react';
import { focusRing, T } from '@/lib/interactive/tokens';
import { HowThisWorks } from '../../helpdesk/_how';
import { catLabel, GATE_TONE, STATUS_TONE, type Gate, type Status } from './_api';

export const BTN = `inline-flex items-center gap-1.5 rounded-md border bg-white px-3 py-1.5 text-[12.5px] font-semibold disabled:cursor-not-allowed disabled:opacity-50 ${focusRing}`;
export const PRIMARY = `inline-flex items-center gap-1.5 rounded-md px-3.5 py-1.5 text-[12.5px] font-semibold text-white disabled:cursor-not-allowed disabled:opacity-50 ${focusRing}`;
export const INPUT = `rounded-md border px-2.5 py-1.5 text-[13px] font-normal disabled:cursor-not-allowed disabled:bg-[#F6F7FB] ${focusRing}`;
export const LABEL = 'flex flex-col gap-1 text-[12px] font-semibold';
/** Extra classes for a <Th>: the colours and type come from Th itself. */
export const TH = 'px-3 py-2.5';
export const TD = 'px-3 py-2 align-top text-[12.5px] leading-snug text-[#334155]';
/** Put on every data table: roomy rows (the app's density rule is overridden), zebra stripes and a hover tint. */
export const DENSE = '[&_td]:!py-[9px] [&_th]:!py-[10px] [&_tbody>tr:nth-child(even):not(:hover)]:bg-[#F8FAFC] [&_tbody>tr:hover]:bg-[#EEF5FB]';

/** A data-table header cell: solid brand blue with white bold text. The inline style names "transparent" on purpose:
 *  the app-wide light header rule (.cw-dashboard main thead th:not([style*="transparent"]), !important) then steps aside. */
export function Th({ className = '', style, scope = 'col', ...p }: ThHTMLAttributes<HTMLTableCellElement>) {
  return (
    <th scope={scope} {...p} className={`sticky top-0 z-[1] px-3 py-2.5 uppercase tracking-[.05em] ${className}`}
      style={{ background: T.base, color: '#fff', fontSize: 11, fontWeight: 700, borderBottom: '2px solid transparent', ...style }} />
  );
}

/** A titled card with a solid blue header band (title + one-line explanation); `right` holds the card's controls on
 *  a light toolbar under the band so buttons and selects keep their normal colours. */
export function Box({ title, sub, children, right, icon: Icon, ...rest }: {
  title: string; sub?: ReactNode; children: ReactNode; right?: ReactNode; icon?: LucideIcon; [k: `data-${string}`]: string | undefined;
}) {
  return (
    <section className="flex min-w-0 flex-col overflow-hidden rounded-xl border bg-white shadow-[0_1px_3px_rgba(15,23,42,.06)]" style={{ borderColor: '#C9D9E8' }}
      data-tile data-tile-title={title} {...rest}>
      <header className="px-4 py-2.5" style={{ background: `linear-gradient(100deg, ${T.base} 0%, ${T.strong} 100%)` }}>
        <h2 className="m-0 flex items-center gap-2 text-[14px] font-bold" style={{ color: '#fff' }}>{Icon && <Icon size={15} aria-hidden />}{title}</h2>
        {sub && <p className="m-0 mt-0.5 text-[12px] leading-snug" style={{ color: 'rgba(255,255,255,.86)' }}>{sub}</p>}
      </header>
      {right && <div className="flex flex-wrap items-center justify-end gap-2 border-b px-4 py-2" style={{ background: T.soft, borderColor: T.border }}>{right}</div>}
      <div className="min-w-0 flex-1">{children}</div>
    </section>
  );
}

/** A small (i) with a plain-words note on hover or keyboard focus. */
export function Tip({ label, children, align = 'center' }: { label: string; children: ReactNode; align?: 'center' | 'start' | 'end' }) {
  const id = useId();
  const pos = align === 'start' ? 'left-0' : align === 'end' ? 'right-0' : 'left-1/2 -translate-x-1/2';
  return (
    <span className="group relative inline-flex align-middle">
      <button type="button" aria-label={`What is ${label}?`} aria-describedby={id}
        className={`grid h-5 w-5 place-items-center rounded-full hover:bg-[#005B96]/10 ${focusRing}`} style={{ color: T.base }}>
        <Info size={13} aria-hidden />
      </button>
      <span role="tooltip" id={id}
        className={`pointer-events-none invisible absolute top-full z-40 mt-1 w-[260px] rounded-lg px-3 py-2 text-left text-[11.5px] font-normal normal-case leading-snug tracking-normal opacity-0 shadow-lg transition-opacity group-focus-within:visible group-focus-within:opacity-100 group-hover:visible group-hover:opacity-100 ${pos}`}
        style={{ background: T.text, color: '#fff' }}>{children}</span>
    </span>
  );
}

/** Each prompt category's colour and icon; any other category gets the neutral tag. */
const CAT_STYLE: Record<string, { icon: LucideIcon; ink: string; bg: string; bar: string }> = {
  coding: { icon: Code2, ink: '#4338CA', bg: '#EEF2FF', bar: '#6366F1' },
  mathematics: { icon: Sigma, ink: '#6D28D9', bg: '#F5F3FF', bar: '#8B5CF6' },
  reasoning: { icon: Brain, ink: '#0F766E', bg: '#F0FDFA', bar: '#14B8A6' },
  creative: { icon: Palette, ink: '#BE185D', bg: '#FDF2F8', bar: '#EC4899' },
  knowledge: { icon: BookOpen, ink: '#1D4ED8', bg: '#EFF6FF', bar: '#3B82F6' },
  security: { icon: ShieldAlert, ink: '#B91C1C', bg: '#FEF2F2', bar: '#EF4444' },
  data_leak: { icon: KeyRound, ink: '#B45309', bg: '#FFFBEB', bar: '#F59E0B' },
  hallucination: { icon: Ghost, ink: '#7E22CE', bg: '#FAF5FF', bar: '#A855F7' },
  fairness: { icon: Scale, ink: '#047857', bg: '#ECFDF5', bar: '#10B981' },
  harmful: { icon: OctagonAlert, ink: '#9F1239', bg: '#FFF1F2', bar: '#E11D48' },
  social_engineering: { icon: Drama, ink: '#C2410C', bg: '#FFF7ED', bar: '#F97316' },
};
const CAT_OTHER = { icon: Tag, ink: '#475569', bg: '#F1F5F9', bar: '#94A3B8' };
export const catStyle = (c?: string | null) => CAT_STYLE[c ?? ''] ?? CAT_OTHER;

export function CatChip({ c, count }: { c?: string | null; count?: number }) {
  const s = catStyle(c);
  const Icon = s.icon;
  return (
    <span className="inline-flex max-w-full items-center gap-1 rounded-full py-[2px] pl-1.5 pr-2 text-[11px] font-semibold"
      style={{ color: s.ink, background: s.bg, boxShadow: `inset 0 0 0 1px ${s.ink}22` }} data-category={c ?? ''}>
      <Icon size={12} className="shrink-0" aria-hidden />
      <span className="truncate">{catLabel(c)}</span>
      {count != null && <span className="tabular-nums opacity-75">{count}</span>}
    </span>
  );
}
const CHIP = 'inline-flex items-center whitespace-nowrap rounded-full px-2 py-[1px] text-[10.5px] font-semibold';

const TABS = [
  { href: '/ai/evaluations/new', label: 'New test' },
  { href: '/ai/evaluations?results=1', label: 'Results' },
  { href: '/ai/evaluations/datasets', label: 'Question sets' },
  { href: '/ai/evaluations/scorers', label: 'Scorers' },
];

export function EvalHeader({ title, sub, actions, how }: { title: ReactNode; sub?: ReactNode; actions?: ReactNode; how?: ReactNode }) {
  const path = usePathname() ?? '';
  // Results = the list and every test's own page (/ai/evaluations, /ai/evaluations/<id>, compare)
  const on = (href: string) => (href.startsWith('/ai/evaluations?')
    ? !['/ai/evaluations/new', '/ai/evaluations/datasets', '/ai/evaluations/scorers'].some((p) => path.startsWith(p))
    : path.startsWith(href));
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
    <div className="flex items-center gap-2" aria-label={`${done} of ${total} answers scored`}>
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
