'use client';

/** Request log: one row per AI call CAIVA made (metadata only), filtered by feature, module, model, user, status,
 *  guardrail decision and date, searched, paged and sorted. Administrators also search prompt and reply text
 *  (within the chosen dates) and delete content or whole calls, for the selected rows or everything matching. */
import { useEffect, useMemo, useState } from 'react';
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ChevronLeft, ChevronRight, Search, Trash2, X } from 'lucide-react';
import { DecisionChip, Empty, Failed, Loading, OutcomeChip, Segmented, TD, TH, btn, compact, errText, input, ms, usd, when } from '@/components/ai/ui';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Box, DENSE } from '../ai-guardrails/_box';
import { confirmDialog } from '../../helpdesk/_confirm';
import { QK, deleteCalls, getCalls, type CallRow, type DeleteLevel, type Facets, type Range } from './_api';

export const RANGES = [{ value: '24h', label: '24 h' }, { value: '7d', label: '7 days' }, { value: '30d', label: '30 days' }] as const;
const PAGE_SIZE = 25;
const FILTERS = ['feature', 'module', 'model', 'user', 'outcome', 'decision'] as const;
type FilterKey = (typeof FILTERS)[number];
type Filters = Partial<Record<FilterKey | 'q', string>>;
const LABEL: Record<FilterKey, string> = { feature: 'Feature', module: 'Module', model: 'Model', user: 'User', outcome: 'Status', decision: 'Guardrail' };

function useDebounced(v: string, delay = 350) {
  const [d, setD] = useState(v);
  useEffect(() => { const t = setTimeout(() => setD(v), delay); return () => clearTimeout(t); }, [v, delay]);
  return d;
}

