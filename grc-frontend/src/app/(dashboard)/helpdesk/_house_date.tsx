"use client";

/**
 * The house date-only input: the browser's own date picker (keyboard and calendar keep working), but the
 * value reads "1 Dec 2026" like every other Help Desk date instead of the locale's "12/01/2026".
 * Date-only twin of reports/HouseDateTimeInput. Private file: not a route.
 */
import type { InputHTMLAttributes } from "react";
import { Input } from "./_admin";
import { fmtDate } from "./_dates";

export function HouseDateInput({ value, onChange, label, ...rest }: {
  value: string; onChange: (v: string) => void; label: string;
} & Omit<InputHTMLAttributes<HTMLInputElement>, "value" | "onChange" | "type">) {
  const shown = /^\d{4}-\d{2}-\d{2}$/.test(value) ? fmtDate(value, "") : "";
  return (
    <div className="relative">
      <Input {...rest} type="date" aria-label={label} value={value} onChange={(e) => onChange(e.target.value)}
        className={`peer ${shown ? "!text-transparent focus:!text-[#0F172A]" : ""}`} />
      {shown && (
        <span aria-hidden className="pointer-events-none absolute inset-y-0 left-3 flex items-center text-[13px] text-[#0F172A] peer-focus:hidden">{shown}</span>
      )}
    </div>
  );
}
