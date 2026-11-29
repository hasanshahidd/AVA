'use client';

/** <Breadcrumbs> — the drill path: Dashboard › Critical findings › 8–30 days › Asset X. The last crumb is the current level. */
import { ChevronRight } from 'lucide-react';

export type Crumb = { label: string; onClick?: () => void };

export function Breadcrumbs({ items, className = '' }: { items: Crumb[]; className?: string }) {
  return (
    <nav aria-label="Drill path" className={`min-w-0 ${className}`}>
      <ol className="m-0 flex min-w-0 list-none items-center gap-0.5 p-0 text-[11.5px] text-[#64748B]">
        {items.map((c, i) => {
          const last = i === items.length - 1;
          return (
            <li key={i} className={`flex items-center gap-0.5 ${last ? 'min-w-0' : 'shrink-0'}`}>
              {i > 0 && <ChevronRight size={12} aria-hidden className="shrink-0 text-[#CBD5E1]" />}
              {last || !c.onClick ? (
                <span aria-current={last ? 'page' : undefined} className={`truncate ${last ? 'font-semibold text-[#0F172A]' : ''}`} title={c.label}>{last ? c.label.split(' · ')[0] : c.label}</span>
              ) : (
                <button type="button" onClick={c.onClick} title={c.label}
                  className="max-w-[150px] cursor-pointer truncate rounded border-0 bg-transparent px-1 py-0.5 text-[11.5px] font-medium text-[#005B96] hover:bg-[#EFF5FA] outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96]">{c.label}</button>
              )}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}
