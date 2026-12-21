'use client';

/** Inline SVG marks for the CIS dashboard (recharts is mocked in this repo). Every mark carries a data-tip. */
import type { ReactNode } from 'react';
import { T } from '../../../dashboard/_components/kit';
import { bandTone, STATUS, BAD, GOOD } from './lib';

/** Score ring: pass % with the band colour; "—" when unmeasured. */
export function Ring({ score, size = 132, sub = 'checks passing' }: { score: number | null | undefined; size?: number; sub?: string }) {
  const r = size / 2 - 10, c = 2 * Math.PI * r, tone = bandTone(score);
  return (
    <div className="relative shrink-0" style={{ width: size, height: size }} data-tip={score == null ? 'Nothing passed or failed yet: unmeasured, not passing' : `${score}% of measured checks pass`}>
      <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} aria-hidden>
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke={T.track} strokeWidth={12} />
        {score != null && <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke={tone.c} strokeWidth={12} strokeLinecap="round"
          strokeDasharray={`${(c * score) / 100} ${c}`} transform={`rotate(-90 ${size / 2} ${size / 2})`}
          className="motion-safe:transition-[stroke-dasharray] motion-safe:duration-[900ms]" />}
      </svg>
      <div className="absolute inset-0 grid place-items-center text-center">
        <div>
          <div className="font-bold leading-none text-[#0F172A]" style={{ fontSize: size / 4.6 }}>{score == null ? '—' : `${score.toFixed(1)}%`}</div>
          <div className="mt-1 text-[10.5px] text-[#64748B]">{sub}</div>
        </div>
      </div>
    </div>
  );
}

/** Small line; the last point is coloured by direction. Nulls break nothing (skipped). */
export function Spark({ values, w = 110, h = 28, color = T.base, tip, dirColor = true }: {
  values: (number | null)[]; w?: number; h?: number; color?: string; tip?: string; dirColor?: boolean;
}) {
  const pts = values.map((v, i) => [i, v] as const).filter(([, v]) => v != null) as [number, number][];
  if (pts.length === 0) return <span className="text-[11px] text-[#94A3B8]">—</span>;
  if (pts.length === 1) return <span className="inline-flex items-center gap-1 text-[10.5px] text-[#94A3B8]" data-tip={tip}><i className="inline-block h-[6px] w-[6px] rounded-full" style={{ background: color }} />1 run</span>;
  const ys = pts.map(([, v]) => v), lo = Math.min(...ys), hi = Math.max(...ys), span = hi - lo || 1;
  const n = Math.max(values.length - 1, 1);
  const xy = pts.map(([i, v]) => [2 + (i / n) * (w - 6), h - 3 - ((v - lo) / span) * (h - 6)]);
  const last = ys[ys.length - 1], prev = ys[ys.length - 2];
  const end = !dirColor ? color : last > prev ? GOOD.c : last < prev ? BAD.c : color;
  return (
    <svg width={w} height={h} viewBox={`0 0 ${w} ${h}`} data-tip={tip} role="img" aria-label={tip}>
      <polyline points={xy.map((p) => p.join(',')).join(' ')} fill="none" stroke={color} strokeWidth={1.6} strokeLinejoin="round" />
      <circle cx={xy[xy.length - 1][0]} cy={xy[xy.length - 1][1]} r={2.8} fill={end} />
    </svg>
  );
}

/** Pass · fail · error · N/A as one bar. */
export function MiniStack({ parts, w = 120, h = 8, labels = true }: { parts: { k: string; n: number; c?: string }[]; w?: number; h?: number; labels?: boolean }) {
  const total = parts.reduce((s, p) => s + p.n, 0);
  return (
    <div className="inline-flex flex-col gap-0.5">
      <span className="flex overflow-hidden rounded-[3px] bg-[#EEF1F5]" style={{ width: w, height: h }}>
        {total > 0 && parts.map((p) => p.n > 0 && (
          <i key={p.k} data-tip={`${STATUS[p.k]?.label ?? p.k}: ${p.n.toLocaleString()} (${Math.round((p.n / total) * 100)}%)`}
            className="block h-full motion-safe:transition-[width] motion-safe:duration-[900ms]" style={{ width: `${(p.n / total) * 100}%`, background: p.c ?? STATUS[p.k]?.c }} />
        ))}
      </span>
      {labels && <span className="text-[10px] tabular-nums text-[#94A3B8]">{parts.map((p) => p.n.toLocaleString()).join(' · ')}</span>}
    </div>
  );
}

