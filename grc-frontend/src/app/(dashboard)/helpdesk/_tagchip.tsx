"use client";

// Ticket tag chip + the colour palette the backend accepts (tags.py TAG_COLORS).
// Private file: not a route.
import type { ReactNode } from "react";

export const TAG_COLORS: Record<string, string> = {
  Gray: "bg-slate-100 text-slate-700 ring-slate-200",
  Blue: "bg-blue-50 text-blue-700 ring-blue-200",
  Green: "bg-emerald-50 text-emerald-700 ring-emerald-200",
  Red: "bg-rose-50 text-rose-700 ring-rose-200",
  Orange: "bg-orange-50 text-orange-700 ring-orange-200",
  Yellow: "bg-amber-50 text-amber-800 ring-amber-200",
  Purple: "bg-violet-50 text-violet-700 ring-violet-200",
  Pink: "bg-pink-50 text-pink-700 ring-pink-200",
  Cyan: "bg-cyan-50 text-cyan-700 ring-cyan-200",
};

export function TagChip({ name, color, children }: { name: string; color?: string | null; children?: ReactNode }) {
  return (
    <span className={`inline-flex max-w-full items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium ring-1 ${TAG_COLORS[color || "Gray"] || TAG_COLORS.Gray}`}>
      <span className="truncate">{name}</span>
      {children}
    </span>
  );
}
