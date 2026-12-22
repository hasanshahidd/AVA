'use client';

/** Request log tab: one row per gateway call (metadata only) with the PC it came from, sorting by the When and Latency
 *  headings, search, paging and four filters (account, status, key, model; the rest under "More filters"). The account
 *  is CAIVA's own model or one of the organization's own AI accounts. Administrators
 *  also search prompt and reply text (within the chosen time window) and delete content or whole requests for the
 *  rows they tick. Opening a row shows its detail drawer. Status "Refused" lists calls stopped before reaching a
 *  model: wrong, revoked or expired keys and blocked PCs. */
import { useEffect, useMemo, useState } from 'react';
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ChevronLeft, ChevronRight, Search, Trash2, X } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Box, DENSE } from '../../admin/ai-guardrails/_box';
import { confirmDialog } from '../../helpdesk/_confirm';
import { QK, deleteRequests, errText, errorLabel, getKeys, getRequests, type DeleteLevel, type Facets, type Range, type RequestRow } from './_api';
import { RANGES } from './_overview';
import { DecisionChip, Empty, Failed, Loading, OutcomeChip, Segmented, TD, TH, btn, compact, input, ms, when } from '@/components/ai/ui';
import { Cost, Machine } from './_parts';
import { FailedOver } from './_failover';
import { RefusedTable } from './_refused';
import { BrandLogo } from '@/components/ui/BrandLogo';

const PAGE_SIZE = 25;
const FILTERS = ['account', 'outcome', 'host_id', 'key_id', 'app_tag', 'route', 'model', 'error_class', 'guardrail', 'endpoint'] as const;
const MAIN: readonly FilterKey[] = ['account', 'outcome', 'key_id', 'route'];
type FilterKey = (typeof FILTERS)[number];
type Filters = Partial<Record<FilterKey | 'q' | 'content_q', string>>;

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
      className={`${input} ${focusRing} max-w-[170px] py-1 text-[12.5px]`} style={{ borderColor: value ? T.base : T.border, color: value ? T.base : T.ink2 }}>
      <option value="">{label}: all</option>
      {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
    </select>
  );
}

function pickers(f: Facets | undefined) {
  const o = (xs: string[] | undefined, lbl = (x: string) => x) => (xs ?? []).map((x) => ({ value: x, label: lbl(x) }));
  return {
    account: [{ value: 'caiva', label: "CAIVA's own model" }, { value: 'own', label: 'All your own accounts' },
      ...(f?.accounts ?? []).filter((a) => a.kind === 'own').map((a) => ({ value: String(a.id), label: `Your account: ${a.name}` }))],
    outcome: [{ value: 'ok', label: 'OK' }, { value: 'error', label: 'Error' }, { value: 'blocked', label: 'Blocked by a guardrail' },
      { value: 'refused', label: 'Refused (key or PC)' }],
    key_id: (f?.keys ?? []).map((k) => ({ value: String(k.id), label: k.name })),
    host_id: (f?.hosts ?? []).map((h) => ({ value: String(h.id), label: h.name })),
    app_tag: o(f?.apps), route: o(f?.routes), model: o(f?.models), error_class: o(f?.error_classes, errorLabel),
    guardrail: ['allowed', 'warned', 'redacted', 'blocked', 'observed'].map((v) => ({ value: v, label: v[0].toUpperCase() + v.slice(1) })),
    endpoint: [{ value: 'chat', label: 'Chat' }, { value: 'embeddings', label: 'Embeddings' }, { value: 'models', label: 'Models list' }],
  } satisfies Record<FilterKey, { value: string; label: string }[]>;
}

const LABEL: Record<FilterKey, string> = {
  account: 'Account', outcome: 'Status', host_id: 'PC / server', key_id: 'Key', app_tag: 'App', route: 'Model', model: 'Model used', error_class: 'Error', guardrail: 'Guardrail', endpoint: 'Endpoint',
};

