'use client';

/** Pieces the AI Systems tabs share: chips, the search / filter bar, a pager and the multi-pick list. */
import type { ReactNode } from 'react';
import { ChevronLeft, ChevronRight, Search } from 'lucide-react';
import { SEV, T, focusRing } from '@/lib/interactive/tokens';
import { input } from '@/components/ai/ui';
import type { Level, RiskStatus, Stage } from './_api';

export const PAGE = 25;
export const LINK = `font-semibold hover:underline ${focusRing}`;

const chip = (c: string, bg: string, text: ReactNode, title?: string) => (
  <span className="inline-flex whitespace-nowrap rounded px-1.5 py-0.5 text-[11px] font-semibold" style={{ color: c, background: bg }} title={title}>{text}</span>
);

const STAGE: Record<Stage, [string, string, string]> = {
  planned: ['Planned', T.ink2, T.track], building: ['Building', '#1D4ED8', '#E9F0FE'], testing: ['Testing', '#6D28D9', '#F3EEFF'],
  live: ['Live', T.success, '#ECFDF5'], retired: ['Retired', T.muted, T.subtle],
};
export const StageChip = ({ stage }: { stage: Stage }) => { const [l, c, bg] = STAGE[stage] ?? STAGE.planned; return chip(c, bg, l); };

/** The band of a 1-25 score, as the backend bands it (risks.level). */
export const levelOf = (n: number | null): Level | null => (n == null ? null : n >= 15 ? 'critical' : n >= 10 ? 'high' : n >= 5 ? 'medium' : 'low');
const LEVEL: Record<Level, Level | 'info'> = { critical: 'critical', high: 'high', medium: 'medium', low: 'low' };
/** A risk score (likelihood x impact, 1-25) with its band. */
export function ScoreChip({ score, level }: { score: number | null; level: Level | null }) {
  if (score == null || !level) return <span style={{ color: T.faint }}>—</span>;
  const s = SEV[LEVEL[level]];
  return chip(s.ink, s.bg, <><span className="tabular-nums">{score}</span>&nbsp;{s.label}</>, 'Likelihood × impact (1–25)');
}

const STATUS: Record<RiskStatus, [string, string, string]> = {
  open: ['Open', '#9A3412', '#FFF1E7'], mitigating: ['Being mitigated', '#1D4ED8', '#E9F0FE'], accepted: ['Accepted', T.ink2, T.track],
  closed: ['Closed', T.success, '#ECFDF5'],
};
export const RiskStatusChip = ({ status }: { status: RiskStatus }) => { const [l, c, bg] = STATUS[status] ?? STATUS.open; return chip(c, bg, l); };

const DECISION: Record<string, [string, string, string]> = {
  approved: ['Approved', T.success, '#ECFDF5'], rejected: ['Rejected', T.danger, '#FEF2F2'], waiting: ['Waiting for approval', '#92400E', '#FEF4E4'],
};
export const DecisionChip = ({ decision }: { decision: string }) => {
  const [l, c, bg] = DECISION[decision] ?? [decision.charAt(0).toUpperCase() + decision.slice(1), T.ink2, T.track];
  return chip(c, bg, l, 'The Help Desk approval of this use case');
};

export const Muted = ({ children = '—' }: { children?: ReactNode }) => <span style={{ color: T.faint }}>{children}</span>;

/** Search box plus any filters, with the row count on the right. */
export function FilterBar({ q, setQ, placeholder, children, count }: {
  q: string; setQ: (v: string) => void; placeholder: string; children?: ReactNode; count: string;
}) {
  return (
    <div className="flex flex-wrap items-center gap-2 border-b px-3 py-2" style={{ borderColor: T.border }}>
      <label className="relative">
        <span className="sr-only">{placeholder}</span>
        <Search size={13} className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2" style={{ color: T.faint }} aria-hidden />
        <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder={placeholder}
          className={`${input} ${focusRing} w-[260px] py-1 pl-7`} style={{ borderColor: T.border }} />
      </label>
      {children}
      <span className="ml-auto text-[11.5px]" style={{ color: T.muted }}>{count}</span>
    </div>
  );
}

export function FilterSelect({ value, onChange, label, options }: {
  value: string; onChange: (v: string) => void; label: string; options: { value: string; label: string }[];
}) {
  return (
    <select value={value} onChange={(e) => onChange(e.target.value)} aria-label={label}
      className={`rounded-md border bg-white px-2 py-1 text-[12.5px] ${focusRing}`} style={{ borderColor: T.border }}>
      {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
    </select>
  );
}

export function Pager({ page, total, setPage }: { page: number; total: number; setPage: (p: number) => void }) {
  const pages = Math.max(1, Math.ceil(total / PAGE));
  if (pages <= 1) return null;
  const b = `inline-flex items-center rounded-md border px-1.5 py-1 disabled:opacity-40 ${focusRing}`;
  return (
    <div className="flex items-center justify-end gap-2 border-t px-3 py-2 text-[12px]" style={{ borderColor: T.border, color: T.muted }}>
      {page * PAGE + 1}–{Math.min(total, (page + 1) * PAGE)} of {total}
      <button type="button" className={b} style={{ borderColor: T.border }} disabled={page === 0} onClick={() => setPage(page - 1)} aria-label="Previous page"><ChevronLeft size={14} /></button>
      <button type="button" className={b} style={{ borderColor: T.border }} disabled={page >= pages - 1} onClick={() => setPage(page + 1)} aria-label="Next page"><ChevronRight size={14} /></button>
    </div>
  );
}

/** Tick boxes in a short scrolling list (data classes, discovered AI tools, gateway routes). */
export function PickList<V extends string | number>({ legend, options, value, onChange, empty, disabled }: {
  legend: string; options: { value: V; label: ReactNode }[]; value: V[]; onChange: (v: V[]) => void; empty?: string; disabled?: boolean;
}) {
  return (
    <fieldset className="flex flex-col gap-1 text-[12px] font-semibold" style={{ color: T.text }}>
      <legend className="mb-1">{legend}</legend>
      {!options.length ? <p className="m-0 text-[12px] font-normal" style={{ color: T.muted }}>{empty}</p> : (
        <div className="max-h-[150px] overflow-y-auto rounded-md border px-2 py-1" style={{ borderColor: T.border }}>
          {options.map((o) => (
            <label key={String(o.value)} className="flex cursor-pointer items-center gap-2 py-0.5 text-[12.5px] font-normal">
              <input type="checkbox" className={focusRing} disabled={disabled} checked={value.includes(o.value)}
                onChange={(e) => onChange(e.target.checked ? [...value, o.value] : value.filter((x) => x !== o.value))} />
              <span className="min-w-0">{o.label}</span>
            </label>
          ))}
        </div>
      )}
    </fieldset>
  );
}

/** Case-insensitive "every word of q appears in one of the texts". */
export const matches = (q: string, ...texts: (string | null | undefined)[]) => {
  const hay = texts.filter(Boolean).join(' ').toLowerCase();
  return q.trim().toLowerCase().split(/\s+/).every((w) => !w || hay.includes(w));
};
