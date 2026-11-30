'use client';

// One row of single-select filter chips with counts. Clicking the active chip clears it.
import React from 'react';
import { ACCENT } from '../../reports/shared';

export interface ChipOption { value: string; label: string; count: number }

export function FilterChips({ label, value, onChange, options }: {
  label: string; value: string; onChange: (v: string) => void; options: ChipOption[];
}) {
  if (!options.length) return null;
  const chip = (active: boolean) => (active
    ? { background: ACCENT, borderColor: ACCENT, color: '#fff' }
    : { borderColor: 'var(--color-border)', color: 'var(--color-text)' });
  return (
    <div role="group" aria-label={label} className="flex flex-wrap items-center gap-1.5">
      <span className="w-20 shrink-0 text-xs font-medium text-[var(--color-muted)]">{label}</span>
      <button type="button" aria-pressed={!value} onClick={() => onChange('')}
        className="rounded-full border px-2.5 py-0.5 text-xs" style={chip(!value)}>All</button>
      {options.map((o) => (
        <button key={o.value} type="button" aria-pressed={value === o.value} onClick={() => onChange(value === o.value ? '' : o.value)}
          disabled={!o.count && value !== o.value}
          className="rounded-full border px-2.5 py-0.5 text-xs disabled:opacity-40" style={chip(value === o.value)}>
          {o.label} <span className="opacity-70">{o.count}</span>
        </button>
      ))}
    </div>
  );
}
