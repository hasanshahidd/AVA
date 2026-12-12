'use client';

/** Small shared pieces of the AI pages (customer gateway /ai/gateway, CAIVA's own calls /admin/ai-usage): formatting, the segmented control, outcome chips, states. */
import type { ReactNode } from 'react';
import { AlertTriangle, Loader2 } from 'lucide-react';
import { T, focusRing, utc } from '@/lib/interactive/tokens';

export const TD = 'px-3 py-2 align-middle text-[12px] text-[#334155]';
export const TH = 'ix-thead px-3 py-2 text-left text-[10.5px] uppercase tracking-[.04em]';
export const label = 'flex flex-col gap-1 text-[12px] font-semibold';
export const input = 'rounded-md border px-2.5 py-1.5 text-[13px] font-normal disabled:cursor-not-allowed disabled:bg-[#F6F7FB]';
export const btn = `rounded-md border px-3 py-1.5 text-[12.5px] font-semibold disabled:cursor-not-allowed disabled:opacity-50 ${focusRing}`;
export const primary = `inline-flex items-center gap-1.5 rounded-md px-3.5 py-1.5 text-[12.5px] font-semibold text-white disabled:cursor-not-allowed disabled:opacity-50 ${focusRing}`;

export const compact = (n?: number | null) =>
  n == null ? '—' : Intl.NumberFormat(undefined, { notation: n >= 10_000 ? 'compact' : 'standard', maximumFractionDigits: 1 }).format(n);
export const usd = (n?: number | null) =>
  n == null ? '—' : n === 0 ? '$0' : n < 0.01 ? `$${n.toFixed(4)}` : n < 100 ? `$${n.toFixed(2)}` : `$${Math.round(n).toLocaleString()}`;
