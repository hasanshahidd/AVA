'use client';

/** The monitoring tabs' compact controls: one "Date range" button (Last 15 min / 1 h / 24 h, or Custom dates with a
 *  from / to calendar) and the small menu both it and the Sessions list's Filter button open. Private. */
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { CalendarDays, ChevronDown } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import { RANGES, type Range } from './_api';
import { RANGE_MS } from './_older';
import { btn, dayTime, fromLocalInput, toLocalInput } from './_ui';

/** A button that opens a small menu under it; Esc or a click outside closes it. */
export function Popover({ label, active, children, width = 260, data, right = false }: {
  /** right: the menu opens from the button's right edge (a button at the right end of a row) */
  label: ReactNode; active?: boolean; children: (close: () => void) => ReactNode; width?: number; data?: string; right?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return undefined;
    const out = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false); };
    document.addEventListener('mousedown', out);
    return () => document.removeEventListener('mousedown', out);
  }, [open]);
  return (
    <div ref={box} className="relative" onKeyDown={(e) => { if (e.key === 'Escape') setOpen(false); }} data-popover={data}>
      <button type="button" onClick={() => setOpen((v) => !v)} aria-expanded={open} aria-haspopup="menu"
        className={`inline-flex h-[28px] items-center gap-1.5 rounded-md border px-2.5 text-[12px] font-semibold ${focusRing}`}
        style={active ? { borderColor: T.base, background: T.soft, color: T.base } : { borderColor: T.border, background: '#fff', color: T.ink2 }}>
        {label}<ChevronDown size={13} aria-hidden />
      </button>
      {open && (
        <div role="menu" className={`absolute ${right ? 'right-0' : 'left-0'} top-[32px] z-40 rounded-lg border bg-white p-1.5 shadow-lg`} style={{ borderColor: T.border, width }}>
          {children(() => setOpen(false))}
        </div>
      )}
    </div>
  );
}

/** A radio row of a menu. */
export function Choice({ on, onClick, children }: { on: boolean; onClick: () => void; children: ReactNode }) {
  return (
    <button type="button" role="menuitemradio" aria-checked={on} onClick={onClick}
      className={`flex w-full items-center gap-2 rounded-md px-2 py-1 text-left text-[12.5px] hover:bg-[#F1F4F6] ${focusRing}`} style={{ color: T.text }}>
      <span className="flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded-full border" style={{ borderColor: on ? T.base : T.border }} aria-hidden>
        {on && <span className="h-2 w-2 rounded-full" style={{ background: T.base }} />}
      </span>
      {children}
    </button>
  );
}
export const menuHead = 'px-2 pb-0.5 pt-1.5 text-[10.5px] font-bold uppercase tracking-[.05em]';

const QUICK: { v: Range; label: string }[] = [{ v: '15m', label: 'Last 15 min' }, { v: '1h', label: 'Last 1 h' }, { v: '24h', label: 'Last 24 h' }];
/** The shortest preset that reaches back to `since` (the tabs that only take a preset read this). */
export function coverRange(since: string): Range {
  const back = Date.now() - new Date(since).getTime();
  return RANGES.map((r) => r.value).find((k) => RANGE_MS[k] >= back) ?? '90d';
}

/** A custom range: since / until (ISO, until empty = now). */
export type Custom = { since: string; until?: string } | null;

function CustomForm({ custom, onApply }: { custom: Custom; onApply: (since: string, until?: string) => void }) {
  const [from, setFrom] = useState(toLocalInput(custom?.since));
  const [to, setTo] = useState(toLocalInput(custom?.until));
  // either calendar may pick any day up to now; picked the wrong way round, the two ends are swapped on Apply
  const [lo, hi] = from && to && from > to ? [to, from] : [from, to];
  const now = toLocalInput(new Date().toISOString());
  const bad = !!lo && !!hi && lo === hi;
  const cls = `h-[30px] w-full rounded-md border bg-white px-2 text-[12.5px] tabular-nums ${focusRing}`;
  const since = fromLocalInput(lo);
  return (
    <div role="group" aria-label="Custom dates" className="flex flex-col gap-1.5 border-t px-2 pb-1 pt-2" style={{ borderColor: T.line }} data-custom-range>
      <label className="flex flex-col gap-0.5 text-[11px] font-semibold" style={{ color: T.ink2 }}>
        From
        <input type="datetime-local" className={cls} style={{ borderColor: T.border, color: T.text }} value={from} max={now} onChange={(e) => setFrom(e.target.value)} />
      </label>
      <label className="flex flex-col gap-0.5 text-[11px] font-semibold" style={{ color: T.ink2 }}>
        To (empty = now)
        <input type="datetime-local" className={cls} style={{ borderColor: T.border, color: T.text }} value={to} max={now} onChange={(e) => setTo(e.target.value)} />
      </label>
      {bad && <p role="alert" className="m-0 text-[11.5px]" style={{ color: T.danger }}>&quot;From&quot; and &quot;To&quot; are the same time.</p>}
      <button type="button" className={`${btn} !py-1`} style={{ borderColor: T.base, background: T.base, color: '#fff' }} disabled={!since || bad}
        onClick={() => since && onApply(since, fromLocalInput(hi))}>Apply</button>
    </div>
  );
}

/** "Last 24 h ▾": the range in one small button; Custom dates opens a from / to calendar in the menu. */
export function DateRange({ range, custom, onPick, onCustom }: {
  range: Range; custom: Custom; onPick: (r: Range) => void; onCustom: (since: string, until?: string) => void;
}) {
  const [form, setForm] = useState(false);
  const label = custom ? `${dayTime(custom.since)} – ${custom.until ? dayTime(custom.until) : 'now'}`
    : QUICK.find((q) => q.v === range)?.label ?? `Last ${RANGES.find((r) => r.value === range)?.label ?? range}`;
  return (
    <Popover data="date-range" label={<><CalendarDays size={13} aria-hidden style={{ color: T.base }} /><span className="sr-only">Date range: </span>{label}</>}>
      {(close) => (
        <>
          <p className={menuHead} style={{ color: T.muted }}>Date range</p>
          {QUICK.map((q) => <Choice key={q.v} on={!custom && range === q.v} onClick={() => { setForm(false); onPick(q.v); close(); }}>{q.label}</Choice>)}
          <Choice on={!!custom || form} onClick={() => setForm(true)}>Custom dates…</Choice>
          {(form || custom) && <CustomForm custom={custom} onApply={(s, u) => { onCustom(s, u); setForm(false); close(); }} />}
        </>
      )}
    </Popover>
  );
}
