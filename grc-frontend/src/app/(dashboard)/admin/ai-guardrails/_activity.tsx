'use client';

/**
 * Activity tab. Every number counts the audit records (`aiCalls` entity) through the same matcher the drawer and
 * the records list use (applyLocal over GUARD_FACETS), and every number is a <Drill> to exactly those records.
 * The window (7/30/90 days) is a filter (`days=..N-1`) carried by every drill, so drawer chips say it too.
 */
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Drill, FilterChips } from '@/components/interactive';
import { useUrlFilters } from '@/lib/interactive/useUrlFilters';
import { applyLocal } from '@/lib/interactive/localEntity';
import { enc, type Filters } from '@/lib/interactive/filters';
import { T } from '@/lib/interactive/tokens';
import aiCalls from '@/lib/interactive/entities/aiCalls';
import {
  ACTIONS, DECISIONS, FEATURE_LABELS, GUARD_FACETS, GUARD_GET, GUARDRAIL_LABELS, GUARDRAIL_ORDER, WINDOW_DAYS, dayOf, loadGuardEvents, type GuardEvent,
} from '@/lib/interactive/aiGuardrails';
import { Box, DENSE } from './_box';

const WINDOWS = [7, 30, 90];
const PAGE = 100;
const money = (n: number) => `$${n.toFixed(n < 1 ? 4 : 2)}`;
const th = 'px-1.5 py-1.5 text-left text-[12px] font-bold whitespace-nowrap';
const cellBtn = 'w-full rounded px-1 py-0.5 text-right text-[12.5px] tabular-nums font-semibold';

