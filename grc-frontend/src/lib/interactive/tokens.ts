/** Product tokens used by the kit. Mirrors dashboard/_components/kit.tsx (T, SEV) — keep the two in step. */
export const T = {
  base: '#005B96', strong: '#014A81', soft: '#EFF5FA', subtle: '#F6F7FB', border: '#E2E5EC', line: '#F1F3F7',
  text: '#0F172A', ink2: '#334155', muted: '#64748B', faint: '#94A3B8', track: '#EEF1F5',
  success: '#047857', warning: '#B45309', danger: '#B91C1C',
};
export type Tone = { label: string; c: string; ink: string; bg: string };
export type Sev = 'critical' | 'high' | 'medium' | 'low' | 'info';
export const SEV_ORDER: Sev[] = ['critical', 'high', 'medium', 'low', 'info'];
export const SEV: Record<Sev, Tone> = {
  critical: { label: 'Critical', c: '#991B1B', ink: '#991B1B', bg: '#FDECEC' },
  high: { label: 'High', c: '#EA580C', ink: '#9A3412', bg: '#FFF1E7' },
  medium: { label: 'Medium', c: '#F59E0B', ink: '#92400E', bg: '#FEF4E4' },
  low: { label: 'Low', c: '#2563EB', ink: '#1D4ED8', bg: '#E9F0FE' },
  info: { label: 'Info', c: '#94A3B8', ink: '#475569', bg: '#F1F5F9' },
};
export const sevOf = (s?: string | null): Sev => {
  const k = (s ?? '').trim().toLowerCase();
  return (k in SEV ? k : 'info') as Sev;
};
export const nfmt = (n?: number | null) => (n == null || Number.isNaN(n) ? '—' : n.toLocaleString());
export const alpha = (hex: string, a: number) => {
  const n = parseInt(hex.slice(1), 16);
  return `rgba(${n >> 16},${(n >> 8) & 255},${n & 255},${a})`;
};
/** Readable text colour for a solid background (treemap / heat tiles): never white on a light tile. */
export const inkOn = (hex: string) => {
  const n = parseInt(hex.slice(1), 16);
  const lin = (v: number) => { const c = v / 255; return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; };
  const L = 0.2126 * lin(n >> 16) + 0.7152 * lin((n >> 8) & 255) + 0.0722 * lin(n & 255);
  return L > 0.4 ? '#0F172A' : '#FFFFFF';
};
/** Server datetimes are naive UTC — pin them to UTC before showing or diffing. */
export const utc = (s?: string | null) => (s ? new Date(/(Z|[+-]\d\d:?\d\d)$/i.test(s) ? s : `${s}Z`) : null);
export const focusRing = 'outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#005B96]';