function Pick({ label, value, onChange, options }: {
  label: string; value: string | undefined; onChange: (v: string) => void; options: { value: string; label: string }[];
}) {
  return (
    <select aria-label={label} value={value ?? ''} onChange={(e) => onChange(e.target.value)}
      className={`${input} ${focusRing} max-w-[180px] py-1 text-[12.5px]`} style={{ borderColor: value ? T.base : T.border, color: value ? T.base : T.ink2 }}>
      <option value="">{label}: all</option>
      {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
    </select>
  );
}

function pickers(f: Facets | undefined): Record<FilterKey, { value: string; label: string }[]> {
  const o = (xs: string[] | undefined) => (xs ?? []).map((x) => ({ value: x, label: x }));
  return {
    feature: (f?.features ?? []).map((x) => ({ value: x.key, label: x.label })), module: o(f?.modules), model: o(f?.models), user: o(f?.users),
    outcome: [{ value: 'ok', label: 'OK' }, { value: 'error', label: 'Error' }, { value: 'blocked', label: 'Blocked' }],
    decision: ['allowed', 'warned', 'redacted', 'blocked', 'observed'].map((v) => ({ value: v, label: v[0].toUpperCase() + v.slice(1) })),
  };
}

/** A date input's day as UTC ISO (start of the day, or the start of the next day for an end). */
const dayIso = (v: string, next = false) => (v ? new Date(new Date(`${v}T00:00:00`).getTime() + (next ? 86_400_000 : 0)).toISOString() : '');

export function CallsTab({ preset, openCall }: { preset: Record<string, string>; openCall: (id: number) => void }) {
  const qc = useQueryClient();
  const [range, setRange] = useState<Range>((['24h', '7d', '30d'] as const).find((r) => r === preset.range) ?? '24h');
  const [from, setFrom] = useState('');
  const [to, setTo] = useState('');
  const [filters, setFilters] = useState<Filters>(() => {
    const out: Filters = {};
    for (const k of FILTERS) if (preset[k]) out[k] = preset[k];
    return out;
  });
  const [text, setText] = useState('');
  const [contentText, setContentText] = useState('');
  const q = useDebounced(text.trim());
  const cq = useDebounced(contentText.trim());
  const [paging, setPaging] = useState({ base: '', page: 1 });
  const [sort, setSort] = useState('-occurred_at');
  const [selected, setSelected] = useState<Set<number>>(new Set());

  const base = useMemo(() => {
    const f: Record<string, string> = from ? { start: dayIso(from), ...(to ? { end: dayIso(to, true) } : {}) } : { range };
    if (!from && to) f.end = dayIso(to, true);
    for (const k of FILTERS) if (filters[k]) f[k] = filters[k] as string;
    if (q) f.q = q;
    if (cq) f.content_q = cq;
    return f;
  }, [range, from, to, filters, q, cq]);
  // A filter change shows page 1 in the same render, so no request goes out for a page the new filter lacks.
  const baseKey = JSON.stringify(base);
  const page = paging.base === baseKey ? paging.page : 1;
  const setPage = (f: (p: number) => number) => setPaging({ base: baseKey, page: f(page) });
  useEffect(() => { setSelected(new Set()); }, [baseKey]);
  const params = { ...base, page, page_size: PAGE_SIZE, sort };
  const r = useQuery({ queryKey: QK.calls(params), queryFn: () => getCalls(params), placeholderData: keepPreviousData, refetchInterval: 60_000 });
  const d = r.data;
  const admin = !!d?.can_read_content;
  const opts = pickers(d?.facets);
  const pages = d ? Math.max(1, Math.ceil(d.total / PAGE_SIZE)) : 1;
  const active = FILTERS.filter((k) => filters[k]).length + (q ? 1 : 0) + (cq ? 1 : 0) + (from || to ? 1 : 0);
  const period = from || to ? `${from || 'the start'} to ${to || 'now'}` : RANGES.find((x) => x.value === range)?.label;

  const del = useMutation({
    mutationFn: ({ level, ids, n }: { level: DeleteLevel; ids: number[] | null; n: number }) => deleteCalls(level, ids ? { ids } : { filter: base, expected: n }),
    onSuccess: () => { setSelected(new Set()); qc.invalidateQueries({ queryKey: ['ai-calls'] }); },
  });
  const askDelete = async (level: DeleteLevel) => {
    if (!d) return;
    const ids = selected.size ? Array.from(selected) : null;
    const n = ids ? ids.length : d.total;
    const which = ids ? `the ${n.toLocaleString()} selected call${n === 1 ? '' : 's'}` : `all ${n.toLocaleString()} call${n === 1 ? '' : 's'} matching the current filters (${period})`;
    const ok = await confirmDialog(level === 'content'
      ? { title: 'Delete prompts and replies', danger: true, confirmLabel: `Delete ${n.toLocaleString()} prompt${n === 1 ? '' : 's'} and replies`,
          message: `The stored prompt and reply of ${which} will be removed for good. Their metrics (time, tokens, cost, status) stay, so totals do not change.` }
      : { title: 'Delete calls', danger: true, confirmLabel: `Delete ${n.toLocaleString()} call${n === 1 ? '' : 's'}`,
          message: `${which[0].toUpperCase()}${which.slice(1)} will be removed for good, with their stored prompts and replies. Counts, tokens and cost drop accordingly.` });
    if (ok) del.mutate({ level, ids, n });
  };
  const toggle = (id: number) => setSelected((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const pageIds = d?.items.map((x) => x.id) ?? [];
  const allOnPage = pageIds.length > 0 && pageIds.every((id) => selected.has(id));
  const sortBy = (k: string) => setSort((s) => (s === `-${k}` ? k : `-${k}`));
  const clear = () => { setFilters({}); setText(''); setContentText(''); setFrom(''); setTo(''); };

  return (
    <div className="flex flex-col gap-3 pb-4" data-ai-calls-log>
      <div className="flex flex-wrap items-center gap-2">
        <Segmented label="Time range" value={range} options={RANGES} onChange={(v) => { setRange(v); setFrom(''); setTo(''); }} />
        <label className="flex items-center gap-1 text-[12px]" style={{ color: T.ink2 }}>
          From <input type="date" value={from} max={to || undefined} onChange={(e) => setFrom(e.target.value)} aria-label="From date"
            className={`${input} ${focusRing} py-1 text-[12.5px]`} style={{ borderColor: from ? T.base : T.border }} />
        </label>
        <label className="flex items-center gap-1 text-[12px]" style={{ color: T.ink2 }}>
          To <input type="date" value={to} min={from || undefined} onChange={(e) => setTo(e.target.value)} aria-label="To date"
            className={`${input} ${focusRing} py-1 text-[12.5px]`} style={{ borderColor: to ? T.base : T.border }} />
        </label>
        <label className="relative">
          <span className="sr-only">Search call id, request id, callsite, user or page</span>
          <Search size={14} className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2" style={{ color: T.muted }} aria-hidden />
          <input value={text} onChange={(e) => setText(e.target.value)} placeholder="Request id, callsite, user, page" maxLength={100}
            className={`${input} ${focusRing} w-[210px] py-1 pl-7 text-[12.5px]`} style={{ borderColor: T.border }} />
        </label>
        {admin && (
          <label className="relative" title="Searches the stored prompt and reply text within the chosen dates">
            <span className="sr-only">Search prompt and reply text</span>
            <Search size={14} className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2" style={{ color: T.base }} aria-hidden />
            <input value={contentText} onChange={(e) => setContentText(e.target.value)} placeholder="Text in prompts and replies" maxLength={200}
              className={`${input} ${focusRing} w-[220px] py-1 pl-7 text-[12.5px]`} style={{ borderColor: contentText ? T.base : T.border }} />
          </label>
        )}
      </div>
      {admin && contentText && (
        <p className="text-[12px]" style={{ color: T.muted }} data-content-search-note>
          Searching prompt and reply text reads every stored call in the chosen dates, so it can be slow on a very large log. Narrow the dates to speed it up.
        </p>
      )}
      <div className="flex flex-wrap items-center gap-2">
        {FILTERS.map((k) => (
          <Pick key={k} label={LABEL[k]} value={filters[k]} options={opts[k]} onChange={(v) => setFilters((f) => ({ ...f, [k]: v || undefined }))} />
        ))}
        {active > 0 && (
          <button type="button" className={`${btn} inline-flex items-center gap-1`} style={{ borderColor: T.border, color: T.ink2 }} onClick={clear}>
            <X size={13} aria-hidden /> Clear filters
          </button>
        )}
      </div>

      {admin && d && d.total > 0 && (
        <div className="flex flex-wrap items-center gap-2 rounded-lg border px-3 py-2 text-[12.5px]" style={{ borderColor: T.border, background: T.soft }} data-bulk>
          <span style={{ color: T.ink2 }}>
            {selected.size ? <><b>{selected.size.toLocaleString()}</b> selected</> : <>No rows selected: actions apply to all <b>{d.total.toLocaleString()}</b> matching</>}
          </span>
          <span className="flex-1" />
          <button type="button" className={`${btn} inline-flex items-center gap-1.5`} style={{ borderColor: '#FECACA', color: T.danger, background: '#fff' }}
            disabled={del.isPending} onClick={() => askDelete('content')}>
            <Trash2 size={13} aria-hidden /> Delete prompts and replies
          </button>
          <button type="button" className={`${btn} inline-flex items-center gap-1.5`} style={{ borderColor: T.danger, color: '#fff', background: T.danger }}
            disabled={del.isPending} onClick={() => askDelete('request')}>
            <Trash2 size={13} aria-hidden /> Delete calls
          </button>
          {selected.size > 0 && (
            <button type="button" className={btn} style={{ borderColor: T.border, color: T.ink2, background: '#fff' }} onClick={() => setSelected(new Set())}>Clear selection</button>
          )}
        </div>
      )}
      {del.isError && <Failed message={errText(del.error, 'delete')} />}
      {del.isSuccess && <p role="status" className="text-[12.5px]" style={{ color: T.success }}>Deleted {del.data.deleted.toLocaleString()}.</p>}

      <Box title="AI calls" sub={d ? `${d.total.toLocaleString()} in this view${d.capture ? '' : ' · prompt and reply capture is off'} · pentest calls are passed through without the gateway and are counted on the Usage tab only` : undefined}>
        {r.isError ? <div className="p-3"><Failed message={errText(r.error, 'view')} onRetry={() => r.refetch()} /></div>
          : !d ? <Loading what="the AI calls" />
            : !d.items.length ? (
              <Empty title={active ? 'No calls match these filters.' : 'No AI calls in this range.'}>
                {active ? 'Clear a filter or widen the dates.' : 'Every AI call a CAIVA feature makes shows here within seconds.'}
              </Empty>
            ) : (
              <div className="overflow-x-auto">
                <table className={`w-full min-w-[1040px] table-fixed border-collapse ${DENSE}`}>
                  <colgroup>
                    {admin && <col style={{ width: 36 }} />}
                    <col style={{ width: 128 }} /><col /><col style={{ width: '13%' }} /><col style={{ width: '14%' }} /><col style={{ width: 150 }} />
                    <col style={{ width: 92 }} /><col style={{ width: 70 }} /><col style={{ width: 80 }} /><col style={{ width: 88 }} />
                  </colgroup>
                  <thead>
                    <tr>
                      {admin && (
                        <th className={TH}>
                          <input type="checkbox" aria-label="Select every row on this page" checked={allOnPage} className={focusRing}
                            onChange={() => setSelected((s) => { const n = new Set(s); pageIds.forEach((id) => (allOnPage ? n.delete(id) : n.add(id))); return n; })} />
                        </th>
                      )}
                      {[['occurred_at', 'When'], [null, 'Feature · module'], [null, 'User'], [null, 'Model'], [null, 'Status'],
                        ['tokens', 'Tokens in / out'], ['cost_usd', 'Cost'], ['latency_ms', 'Latency'], [null, 'Guardrails']].map(([k, l]) => (
                        <th key={l} className={`${TH} ${['tokens', 'cost_usd', 'latency_ms'].includes(k ?? '') ? 'text-right' : ''}`}
                          aria-sort={k && sort.replace('-', '') === k ? (sort.startsWith('-') ? 'descending' : 'ascending') : undefined}>
                          {k ? (
                            <button type="button" className={`font-[inherit] uppercase hover:underline ${focusRing}`} onClick={() => sortBy(k)}>
                              {l}{sort.replace('-', '') === k ? (sort.startsWith('-') ? ' ↓' : ' ↑') : ''}
                            </button>
                          ) : l}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {d.items.map((x: CallRow) => (
                      <tr key={x.id} className="cursor-pointer border-b border-[#EEF1F4] last:border-0 hover:bg-[#F8FAFC]" onClick={() => openCall(x.id)}
                        style={selected.has(x.id) ? { background: '#F3F8FD' } : undefined} data-call-row={x.outcome}>
                        {admin && (
                          <td className={TD} onClick={(e) => e.stopPropagation()}>
                            <input type="checkbox" aria-label={`Select AI call ${x.id}`} checked={selected.has(x.id)} onChange={() => toggle(x.id)} className={focusRing} />
                          </td>
                        )}
                        <td className={`${TD} tabular-nums`}>
                          <button type="button" onClick={(e) => { e.stopPropagation(); openCall(x.id); }} aria-label={`Open AI call ${x.id}`}
                            className={`text-left hover:underline ${focusRing}`} style={{ color: T.base }}>{when(x.created_at)}</button>
                        </td>
                        <td className={`${TD} truncate`} title={`${x.feature_label}${x.module ? ` · ${x.module}` : ''}`}>
                          <span style={{ color: T.text }}>{x.feature_label}</span>{x.module && <span style={{ color: T.muted }}> · {x.module}</span>}
                        </td>
                        <td className={`${TD} truncate`} title={x.user ?? 'System'}>{x.user ?? <span style={{ color: T.muted }}>System</span>}</td>
                        <td className={`${TD} truncate`} title={x.model ?? undefined}>{x.model ?? '—'}</td>
                        <td className={TD}>
                          <span className="inline-flex max-w-full items-center gap-1.5">
                            <OutcomeChip outcome={x.outcome} />
                            {x.error_class && <span className="truncate text-[11.5px]" style={{ color: T.muted }} title={x.error_class}>{x.error_class}</span>}
                          </span>
                        </td>
                        <td className={`${TD} text-right tabular-nums`}>{`${compact(x.tokens_in)} / ${compact(x.tokens_out)}`}</td>
                        <td className={`${TD} text-right tabular-nums`}>{usd(x.cost_usd)}</td>
                        <td className={`${TD} text-right tabular-nums`}>{ms(x.latency_ms)}</td>
                        <td className={TD}><DecisionChip decision={x.guardrail_decision} /></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
        {d && d.total > PAGE_SIZE && (
          <div className="flex items-center justify-end gap-2 border-t px-3 py-2 text-[12px]" style={{ borderColor: T.border, color: T.ink2 }}>
            <span className="tabular-nums">Page {page} of {pages}</span>
            <button type="button" className={`${btn} inline-flex items-center`} style={{ borderColor: T.border }} disabled={page <= 1}
              onClick={() => setPage((p) => p - 1)} aria-label="Previous page"><ChevronLeft size={14} aria-hidden /></button>
            <button type="button" className={`${btn} inline-flex items-center`} style={{ borderColor: T.border }} disabled={page >= pages}
              onClick={() => setPage((p) => p + 1)} aria-label="Next page"><ChevronRight size={14} aria-hidden /></button>
          </div>
        )}
      </Box>
    </div>
  );
}
