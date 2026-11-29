'use client';

// The browser's own date-time picker (the same one every Help Desk date-time field uses), but
// shown in the house format ("1 Dec 2026, 08:00") instead of the browser locale's
// "12/01/2026 08:00 AM". While focused, the native segments show so keyboard editing works.
import React from 'react';
import { fmtDate } from './dates';
import { inputCls } from './shared';

/** 'YYYY-MM-DDTHH:MM' wall-clock -> "1 Dec 2026, 08:00" ('' when blank/invalid). */
export function fmtLocalValue(v: string): string {
  const m = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})/.exec(v);
  return m ? `${fmtDate(m[1])}, ${m[2]}` : '';
}

export default function HouseDateTimeInput({ value, onChange, label }: {
  value: string; onChange: (v: string) => void; label: string;
}) {
  const shown = fmtLocalValue(value);
  return (
    <div className="relative">
      <input
        type="datetime-local"
        aria-label={label}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className={`${inputCls} peer ${shown ? '!text-transparent focus:!text-[var(--color-text)]' : ''}`}
      />
      {shown && (
        <span aria-hidden className="pointer-events-none absolute inset-y-0 left-[11px] flex items-center text-sm text-[var(--color-text)] peer-focus:hidden">
          {shown}
        </span>
      )}
    </div>
  );
}
