'use client';

/** Shared pieces of the "Real usage" experiments: the source marks (AI gateway / AI Observability, the sidebar's
 *  icons), the how-it-works strip, and a logo chip picker. Private file: not a route. */
import { Fragment, type ReactNode } from 'react';
import { Activity, AppWindow, ChevronRight, ClipboardCheck, Gavel, Network, type LucideIcon } from 'lucide-react';
import { BrandLogo } from '@/components/ui/BrandLogo';
import { T } from '@/lib/interactive/tokens';
import type { RealSource } from './_api';

export const SOURCE_ICON: Record<RealSource, LucideIcon> = { gateway: Network, observability: Activity };
export const SOURCE_NAME: Record<RealSource, string> = { gateway: 'AI gateway calls', observability: 'AI Observability conversations' };
export const SOURCE_SHORT: Record<RealSource, string> = { gateway: 'Gateway calls', observability: 'Observed apps' };
export const SOURCE_HREF: Record<RealSource, string> = { gateway: '/ai/gateway', observability: '/ai/observability' };

/** The source's mark in a square tile, sized like BrandLogo so the two line up in a row. */
export function SourceMark({ src, size = 16, on = true, className = '' }: { src: RealSource; size?: number; on?: boolean; className?: string }) {
  const Icon = SOURCE_ICON[src];
  return (
    <span aria-hidden className={`inline-grid shrink-0 place-items-center ${className}`}
      style={{ width: size, height: size, borderRadius: Math.round((size * 7) / 26), background: on ? T.base : T.soft, color: on ? '#fff' : T.base }}>
      <Icon size={Math.round(size * 0.62)} strokeWidth={2.25} />
    </span>
  );
}

/** Your app → the source stores the pair → the judge scores it → the results here. */
export function HowStrip({ src }: { src: RealSource }) {
  const Icon = SOURCE_ICON[src];
  const steps: { icon: LucideIcon; text: string }[] = [
    { icon: AppWindow, text: 'Your app or agent calls a model' },
    { icon: Icon, text: src === 'gateway' ? 'The gateway stores the prompt and reply' : 'AI Observability captures the turn' },
    { icon: Gavel, text: 'The judge scores the reply' },
    { icon: ClipboardCheck, text: 'Scores and gate appear here' },
  ];
  return (
    <ol className="m-0 flex list-none flex-wrap items-center gap-1 rounded-lg border p-1.5" style={{ borderColor: T.border, background: T.subtle }} aria-label="How real usage is scored">
      {steps.map((s, i) => (
        <Fragment key={s.text}>
          {i > 0 && <li aria-hidden className="flex"><ChevronRight size={13} style={{ color: T.faint }} /></li>}
          <li className="flex items-center gap-1.5 rounded-md bg-white px-2 py-1 text-[11.5px] font-semibold" style={{ color: T.ink2, boxShadow: `inset 0 0 0 1px ${T.border}` }}>
            <span className="grid h-5 w-5 shrink-0 place-items-center rounded" style={{ background: T.soft, color: T.base }} aria-hidden><s.icon size={12} /></span>
            {s.text}
          </li>
        </Fragment>
      ))}
    </ol>
  );
}

const CHIPS_MAX = 12;   // past this a chip wall is harder to scan than a list: fall back to the select

/** One-of-many choice shown as logo chips (native radios, so arrow keys and screen readers work as usual); a select
 *  when there are many options. `value` '' is the "every …" option. */
export function LogoPick({ label, all, value, options, onChange, select }: {
  label: string; all: string; value: string; options: { value: string; name: string }[];
  onChange: (v: string) => void; select: (children: ReactNode) => ReactNode;
}) {
  if (options.length > CHIPS_MAX) {
    return <>{select(<><option value="">{all}</option>{options.map((o) => <option key={o.value} value={o.value}>{o.name}</option>)}</>)}</>;
  }
  const group = `pick-${label.replace(/\W+/g, '-').toLowerCase()}`;
  const chip = (v: string, name: string, logo: ReactNode) => {
    const on = value === v;
    return (
      <label key={v || '*'} className="min-w-0 cursor-pointer">
        <input type="radio" name={group} value={v} checked={on} onChange={() => onChange(v)} className="peer sr-only" />
        <span className="inline-flex max-w-[240px] items-center gap-1.5 rounded-full border py-[3px] pl-1 pr-2.5 text-[12px] font-semibold peer-focus-visible:outline peer-focus-visible:outline-2 peer-focus-visible:outline-offset-1 peer-focus-visible:outline-[#005B96]"
          style={{ borderColor: on ? T.base : T.border, background: on ? T.soft : '#fff', color: on ? T.base : T.ink2 }} title={name}>
          {logo}<span className="truncate">{name}</span>
        </span>
      </label>
    );
  };
  return (
    <fieldset className="m-0 flex min-w-0 flex-col gap-1 border-0 p-0">
      <legend className="mb-1 p-0 text-[12px] font-semibold">{label}</legend>
      <div className="flex flex-wrap gap-1.5">
        {chip('', all, <span className="grid h-4 w-4 place-items-center rounded-full text-[10px]" style={{ background: T.track, color: T.muted }} aria-hidden>∗</span>)}
        {options.map((o) => chip(o.value, o.name, <BrandLogo kind="ai" id={o.name.toLowerCase()} name={o.name} size={16} decorative />))}
      </div>
    </fieldset>
  );
}
