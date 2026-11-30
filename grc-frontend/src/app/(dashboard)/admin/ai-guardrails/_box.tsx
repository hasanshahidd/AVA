'use client';

import type { ReactNode } from 'react';
import { T } from '@/lib/interactive/tokens';

/** A titled card with a strong header band; `data-tile` so page export / print / layout pick it up. */
export function Box({ title, sub, children, right, ...rest }: { title: string; sub?: string; children: ReactNode; right?: ReactNode; [k: `data-${string}`]: string }) {
  return (
    <section className="flex min-w-0 flex-col overflow-hidden rounded-xl border bg-white" style={{ borderColor: T.border }} data-tile data-tile-title={title} {...rest}>
      <header className="flex flex-wrap items-start justify-between gap-2 border-b px-4 py-2.5" style={{ background: T.soft, borderColor: T.border }}>
        <div className="min-w-0">
          <h2 className="text-[14px] font-bold" style={{ color: T.text }}>{title}</h2>
          {sub && <p className="text-[12px]" style={{ color: T.muted }}>{sub}</p>}
        </div>
        {right}
      </header>
      <div className="min-w-0 flex-1">{children}</div>
    </section>
  );
}

/** The app's compact-density rule pads every `main table td` by 10px (higher specificity than utilities): tighten these tables. */
export const DENSE = '[&_td]:!py-[4px] [&_th]:!py-[6px]';