/** ▲ / ▼ change pill; "first run" when there is nothing to compare. */
export function Delta({ v, unit = '', first, invert }: { v: number | null | undefined; unit?: string; first?: boolean; invert?: boolean }) {
  if (v == null) return <span className="rounded-full bg-[#F1F5F9] px-2 py-[1px] text-[10.5px] font-medium text-[#64748B]">{first ? 'first run' : '—'}</span>;
  const good = invert ? v < 0 : v > 0, bad = invert ? v > 0 : v < 0;
  const cls = good ? 'bg-[#E7F5EE] text-[#047857]' : bad ? 'bg-[#FDECEC] text-[#991B1B]' : 'bg-[#F1F5F9] text-[#64748B]';
  return <span className={`inline-flex items-center gap-0.5 whitespace-nowrap rounded-full px-2 py-[1px] text-[10.5px] font-semibold tabular-nums ${cls}`}>
    {v > 0 ? '▲' : v < 0 ? '▼' : ''} {Math.abs(v).toFixed(1)}{unit}</span>;
}

/** Score text coloured by band. */
export const Score = ({ v, className = '' }: { v: number | null | undefined; className?: string }) =>
  <b className={`font-semibold tabular-nums ${className}`} style={{ color: bandTone(v).ink }}>{v == null ? '—' : v.toFixed(1)}</b>;

/** A horizontal track with a fill (pass % bars). */
export const Track = ({ v, color, w = '100%', h = 8, tip }: { v: number | null | undefined; color?: string; w?: number | string; h?: number; tip?: string }) => (
  <span className="relative block rounded-[4px] bg-[#EEF1F5]" style={{ width: w, height: h }} data-tip={tip}>
    {v != null && <i className="absolute inset-y-0 left-0 block rounded-[4px] motion-safe:transition-[width] motion-safe:duration-[900ms]" style={{ width: `${Math.max(v, 1)}%`, background: color ?? bandTone(v).c }} />}
  </span>
);

/** Every asset's score as a dot on 0-100 (the spread, not only the mean), with a mean tick. */
export function DotStrip({ scores, mean, onPick, w = 220 }: { scores: [number, number | null, string][]; mean: number | null; onPick?: (id: number) => void; w?: number }) {
  const h = 26;
  return (
    <svg width={w} height={h} viewBox={`0 0 ${w} ${h}`} role="img" aria-label={`${scores.length} asset scores`}>
      <line x1={2} x2={w - 2} y1={h / 2} y2={h / 2} stroke={T.border} />
      {scores.map(([id, s, name], i) => s != null && (
        <circle key={id} cx={2 + (s / 100) * (w - 4)} cy={h / 2 + ((i % 5) - 2) * 2.6} r={3.2} fill={bandTone(s).c} fillOpacity={0.75}
          data-tip={`${name}: ${s}%`} tabIndex={onPick ? 0 : -1} className={onPick ? 'cursor-pointer' : ''}
          onClick={() => onPick?.(id)} onKeyDown={(e) => e.key === 'Enter' && onPick?.(id)} />
      ))}
      {mean != null && <line x1={2 + (mean / 100) * (w - 4)} x2={2 + (mean / 100) * (w - 4)} y1={2} y2={h - 2} stroke={T.text} strokeWidth={2} data-tip={`Pass % across these assets: ${mean}%`} />}
    </svg>
  );
}

/** Card header row of segmented buttons. */
export function Seg<K extends string>({ value, options, onChange, label }: { value: K; options: { k: K; label: ReactNode }[]; onChange: (k: K) => void; label: string }) {
  return (
    <div className="inline-flex rounded-[9px] border border-[#E2E5EC] bg-[#F6F7FB] p-[2px]" role="group" aria-label={label}>
      {options.map((o) => (
        <button key={o.k} type="button" aria-pressed={value === o.k} onClick={() => onChange(o.k)}
          className={`h-[26px] cursor-pointer rounded-[7px] border-0 px-2.5 text-[11.5px] font-semibold outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96] ${value === o.k ? 'bg-white text-[#0F172A] shadow-[0_1px_2px_rgba(16,24,40,.08)]' : 'bg-transparent text-[#64748B] hover:text-[#0F172A]'}`}>{o.label}</button>
      ))}
    </div>
  );
}
