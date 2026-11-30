"use client";

/** Small local layout pieces for the ticket page, in the look of the GRC interactive kit (Card with a header band,
 *  small uppercase section labels, boxed empty states). Kept local so they can be swapped for the shared kit after
 *  the branches merge. Private file: not a route. */
import type { ReactNode } from "react";

export function Card({ title, sub, icon, actions, children, className = "" }: {
  title: string; sub?: ReactNode; icon?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string;
}) {
  return (
    <section aria-label={title} className={`rounded-xl border border-[#E2E5EC] bg-white ${className}`}>
      <div className="flex items-start gap-3 border-b border-[#EEF1F5] px-4 py-2.5">
        <div className="min-w-0 flex-1">
          <h2 className="m-0 flex items-center gap-1.5 text-[13.5px] font-bold leading-[1.3] text-[#0F172A]">{icon}{title}</h2>
          {sub && <p className="m-0 mt-0.5 text-[11.5px] leading-[1.45] text-[#64748B]">{sub}</p>}
        </div>
        {actions && <div className="flex shrink-0 flex-wrap items-center justify-end gap-1.5">{actions}</div>}
      </div>
      <div className="p-4">{children}</div>
    </section>
  );
}

export const Label = ({ children }: { children: ReactNode }) => (
  <div className="mb-1 text-[10.5px] font-semibold uppercase tracking-[.07em] text-[#64748B]">{children}</div>
);

/** A boxed "nothing here yet" message with one call to action. */
export function Empty({ title, children, action }: { title: string; children?: ReactNode; action?: ReactNode }) {
  return (
    <div className="flex flex-col items-center gap-1.5 rounded-lg border border-dashed border-[#E2E5EC] bg-[#F9FAFC] px-4 py-6 text-center">
      <p className="m-0 text-[13px] font-semibold text-[#334155]">{title}</p>
      {children && <p className="m-0 max-w-md text-[12px] text-[#64748B]">{children}</p>}
      {action && <div className="mt-1.5">{action}</div>}
    </div>
  );
}

/** Right-rail property: label left, value right, one tidy row. */
export function RailRow({ label, children }: { label: string; children: ReactNode }) {
  return (
    // label above the value: the rail is narrow, so pickers and long names (statuses, departments) get its full width
    <div className="flex flex-col gap-0.5 py-1">
      <span className="text-[11px] font-medium text-[#64748B]">{label}</span>
      <div className="min-w-0 text-[12.5px] text-[#0F172A]">{children}</div>
    </div>
  );
}

export const btn = "inline-flex h-8 items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 text-[12.5px] font-medium text-slate-600 hover:bg-slate-50 disabled:opacity-50";
export const btnPrimary = "inline-flex h-8 items-center gap-1.5 rounded-lg bg-[var(--color-base)] px-3 text-[12.5px] font-medium text-white hover:opacity-90 disabled:opacity-50";
