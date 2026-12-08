'use client';

// Report Builder "Dataset" selector: a themed dropdown with one module icon per
// dataset (a native <select> can't show icons). Closes on pick, outside click or Esc.
import React, { useEffect, useRef, useState } from 'react';
import {
  Activity, Check, ChevronDown, ClipboardCheck, Crosshair, Database, KeyRound, Landmark,
  LifeBuoy, Package, Radar, ScanLine, Server, Shield, ShieldAlert, Sparkles, Target, type LucideIcon,
} from 'lucide-react';

const DATASET_ICONS: Record<string, LucideIcon> = {
  vulnerabilities: Shield,
  assets: Server,
  cis_results: ClipboardCheck,
  helpdesk_tickets: LifeBuoy,
  helpdesk_tat: LifeBuoy,
  sbp_inventory: Landmark,
  discovery: Radar,
  pentest_findings: Crosshair,
  software_inventory: Package,
  pentest_scans: ScanLine,
  ctem_scopes: Target,
  risk_posture: Activity,
  licenses: KeyRound,
  advisories: ShieldAlert,
  ai_inventory: Sparkles,
  ai_usage_exposure: Sparkles,
  llm_evaluations: Sparkles,
};

export interface DatasetOption {
  value: string;
  label: string;
}

function DatasetIcon({ value, active }: { value: string; active?: boolean }) {
  const Icon = DATASET_ICONS[value] ?? (value.startsWith('hd_std_') ? LifeBuoy : Database);
  return (
    <span
      className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-lg ${
        active ? 'bg-[var(--color-base)] text-white' : 'bg-[var(--color-base)]/10 text-[var(--color-base)]'
      }`}
    >
      <Icon size={15} strokeWidth={2} aria-hidden />
    </span>
  );
}

export default function DatasetPicker({
  value,
  options,
  onChange,
}: {
  value: string;
  options: DatasetOption[];
  onChange: (value: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && setOpen(false);
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  const selected = options.find((o) => o.value === value);

  return (
    <div ref={ref} className="relative">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label="Dataset"
        className={`flex w-full items-center gap-2.5 rounded-lg border bg-[var(--color-surface)] px-2.5 py-1.5 text-left text-sm font-medium text-[var(--color-text)] transition-colors ${
          open ? 'border-[var(--color-base)] ring-2 ring-[var(--color-base)]/15' : 'border-[var(--color-border)]'
        }`}
      >
        {selected && <DatasetIcon value={selected.value} />}
        <span className="flex-1 truncate" title={selected?.label}>{selected?.label ?? 'Choose a dataset'}</span>
        <ChevronDown
          size={16}
          className={`shrink-0 text-[var(--color-muted)] transition-transform ${open ? 'rotate-180' : ''}`}
          aria-hidden
        />
      </button>

      {open && (
        <ul
          role="listbox"
          aria-label="Dataset"
          className="absolute left-0 z-40 mt-1.5 w-max min-w-full max-h-80 overflow-y-auto rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] p-1.5 shadow-lg"
        >
          {options.map((o) => {
            const on = o.value === value;
            return (
              <li key={o.value} role="option" aria-selected={on}>
                <button
                  type="button"
                  onClick={() => {
                    onChange(o.value);
                    setOpen(false);
                  }}
                  className={`flex w-full items-center gap-2.5 rounded-lg px-2 py-1.5 text-left text-sm ${
                    on
                      ? 'bg-[var(--color-base)]/10 font-semibold text-[var(--color-base)]'
                      : 'text-[var(--color-text)] hover:bg-slate-100'
                  }`}
                >
                  <DatasetIcon value={o.value} active={on} />
                  <span className="flex-1 whitespace-nowrap pr-2">{o.label}</span>
                  {on && <Check size={15} className="shrink-0" aria-hidden />}
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