export const ms = (n?: number | null) => {
  if (n == null) return '—';
  if (n < 10_000) return `${Math.round(n).toLocaleString()} ms`;
  if (n < 120_000) return `${(n / 1000).toFixed(1)} s`;
  const m = Math.round(n / 60_000);           // long agent runs read as minutes / hours, not 27484.4 s
  return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${m % 60} min`;
};
export const pct = (n?: number | null, digits = 1) => (n == null ? '—' : `${(n * 100).toFixed(digits)}%`);
export const when = (s?: string | null) => {
  const d = utc(s);
  return d ? d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '—';
};
export const dateOnly = (s?: string | null) => {
  const d = utc(s);
  return d ? d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' }) : '—';
};

/** A readable error from an API failure (FastAPI `detail`), with the action named for a 403. */
export function errText(e: unknown, what = 'save'): string {
  const r = (e as { response?: { status?: number; data?: { detail?: unknown } } })?.response;
  if (r?.status === 403) return `You need the permission to ${what} this.`;
  const d = r?.data?.detail;
  if (typeof d === 'string') return d;
  if (Array.isArray(d) && d[0] && typeof d[0] === 'object' && 'msg' in d[0]) return String((d[0] as { msg: unknown }).msg);
  return `Could not ${what}. Please try again.`;
}

export function Segmented<V extends string>({ value, options, onChange, label: aria }: {
  value: V; options: readonly { value: V; label: string }[]; onChange: (v: V) => void; label: string;
}) {
  return (
    <div role="radiogroup" aria-label={aria} className="inline-flex gap-0.5 rounded-lg p-0.5" style={{ background: T.track }}>
      {options.map((o) => (
        <button key={o.value} type="button" role="radio" aria-checked={value === o.value} onClick={() => onChange(o.value)}
          className={`rounded-md px-2.5 py-1 text-[12px] font-semibold ${focusRing}`}
          style={value === o.value ? { background: '#fff', color: T.base, boxShadow: '0 1px 2px rgba(15,23,42,.08)' } : { color: T.ink2 }}>
          {o.label}
        </button>
      ))}
    </div>
  );
}

const OUTCOME = {
  ok: { label: 'OK', c: T.success, bg: '#ECFDF5' },
  error: { label: 'Error', c: T.danger, bg: '#FEF2F2' },
  blocked: { label: 'Blocked', c: '#9A3412', bg: '#FFF1E7' },
} as const;

export function OutcomeChip({ outcome, code }: { outcome: keyof typeof OUTCOME; code?: number }) {
  const o = OUTCOME[outcome] ?? OUTCOME.error;
  return (
    <span className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] font-semibold tabular-nums" style={{ color: o.c, background: o.bg }}>
      {code != null && <span>{code}</span>}{o.label}
    </span>
  );
}

const DECISION: Record<string, { label: string; c: string; bg: string }> = {
  allowed: { label: 'Allowed', c: T.ink2, bg: T.track },
  warned: { label: 'Warned', c: '#92400E', bg: '#FEF4E4' },
  redacted: { label: 'Redacted', c: '#1D4ED8', bg: '#E9F0FE' },
  blocked: { label: 'Blocked', c: '#9A3412', bg: '#FFF1E7' },
  observed: { label: 'Observed', c: '#6D28D9', bg: '#F3EEFF' },
};

export function DecisionChip({ decision }: { decision?: string | null }) {
  if (!decision) return <span style={{ color: T.faint }}>—</span>;
  const d = DECISION[decision] ?? DECISION.allowed;
  return <span className="inline-flex rounded px-1.5 py-0.5 text-[11px] font-semibold" style={{ color: d.c, background: d.bg }}>{d.label}</span>;
}

export function StatusChip({ status }: { status: 'active' | 'revoked' | 'expired' }) {
  const s = { active: { c: T.success, bg: '#ECFDF5', l: 'Active' }, revoked: { c: T.danger, bg: '#FEF2F2', l: 'Revoked' },
    expired: { c: T.warning, bg: '#FFFBEB', l: 'Expired' } }[status];
  return <span className="inline-flex rounded px-1.5 py-0.5 text-[11px] font-semibold" style={{ color: s.c, background: s.bg }}>{s.l}</span>;
}

export function Loading({ what }: { what: string }) {
  return (
    <div role="status" className="flex items-center gap-2 p-6 text-[13px]" style={{ color: T.muted }}>
      <Loader2 size={15} className="animate-spin" aria-hidden /> Loading {what}…
    </div>
  );
}

export function Failed({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div role="alert" className="flex flex-wrap items-center gap-3 rounded-xl border p-4 text-[13px]" style={{ borderColor: '#FECACA', background: '#FEF2F2', color: T.danger }}>
      <AlertTriangle size={16} aria-hidden /> <span className="font-semibold">{message}</span>
      {onRetry && <button type="button" onClick={onRetry} className={btn} style={{ borderColor: T.danger, color: T.danger, background: '#fff' }}>Try again</button>}
    </div>
  );
}

export function Empty({ title, children, action }: { title: string; children?: ReactNode; action?: ReactNode }) {
  return (
    <div className="flex flex-col items-center gap-2 px-6 py-10 text-center">
      <p className="text-[13.5px] font-bold" style={{ color: T.text }}>{title}</p>
      {children && <p className="max-w-[560px] text-[12.5px]" style={{ color: T.muted }}>{children}</p>}
      {action}
    </div>
  );
}

/** A usage bar: blue below 80 %, amber from 80 %, red from 100 %. */
export function UsageBar({ value, title }: { value: number | null; title?: string }) {
  if (value == null) return <span className="text-[11.5px]" style={{ color: T.faint }}>No budget</span>;
  const c = value >= 100 ? T.danger : value >= 80 ? T.warning : T.base;
  return (
    <div className="flex min-w-[90px] items-center gap-2" title={title}>
      <div className="h-1.5 flex-1 overflow-hidden rounded-full" style={{ background: T.track }}
        role="progressbar" aria-valuenow={Math.round(value)} aria-valuemin={0} aria-valuemax={100} aria-label={title ?? 'Budget used'}>
        <div className="h-full rounded-full" style={{ width: `${Math.min(100, value)}%`, background: c }} />
      </div>
      <span className="w-10 text-right text-[11.5px] font-semibold tabular-nums" style={{ color: c }}>{Math.round(value)}%</span>
    </div>
  );
}

export function Field({ k, children }: { k: string; children: ReactNode }) {
  return (
    <>
      <dt className="text-[11.5px] font-semibold" style={{ color: T.muted }}>{k}</dt>
      <dd className="min-w-0 break-words text-[12.5px]" style={{ color: T.text }}>{children ?? <span style={{ color: T.faint }}>—</span>}</dd>
    </>
  );
}

/** A labelled switch with a one-line explanation (settings forms). */
export function Toggle({ checked, onChange, disabled, title, children }: {
  checked: boolean; onChange: (v: boolean) => void; disabled: boolean; title: string; children: ReactNode;
}) {
  return (
    <label className={`flex items-start gap-3 ${disabled ? 'cursor-not-allowed' : 'cursor-pointer'}`}>
      <input type="checkbox" role="switch" className={`mt-1 h-4 w-4 ${focusRing}`} checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      <span className="min-w-0">
        <span className="block text-[13px] font-semibold" style={{ color: T.text }}>{title}</span>
        <span className="block text-[12px]" style={{ color: T.muted }}>{children}</span>
      </span>
    </label>
  );
}

/** A whole-number days field with its allowed range shown. */
export function Days({ label, value, min, max, onChange, disabled, hint }: {
  label: string; value: number; min: number; max: number; onChange: (v: number) => void; disabled: boolean; hint: string;
}) {
  return (
    <label className="flex flex-col gap-1 text-[12.5px] font-semibold" style={{ color: T.text }}>
      {label}
      <span className="flex items-center gap-2 font-normal">
        <input type="number" min={min} max={max} step={1} value={Number.isFinite(value) ? value : ''} disabled={disabled}
          onChange={(e) => onChange(e.target.value === '' ? NaN : Math.round(Number(e.target.value)))}
          className={`${input} ${focusRing} w-[90px]`} style={{ borderColor: value >= min && value <= max ? T.border : T.danger }} />
        <span style={{ color: T.muted }}>days ({min}–{max}). {hint}</span>
      </span>
    </label>
  );
}
