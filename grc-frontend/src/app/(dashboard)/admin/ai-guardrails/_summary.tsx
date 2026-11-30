'use client';

/** The Settings summary strip: guardrail counts (click = show only those rows), last-30-day activity (click = the
    records, same matcher as the Activity page), the engines popover and the page actions passed in as children. */
import { Fragment, useEffect, useRef, useState, type ReactNode } from 'react';
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { Info } from 'lucide-react';
import { Drill } from '@/components/interactive';
import { applyLocal } from '@/lib/interactive/localEntity';
import { enc, type Filters } from '@/lib/interactive/filters';
import { T } from '@/lib/interactive/tokens';
import { GUARD_FACETS, GUARD_GET, loadGuardEvents, type GuardSettings, type GuardSettingsResponse } from '@/lib/interactive/aiGuardrails';

export type RowFilter = 'all' | 'on' | 'off' | 'locked';
const DAYS = 30;
const num = 'text-[15px] font-bold tabular-nums';

function Count({ n, label, value, show, onShow }: { n: number; label: string; value: RowFilter; show: RowFilter; onShow: (v: RowFilter) => void }) {
  const on = show === value && value !== 'all';
  return (
    <button type="button" aria-pressed={on} data-show={value} title={value === 'all' ? 'Show every guardrail' : `Show only the ${label} guardrails`}
      onClick={() => onShow(on || value === 'all' ? 'all' : value)}
      className="rounded px-1.5 py-0.5 text-[12.5px] hover:underline" style={{ color: T.ink2, background: on ? T.soft : 'transparent', boxShadow: on ? `inset 0 0 0 1px ${T.base}` : undefined }}>
      <span className={num} style={{ color: T.text }}>{n}</span> {label}
    </button>
  );
}

function Engines({ engines }: { engines: GuardSettingsResponse['engines'] }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(false); };
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false); };
    document.addEventListener('mousedown', onDown); document.addEventListener('keydown', onKey);
    return () => { document.removeEventListener('mousedown', onDown); document.removeEventListener('keydown', onKey); };
  }, [open]);
  const rows: [string, string][] = [['NeMo Guardrails', engines.nemo ?? 'Not installed: built-in rules in use'],
    ['Presidio', engines.presidio ?? 'Not installed: built-in patterns in use'], ['Policy', engines.opa]];
  return (
    <div className="relative" ref={ref}>
      <button type="button" onClick={() => setOpen((v) => !v)} aria-expanded={open} data-action="engines" title="About the engines"
        className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[12px] font-semibold hover:underline" style={{ color: T.base }}>
        <Info size={13} aria-hidden /> Engines
      </button>
      {open && (
        <div role="dialog" aria-label="About the engines" data-engines
          className="absolute left-0 top-full z-30 mt-1 w-[340px] rounded-lg border bg-white p-3 shadow-lg" style={{ borderColor: T.border }}>
          <p className="mb-1.5 text-[12px]" style={{ color: T.muted }}>The open-source engines the guardrails run on, on this server:</p>
          <dl className="grid grid-cols-[110px_minmax(0,1fr)] gap-x-2 gap-y-1 text-[12px]">
            {rows.map(([k, v]) => <Fragment key={k}><dt className="font-semibold" style={{ color: T.text }}>{k}</dt><dd className="break-words" style={{ color: T.ink2 }}>{v}</dd></Fragment>)}
          </dl>
        </div>
      )}
    </div>
  );
}

export function SummaryStrip({ d, form, show, onShow, children }: {
  d: GuardSettingsResponse; form: GuardSettings; show: RowFilter; onShow: (v: RowFilter) => void; children: ReactNode;
}) {
  const ev = useQuery({ queryKey: ['admin', 'ai-guardrails', 'events'], queryFn: loadGuardEvents });
  const win: Filters = { days: enc.range(undefined, DAYS - 1) };
  const count = (f: Filters) => (ev.data ? applyLocal(ev.data, { ...win, ...f }, GUARD_FACETS, GUARD_GET).length : null);
  const keys = Object.keys(form.guardrails);
  const on = keys.filter((k) => form.guardrails[k].enabled).length;
  const stat = (f: Filters, label: string, title: string) => {
    const n = count(f);
    return (
      <Drill entity="aiCalls" filters={{ ...win, ...f }} count={n} label={title} variant="text" data-strip-drill={label}
        className="rounded px-1.5 py-0.5 text-[12.5px]" style={{ color: T.ink2, background: 'transparent', border: 0 }}>
        <span className={num} style={{ color: n ? T.text : T.faint }}>{n ?? '…'}</span> {label}
      </Drill>
    );
  };
  return (
    <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2 rounded-xl border bg-white px-2.5 py-2" style={{ borderColor: T.border }} data-guard-summary>
      <div className="flex min-w-0 flex-wrap items-center gap-x-1 gap-y-1">
        <Count n={keys.length} label="guardrails" value="all" show={show} onShow={onShow} />
        <span style={{ color: T.faint }} aria-hidden>·</span>
        <Count n={on} label="on" value="on" show={show} onShow={onShow} />
        {keys.length - on > 0 && <><span style={{ color: T.faint }} aria-hidden>·</span><Count n={keys.length - on} label="off" value="off" show={show} onShow={onShow} /></>}
        <span style={{ color: T.faint }} aria-hidden>·</span>
        <Count n={d.locked.length} label="locked" value="locked" show={show} onShow={onShow} />
        <span className="mx-1 h-6 w-px" style={{ background: T.border }} aria-hidden />
        <Link href="/admin/ai-guardrails/activity" className="text-[12px] font-bold uppercase tracking-wide hover:underline" style={{ color: T.muted }}>{DAYS} days</Link>
        {stat({}, 'AI calls', `AI calls in the last ${DAYS} days`)}
        {stat({ decision: 'blocked' }, 'blocked', `Blocked AI calls in the last ${DAYS} days`)}
        {stat({ decision: 'redacted' }, 'hidden', `AI calls with hidden parts in the last ${DAYS} days`)}
        <span className="mx-1 h-6 w-px" style={{ background: T.border }} aria-hidden />
        <Engines engines={d.engines} />
        {!d.can_edit && <span className="rounded px-1.5 py-0.5 text-[11.5px] font-semibold" style={{ background: T.track, color: T.ink2 }} title="You can view these settings but not change them">View only</span>}
      </div>
      <div className="flex flex-wrap items-center gap-1.5">{children}</div>
    </div>
  );
}