export function RequestsTab({ preset, openRequest }: { preset: Record<string, string>; openRequest: (id: number) => void }) {
  const qc = useQueryClient();
  const [range, setRange] = useState<Range>((['24h', '7d', '30d'] as const).find((r) => r === preset.range) ?? '24h');
  const [filters, setFilters] = useState<Filters>(() => {
    const out: Filters = {};
    for (const k of [...FILTERS, 'q'] as const) if (preset[k]) out[k] = preset[k];
    return out;
  });
  const [text, setText] = useState(preset.q ?? '');
  const [contentText, setContentText] = useState('');
  const q = useDebounced(text.trim());
  const cq = useDebounced(contentText.trim());
  const [paging, setPaging] = useState({ base: '', page: 1 });
  const [sort, setSort] = useState(preset.sort === '-latency_ms' ? '-latency_ms' : '-created_at');
  const [more, setMore] = useState(() => FILTERS.some((k) => !MAIN.includes(k) && preset[k]));
  const refusedView = filters.outcome === 'refused';
  const [selected, setSelected] = useState<Set<number>>(new Set());

  const base = useMemo(() => {
    const f: Record<string, string> = { range };
    for (const k of FILTERS) if (filters[k]) f[k] = filters[k] as string;
    if (q) f.q = q;
    if (cq) f.content_q = cq;
    return f;
  }, [range, filters, q, cq]);
  // A new filter starts on page 1 in the same render (an effect would first fetch the old page number).
  const baseKey = JSON.stringify(base);
  const page = paging.base === baseKey ? paging.page : 1;
  const setPage = (f: (p: number) => number) => setPaging({ base: baseKey, page: f(page) });
  useEffect(() => { setSelected(new Set()); }, [baseKey]);
  const params = { ...base, page, page_size: PAGE_SIZE, sort };
  const r = useQuery({ queryKey: QK.requests(params), queryFn: () => getRequests(params), placeholderData: keepPreviousData, refetchInterval: 60_000, enabled: !refusedView });
  const d = r.data;
  const admin = !!d?.can_read_content;
  // The server sends the filter choices with page 1 only; keep the last ones while paging.
  const [facets, setFacets] = useState<Facets | undefined>();
  useEffect(() => { if (d?.facets) setFacets(d.facets); }, [d?.facets]);
  // Opened straight on Refused, no request page (and so no facets) has loaded: the key choices come from the key list.
  const keyList = useQuery({ queryKey: QK.keys, queryFn: getKeys, enabled: refusedView && !facets });
  const opts = pickers(facets ?? (keyList.data && { keys: keyList.data.keys.map((k) => ({ id: k.id, name: k.name })), apps: [], routes: [], models: [], providers: [], error_classes: [], hosts: [] }));
  const pages = d ? Math.max(1, Math.ceil(d.total / PAGE_SIZE)) : 1;
  const active = FILTERS.filter((k) => filters[k]).length + (q ? 1 : 0) + (cq ? 1 : 0);

  const del = useMutation({
    mutationFn: ({ level, ids }: { level: DeleteLevel; ids: number[] | null }) =>
      deleteRequests(level, ids ? { ids } : { filter: base, expected: d?.total ?? 0 }),
    onSuccess: () => { setSelected(new Set()); qc.invalidateQueries({ queryKey: ['ai-gateway'] }); },
  });
  const askDelete = async (level: DeleteLevel) => {
    if (!d) return;
    const ids = selected.size ? Array.from(selected) : null;
    const n = ids ? ids.length : d.total;
    const which = ids ? `the ${n.toLocaleString()} selected request${n === 1 ? '' : 's'}` : `all ${n.toLocaleString()} request${n === 1 ? '' : 's'} matching the current filters (${RANGES.find((x) => x.value === range)?.label})`;
    const ok = await confirmDialog(level === 'content'
      ? { title: 'Delete prompts and replies', danger: true, confirmLabel: `Delete ${n.toLocaleString()} prompt${n === 1 ? '' : 's'} and replies`,
          message: `The stored prompt and reply of ${which} will be removed for good. Their metrics (time, tokens, cost, status) stay, so totals do not change.` }
      : { title: 'Delete requests', danger: true, confirmLabel: `Delete ${n.toLocaleString()} request${n === 1 ? '' : 's'}`,
          message: `${which[0].toUpperCase()}${which.slice(1)} will be removed for good, with their stored prompts and replies. Counts, tokens and cost drop accordingly.` });
    if (ok) del.mutate({ level, ids });
  };
  const toggle = (id: number) => setSelected((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const pageIds = d?.items.map((x) => x.id) ?? [];
  const allOnPage = pageIds.length > 0 && pageIds.every((id) => selected.has(id));
  const sortBy = (k: string) => setSort((s) => (s === `-${k}` ? k : `-${k}`));

  return (
    <div className="flex flex-col gap-3 pb-4" data-ai-gateway-requests>
      <div className="flex flex-wrap items-center gap-2">
        <Segmented label="Time range" value={range} options={RANGES} onChange={setRange} />
        <label className="relative">
          <span className="sr-only">Search user, key, request id or address</span>
          <Search size={14} className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2" style={{ color: T.muted }} aria-hidden />
          <input value={text} onChange={(e) => setText(e.target.value)} placeholder="Search user, key or request id" maxLength={100}
            className={`${input} ${focusRing} w-[210px] py-1 pl-7 text-[12.5px]`} style={{ borderColor: T.border }} />
        </label>
        {admin && (
          <label className="relative" title="Searches the stored prompt and reply text within the chosen time range">
            <span className="sr-only">Search prompt and reply text</span>
            <Search size={14} className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2" style={{ color: T.base }} aria-hidden />
            <input value={contentText} onChange={(e) => setContentText(e.target.value)} placeholder="Text in prompts and replies" maxLength={200}
              className={`${input} ${focusRing} w-[220px] py-1 pl-7 text-[12.5px]`} style={{ borderColor: contentText ? T.base : T.border }} />
          </label>
        )}
        {FILTERS.filter((k) => (more || MAIN.includes(k)) && (!refusedView || k === 'outcome' || k === 'key_id')).map((k) => (
          <Pick key={k} label={LABEL[k]} value={filters[k]} options={opts[k]} onChange={(v) => setFilters((f) => ({ ...f, [k]: v || undefined }))} />
        ))}
        {!refusedView && (
          <button type="button" className={btn} style={{ borderColor: T.border, color: T.base }} aria-expanded={more} onClick={() => setMore((m) => !m)}>
            {more ? 'Fewer filters' : 'More filters'}
          </button>
        )}
        {active > 0 && (
          <button type="button" className={`${btn} inline-flex items-center gap-1`} style={{ borderColor: T.border, color: T.ink2 }}
            onClick={() => { setFilters({}); setText(''); setContentText(''); }}>
            <X size={13} aria-hidden /> Clear filters
          </button>
        )}
      </div>

      {refusedView ? <RefusedTable range={range} keyId={filters.key_id} q={q || undefined} /> : (<>
      {admin && d && selected.size > 0 && (
        <div className="flex flex-wrap items-center gap-2 rounded-lg border px-3 py-2 text-[12.5px]" style={{ borderColor: T.border, background: T.soft }} data-bulk>
          <span style={{ color: T.ink2 }}><b>{selected.size.toLocaleString()}</b> selected</span>
          <span className="flex-1" />
          <button type="button" className={`${btn} inline-flex items-center gap-1.5`} style={{ borderColor: '#FECACA', color: T.danger, background: '#fff' }}
            disabled={del.isPending} onClick={() => askDelete('content')}>
            <Trash2 size={13} aria-hidden /> Delete prompts and replies
          </button>
          <button type="button" className={`${btn} inline-flex items-center gap-1.5`} style={{ borderColor: T.danger, color: '#fff', background: T.danger }}
            disabled={del.isPending} onClick={() => askDelete('request')}>
            <Trash2 size={13} aria-hidden /> Delete requests
          </button>
          <button type="button" className={btn} style={{ borderColor: T.border, color: T.ink2, background: '#fff' }} onClick={() => setSelected(new Set())}>Clear selection</button>
        </div>
      )}
      {del.isError && <Failed message={errText(del.error, 'delete')} />}
      {del.isSuccess && <p role="status" className="text-[12.5px]" style={{ color: T.success }}>Deleted {del.data.deleted.toLocaleString()}.</p>}

      <Box title="Requests" sub={d ? `${d.total.toLocaleString()} in this view${d.capture ? '' : ' · prompt and reply capture is off for this tenant'}` : undefined}>
        {r.isError ? <div className="p-3"><Failed message={errText(r.error, 'view')} onRetry={() => r.refetch()} /></div>
          : !d ? <Loading what="the request log" />
            : !d.items.length ? (
              <Empty title={active ? 'No requests match these filters.' : 'No requests in this range.'}>
                {active ? 'Clear a filter or widen the time range.' : 'Calls your apps make through the gateway show here.'}
              </Empty>
            ) : (
              <div className="overflow-x-auto">
                <table className={`w-full min-w-[1320px] table-fixed border-collapse ${DENSE}`}>
                  <colgroup>
                    {admin && <col style={{ width: 36 }} />}
                    <col style={{ width: 128 }} /><col style={{ width: 140 }} /><col /><col style={{ width: '12%' }} /><col style={{ width: 140 }} /><col style={{ width: '17%' }} /><col style={{ width: 150 }} />
                    <col style={{ width: 92 }} /><col style={{ width: 70 }} /><col style={{ width: 84 }} /><col style={{ width: 88 }} />
                  </colgroup>
                  <thead>
                    <tr>
                      {admin && (
                        <th className={TH}>
                          <input type="checkbox" aria-label="Select every row on this page" checked={allOnPage} className={focusRing}
                            onChange={() => setSelected((s) => { const n = new Set(s); pageIds.forEach((id) => (allOnPage ? n.delete(id) : n.add(id))); return n; })} />
                        </th>
                      )}
                      {[['created_at', 'When'], [null, 'Account'], [null, 'Key · app'], [null, 'User'], [null, 'PC / server'], [null, 'Model sent → model used'], ['status_code', 'Status'],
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
                    {d.items.map((x: RequestRow) => (
                      <tr key={x.id} className="cursor-pointer border-b border-[#EEF1F4] last:border-0 hover:bg-[#F8FAFC]" onClick={() => openRequest(x.id)}
                        style={selected.has(x.id) ? { background: '#F3F8FD' } : undefined} data-request-row={x.outcome}>
                        {admin && (
                          <td className={TD} onClick={(e) => e.stopPropagation()}>
                            <input type="checkbox" aria-label={`Select request ${x.request_id}`} checked={selected.has(x.id)} onChange={() => toggle(x.id)} className={focusRing} />
                          </td>
                        )}
                        <td className={`${TD} tabular-nums`}>
                          <button type="button" onClick={(e) => { e.stopPropagation(); openRequest(x.id); }} aria-label={`Open request ${x.request_id}`}
                            className={`text-left hover:underline ${focusRing}`} style={{ color: T.base }}>{when(x.created_at)}</button>
                        </td>
                        <td className={`${TD} truncate`} title={x.account?.label} data-account={x.account?.kind ?? ''}>
                          {x.account ? <span style={{ color: x.account.kind === 'caiva' ? T.base : T.text }}>{x.account.label}</span> : <span style={{ color: T.muted }}>—</span>}
                        </td>
                        <td className={`${TD} truncate`} title={`${x.key_name ?? ''}${x.app_tag ? ` · ${x.app_tag}` : ''}`}>
                          <span style={{ color: T.text }}>{x.key_name ?? '—'}</span>{x.app_tag && <span style={{ color: T.muted }}> · {x.app_tag}</span>}
                        </td>
                        <td className={`${TD} truncate`} title={x.user ?? undefined}>{x.user ?? <span style={{ color: T.muted }}>—</span>}</td>
                        <td className={`${TD} truncate`} title={[x.machine, x.client_ip].filter(Boolean).join(' · ') || undefined}>
                          <Machine machine={x.machine} ip={x.client_ip} host={x.host} />
                        </td>
                        <td className={`${TD} truncate`} title={`${x.route ?? ''} → ${x.model ?? ''}`}>
                          {x.model && <BrandLogo kind="model" id={x.model} name={x.model} size={14} decorative className="mr-1.5 align-[-3px]" />}
                          {x.route ?? '—'}{x.model && <span style={{ color: T.muted }}> → {x.model}</span>}
                        </td>
                        <td className={TD}>
                          <span className="inline-flex max-w-full items-center gap-1.5">
                            <OutcomeChip outcome={x.outcome} code={x.status_code} />
                            {x.failovers > 0 && <FailedOver n={x.failovers} />}
                            {x.error_class && <span className="truncate text-[11.5px]" style={{ color: T.muted }} title={errorLabel(x.error_class)}>{errorLabel(x.error_class)}</span>}
                          </span>
                        </td>
                        <td className={`${TD} text-right tabular-nums`}>{x.tokens_in == null ? '—' : `${compact(x.tokens_in)} / ${compact(x.tokens_out)}`}</td>
                        <td className={`${TD} text-right tabular-nums`}><Cost cost={x.cost_usd} basis={x.cost_basis} tokens={x.tokens_in} /></td>
                        <td className={`${TD} text-right tabular-nums`} title={x.ttft_ms != null ? `First token after ${ms(x.ttft_ms)}` : undefined}>{ms(x.latency_ms)}</td>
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
      </>)}
    </div>
  );
}