export function GuardActivityTab() {
  const q = useQuery({ queryKey: ['admin', 'ai-guardrails', 'events'], queryFn: loadGuardEvents });
  const r = useUrlFilters('r');
  const f = useUrlFilters('f');
  const w = WINDOWS.includes(Number(r.text('w'))) ? Number(r.text('w')) : 30;
  const win: Filters = { days: enc.range(undefined, w - 1) };
  const events = useMemo(() => q.data ?? [], [q.data]);
  const match = (flt: Filters) => applyLocal(events, flt, GUARD_FACETS, GUARD_GET);
  const count = (flt: Filters) => match({ ...win, ...flt }).length;
  const base = useMemo(() => applyLocal(events, win, GUARD_FACETS, GUARD_GET), [events, w]); // eslint-disable-line react-hooks/exhaustive-deps

  if (q.isError) return <p className="p-4 text-[13px]" style={{ color: T.danger }}>Could not load the AI call records.</p>;
  if (!q.data) return <p className="p-4 text-[13px]" style={{ color: T.muted }}>Loading AI call records...</p>;

  const tokens = base.reduce((s, e) => s + e.tokens, 0);
  const cost = base.reduce((s, e) => s + (e.cost ?? 0), 0);
  const D = (flt: Filters, n: number, label: string, children?: ReactNode, cls = cellBtn) => (
    <Drill entity="aiCalls" filters={{ ...win, ...flt }} count={n} label={label} variant="cell" className={cls}
      style={{ color: n ? T.text : T.faint, background: 'transparent', border: 0 }}>{children ?? n.toLocaleString()}</Drill>
  );

  const kpi = 'text-[20px] font-bold tabular-nums leading-tight';
  return (
    <div className="flex flex-col gap-3 pb-3" data-guard-activity>
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 rounded-xl border bg-white px-1 py-1.5" style={{ borderColor: T.border }} data-guard-kpis>
        <div className="flex min-w-0 flex-wrap items-stretch">
          <Kpi label="AI calls">{D({}, base.length, 'All AI calls', undefined, kpi)}</Kpi>
          {DECISIONS.map((d) => (
            <Kpi key={d.value} label={d.label} color={d.c}>{D({ decision: d.value }, count({ decision: d.value }), d.label, undefined, kpi)}</Kpi>
          ))}
          <Kpi label="Tokens" sub={cost > 0 ? `${money(cost)} estimated` : 'cost not priced'}>
            <Drill entity="aiCalls" filters={{ ...win, has_tokens: '1' }} label="Calls that used tokens" variant="cell" className={kpi}
              style={{ color: T.text, background: 'transparent', border: 0 }}>{tokens.toLocaleString()}</Drill>
          </Kpi>
        </div>
        <div className="flex flex-wrap items-center gap-3 px-2">
          <div className="inline-flex rounded-md border bg-white p-0.5" style={{ borderColor: T.border }} role="radiogroup" aria-label="Time window">
            {WINDOWS.map((n) => (
              <button key={n} type="button" role="radio" aria-checked={w === n} data-window={n} onClick={() => r.set('w', String(n), 'replace')}
                className="rounded px-2.5 py-1 text-[12px] font-semibold" style={w === n ? { background: T.base, color: '#fff' } : { color: T.ink2 }}>
                Last {n} days
              </button>
            ))}
          </div>
        </div>
      </div>

      <div className="grid grid-cols-1 items-start gap-3 xl:grid-cols-[minmax(0,7fr)_minmax(0,6fr)]">
        <Box title="By guardrail" sub="Calls where each guardrail acted, by what it did. Click any number to see the records." data-guard-by="guardrail">
          <table className={`w-full table-fixed border-collapse ${DENSE}`}>
            <thead><tr style={{ background: T.track, color: T.ink2 }}>
              <th className={th} style={{ width: '38%' }}>Guardrail</th>
              {ACTIONS.map((a) => (
                <th key={a.value} className={`${th} !text-right`} title={a.label}>
                  {D({ action: a.value }, count({ action: a.value }), `Any guardrail: ${a.label}`, a.value === 'logged' ? 'Logged' : a.label, 'w-full text-right text-[12px] font-bold')}
                </th>
              ))}
              <th className={`${th} !text-right`}>Any</th>
            </tr></thead>
            <tbody>
              {GUARDRAIL_ORDER.map((g) => (
                <tr key={g} className="border-t" style={{ borderColor: T.line }}>
                  <td className="px-2 py-0.5 text-[12.5px] font-semibold leading-snug" style={{ color: T.text }}>{GUARDRAIL_LABELS[g]}</td>
                  {ACTIONS.map((a) => <td key={a.value}>{D({ hit: `${g}:${a.value}` }, count({ hit: `${g}:${a.value}` }), `${GUARDRAIL_LABELS[g]}: ${a.label}`)}</td>)}
                  <td>{D({ guardrail: g }, count({ guardrail: g }), `${GUARDRAIL_LABELS[g]}: any action`)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Box>

        <div className="flex min-w-0 flex-col gap-3">
          <Box title="By AI feature" sub="Calls per feature and what the guardrails did" data-guard-by="feature">
            <table className={`w-full table-fixed border-collapse ${DENSE}`}>
              <thead><tr style={{ background: T.track, color: T.ink2 }}>
                <th className={th} style={{ width: '36%' }}>AI feature</th>
                {['Calls', 'Blocked', 'Hidden', 'Warned', 'Cost'].map((h) => <th key={h} className={`${th} !text-right`}>{h}</th>)}
              </tr></thead>
              <tbody>
                {Object.keys(FEATURE_LABELS).filter((k) => count({ feature: k }) > 0).map((k) => {
                  const rows = match({ ...win, feature: k });
                  const c = rows.reduce((s, e) => s + (e.cost ?? 0), 0);
                  return (
                    <tr key={k} className="border-t" style={{ borderColor: T.line }}>
                      <td className="px-2 py-0.5 text-[12.5px] font-semibold leading-snug" style={{ color: T.text }}>{FEATURE_LABELS[k]}</td>
                      <td>{D({ feature: k }, rows.length, `${FEATURE_LABELS[k]}: all calls`)}</td>
                      {(['blocked', 'redacted', 'warned'] as const).map((dv) => <td key={dv}>{D({ feature: k, decision: dv }, count({ feature: k, decision: dv }), `${FEATURE_LABELS[k]}: ${dv}`)}</td>)}
                      <td>
                        <Drill entity="aiCalls" filters={{ ...win, feature: k, has_cost: '1' }} label={`${FEATURE_LABELS[k]}: calls with a cost`} variant="cell" className={cellBtn}
                          style={{ color: c ? T.text : T.faint, background: 'transparent', border: 0 }}>{c ? money(c) : '-'}</Drill>
                      </td>
                    </tr>
                  );
                })}
                {base.length === 0 && <tr><td colSpan={6} className="px-2 py-4 text-center text-[12.5px]" style={{ color: T.muted }}>No AI calls in this window yet.</td></tr>}
              </tbody>
            </table>
          </Box>
          <OverTime w={w} win={win} count={count} />
        </div>
      </div>

      <Records events={events} win={win} f={f} />
    </div>
  );
}

function Kpi({ label, sub, color, children }: { label: string; sub?: string; color?: string; children: ReactNode }) {
  return (
    <div className="min-w-[92px] border-r px-3 py-0.5 last:border-r-0" style={{ borderColor: T.line }} data-tile data-tile-title={label}>
      <div className="flex items-center gap-1.5 whitespace-nowrap text-[11.5px] font-bold" style={{ color: T.ink2 }}>
        {color && <i aria-hidden className="inline-block h-[9px] w-[9px] rounded-[2px]" style={{ background: color }} />}{label}
      </div>
      <div>{children}</div>
      {sub && <div className="whitespace-nowrap text-[11px]" style={{ color: T.muted }}>{sub}</div>}
    </div>
  );
}

function OverTime({ w, win, count }: { w: number; win: Filters; count: (f: Filters) => number }) {
  const days = Array.from({ length: w }, (_, i) => dayOf(new Date(Date.now() - (w - 1 - i) * 86_400_000).toISOString()));
  const totals = days.map((d) => count({ day: d }));
  const max = Math.max(1, ...totals);
  return (
    <Box title="Over time" sub="AI calls per day (UTC), coloured by result" data-guard-by="day">
      <div className="px-4 pb-2 pt-2">
        <div className="flex h-[96px] items-end gap-[2px]">
          {days.map((d, i) => (
            <div key={d} className="flex h-full min-w-0 flex-1 flex-col justify-end" title={`${d}: ${totals[i]} calls`}>
              {w <= 30 && totals[i] > 0 && (
                <Drill entity="aiCalls" filters={{ ...win, day: d }} count={totals[i]} label={`${d}: all calls`} variant="text"
                  className="mb-0.5 w-full text-center text-[10.5px] font-semibold tabular-nums" style={{ color: T.ink2, background: 'transparent', border: 0 }}>{totals[i]}</Drill>
              )}
              {DECISIONS.slice().reverse().map((dv) => {
                const n = count({ day: d, decision: dv.value });
                return n > 0 ? (
                  <Drill key={dv.value} entity="aiCalls" filters={{ ...win, day: d, decision: dv.value }} count={n} label={`${d}: ${dv.label}`} variant="mark"
                    className="block w-full" style={{ height: `${(n / max) * 72}px`, minHeight: 3, background: dv.c, border: 0, padding: 0 }}><span className="sr-only">{n}</span></Drill>
                ) : null;
              })}
            </div>
          ))}
        </div>
        <div className="mt-1 flex justify-between text-[11px]" style={{ color: T.muted }}><span>{days[0]}</span><span>{days[days.length - 1]}</span></div>
        <div className="mt-1.5 flex flex-wrap gap-3 text-[11.5px]" style={{ color: T.ink2 }}>
          {DECISIONS.map((d) => <span key={d.value} className="inline-flex items-center gap-1"><i className="inline-block h-[9px] w-[9px] rounded-[2px]" style={{ background: d.c }} />{d.label}</span>)}
        </div>
      </div>
    </Box>
  );
}

function Records({ events, win, f }: { events: GuardEvent[]; win: Filters; f: ReturnType<typeof useUrlFilters> }) {
  const [shown, setShown] = useState(PAGE);
  const ref = useRef<HTMLDivElement>(null);
  const filters = f.active ? f.filters : win;
  const rows = useMemo(() => applyLocal(events, filters, GUARD_FACETS, GUARD_GET), [events, JSON.stringify(filters)]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (f.active) ref.current?.scrollIntoView({ block: 'start' }); }, [f.active]);
  return (
    <div ref={ref}>
      <Box title="Records" sub={`${f.active ? 'Filtered' : 'All'} AI call records, newest first (last ${WINDOW_DAYS} days are kept on screen)`} data-guard-records="">
        {f.active && (
          <div className="px-4 pt-2.5">
            <FilterChips entity="aiCalls" filters={f.filters} onRemove={(k) => f.set(k, null)} onClear={() => f.clear()}>
              <b data-register-total={rows.length}>{rows.length.toLocaleString()}</b> records
            </FilterChips>
          </div>
        )}
        {!f.active && <span className="sr-only" data-register-total={rows.length}>{rows.length}</span>}
        <table className={`w-full table-fixed border-collapse ${DENSE}`}>
          <thead><tr style={{ background: T.track, color: T.ink2 }}>
            {aiCalls.columns.map((c) => <th key={c.key} className={`${th} ${c.align === 'right' ? '!text-right' : ''}`} style={{ width: c.width }}>{c.label}</th>)}
          </tr></thead>
          <tbody>
            {rows.slice(0, shown).map((e) => (
              <tr key={e.id} className="border-t align-top" style={{ borderColor: T.line }} data-record={e.id}>
                {aiCalls.columns.map((c) => <td key={c.key} className={`px-2 py-1.5 text-[12px] ${c.align === 'right' ? 'text-right' : ''}`}>{c.render(e, { q: '' })}</td>)}
              </tr>
            ))}
            {rows.length === 0 && <tr><td colSpan={aiCalls.columns.length} className="px-2 py-6 text-center text-[12.5px]" style={{ color: T.muted }}>No records match.</td></tr>}
          </tbody>
        </table>
        {rows.length > shown && (
          <div className="border-t px-4 py-2 text-center" style={{ borderColor: T.line }}>
            <button type="button" onClick={() => setShown((s) => s + PAGE)} className="text-[12.5px] font-semibold" style={{ color: T.base }}>
              Show {Math.min(PAGE, rows.length - shown)} more of {rows.length.toLocaleString()}
            </button>
          </div>
        )}
      </Box>
    </div>
  );
}
